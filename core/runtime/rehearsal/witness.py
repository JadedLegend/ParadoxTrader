"""A mechanical factual witness, not a model, agent, or memory writer.

Only witness.sqlite3 is writable. Readers never initialize files or schemas.
Owner visits may quote inquiry evidence and explicitly offered takeaways.
Shared daily accounts use only activity metadata.
"""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat
from threading import RLock
from uuid import uuid4

from .calls import CALL_OPTIONS
from .store import (OWNERS, CAPABILITIES, CHOICE_ACTIONS, JOURNAL_OPTIONS, LIMIT_CAPS, MAX_WAKES_PER_AGENT, RehearsalStore,
                    RehearsalError, RehearsalConflict, _integer, _safe, _uuid, _refs)

_LOCKS = {}
_LOCKS_GUARD = RLock()
_TERMINAL = {"completed", "failed", "stopped", "uncertain"}


# Standalone rehearsals report each job. A scheduled visit can contain several.
in_visit = ContextVar("in_visit", default=False)


@contextmanager
def scheduled_visit():
    token = in_visit.set(True)
    try:
        yield
    finally:
        in_visit.reset(token)


def _outcome(name, jobs):
    """Distill observable results. An optional activity can succeed with no output."""
    done = [job for job in jobs if job["status"] == "completed"]
    active = [job for job in done if job["action"] != "rest"]
    if not active:
        return f"{name} chose rest." if done else ""
    refs = Counter(ref["kind"] for job in active for ref in job["record_refs"])
    searches = [job for job in active if job["action"] == "library"]
    matches = len({ref["id"] for job in searches for ref in job["record_refs"] if ref["kind"] == "library"})
    context = ""
    if searches:
        result = ("no recorded matches" if not matches else
                  "one matching section" if matches == 1 else f"{matches} distinct matching sections")
        context = f"{name}’s library search{'es' if len(searches) > 1 else ''} returned {result}."
    results = []
    if refs["call"]:
        results.append("a forecast" if refs["call"] == 1 else f"{refs['call']} forecasts")
    if refs["journal"]:
        channels = {c for job in active if any(r["kind"] == "journal" for r in job["record_refs"])
                    for c in job.get("channels", []) if c in ("trading", "idea", "orientation")}
        note = "a journal entry" if refs["journal"] == 1 else f"{refs['journal']} journal entries"
        if len(channels) == 1 and refs["journal"] == 1:
            note += f" tagged {next(iter(channels))}"
        results.append(note)
    if refs["inquiry"]:
        results.append("an inquiry" if refs["inquiry"] == 1 else f"{refs['inquiry']} inquiries")
    if refs["episode"]:
        kind = "reading note" if all(j["action"] == "library" for j in active) else "note"
        results.append(f"a {kind}" if refs["episode"] == 1 else f"{refs['episode']} {kind}s")
    if results:
        saved = results[0] if len(results) == 1 else ", ".join(results[:-1]) + " and " + results[-1]
        verb = "recorded" if refs["call"] or refs["inquiry"] else "saved"
        outcome = f"{name} {verb} {saved}."
        if any(j["action"] == "journal" and j.get("journal_mode") != "witness" and not j["record_refs"]
               for j in active) and not refs["journal"]:
            outcome = outcome[:-1] + " but left no new journal entry."
        return (context + " " + outcome).strip()
    if context:
        return context[:-1] + " without a saved reading note."
    elif refs["witness"]:
        return f"{name} consulted earlier Witness accounts."
    elif all(j.get("journal_mode") == "witness" for j in active):
        return f"{name} requested earlier Witness accounts, but none were returned."
    elif all(j["action"] == "journal" for j in active):
        return f"{name} finished journaling without saving a new entry."
    elif all(j["action"] == "inquire" for j in active):
        return f"{name} completed the inquiry without a saved result."
    else:
        return f"{name} completed the activity without a saved result."


def _short(value, limit=300):
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def visit_context(store, run_id, owner, jobs):
    """Enrich only this visit's local job copies. Never read other agents or later entries."""
    from .continuity import _read
    for job in jobs:
        if job["agent_id"] != owner or job["status"] != "completed":
            continue
        action = job["action"]
        if action not in ("inquire", "library", "roam", "skill", "journal") or not job["record_refs"]:
            continue
        if job.get("journal_mode") == "witness":
            continue
        if action == "library":
            # Only identify a document actually returned in this wake. A match
            # alone is not evidence the agent learned or accepted anything.
            section = next((ref["id"] for ref in job["record_refs"] if ref["kind"] == "library"), None)
            if section:
                for shelf in ("library.sqlite3", "library_research.sqlite3"):
                    try:
                        doc = _read(store, run_id, shelf, "SELECT d.title FROM library_sections s "
                                    "JOIN library_documents d USING(document_id) WHERE s.section_id=?", (section,))
                    except sqlite3.Error as error:
                        logging.getLogger(__name__).warning("Witness shelf lookup failed (%s)", type(error).__name__)
                        continue
                    if doc:
                        job["source_title"] = _short(doc["title"], 150)
                        break
        with store._connection(run_id) as conn:
            row = conn.execute("SELECT output FROM jobs WHERE wake_id=? AND agent_id=? "
                               "AND action=? AND status='completed'", (job["wake_id"], owner, action)).fetchone()
        if not row or not row[0] or not row[0].strip():
            continue
        if action != "inquire":
            # No excerpting the private note. Only an explicit final line is offered.
            last = row[0].strip().splitlines()[-1]
            if last.startswith("Witness: ") and len(last) <= 309:
                job["takeaway"] = _short(last[9:])
            continue
        ident = next((ref["id"] for ref in job["record_refs"] if ref["kind"] == "inquiry"), None)
        if not ident:
            continue
        try:
            command = json.loads(row[0])
        except ValueError:
            logging.getLogger(__name__).warning("Witness could not decode the inquiry")
            continue
        if not isinstance(command, dict) or command.get("inquiry_id", ident) != ident:
            continue
        # The command is frozen at this move. Looking up the latest entry would
        # attribute a subsequent visit's conclusion to this one on retry.
        title = command.get("title")
        if not title:
            inquiry = _read(store, run_id, "trade_queue.sqlite3",
                            "SELECT title FROM lineage_inquiries WHERE inquiry_id=? AND agent_id=?", (ident, owner))
            title = inquiry and inquiry["title"]
        evidence = {"id": ident, "title": _short(title, 200)}
        operation = command.get("operation")
        if operation == "start":
            for field in ("observation", "interpretation"):
                evidence[field] = _short(command.get(field))
        elif operation in ("append", "review"):
            field = "review" if operation == "review" else command.get("kind")
            if field in ("observation", "interpretation", "review"):
                evidence[field] = _short(command.get("content"))
        elif operation == "state":
            evidence["state"] = _short(command.get("state"), 20)
        job["research"] = evidence


def _distill(name, jobs):
    threads = {}
    notes = []
    title_match = next((job["source_title"] for job in jobs if job.get("source_title")), None)
    for job in jobs:
        if job.get("takeaway") and job["takeaway"] not in notes:
            notes.append(job["takeaway"])
        evidence = job.get("research")
        if evidence:
            thread = threads.setdefault(evidence["id"], {})
            for key, value in evidence.items():
                if value:
                    if key == "interpretation" and key in thread and thread[key] != value:
                        thread["earlier"] = thread[key]
                    thread[key] = value
    paragraphs = []
    if title_match:
        paragraphs.append(f'{name}’s search surfaced “{title_match}”.')
    for thread in threads.values():
        title = thread.get("title")
        text = f"{name} explored “{title}”." if title else f"{name} revisited an inquiry."
        if thread.get("observation"):
            text += f' The recorded observation was “{thread["observation"]}”.'
        if thread.get("earlier"):
            text += f' {name}’s reading shifted from “{thread["earlier"]}” to “{thread["interpretation"]}”.'
        elif thread.get("interpretation"):
            text += f' {name}’s interpretation was “{thread["interpretation"]}”.'
        if thread.get("review"):
            text += f' On review, {name} wrote “{thread["review"]}”.'
        if thread.get("state"):
            text += f' The inquiry was left {thread["state"]}.'
        elif not any(thread.get(k) for k in ("interpretation", "review")):
            text += " No conclusion was recorded in this wake."
        paragraphs.append(text)
    if notes:
        paragraphs.append(f'{name} summed it up as “{notes[-1]}”.')
    elif title_match and not threads:
        paragraphs.append("No takeaway was shared with the Witness.")
    return " ".join(paragraphs).replace(".”.", ".”").replace("?”.", "?”").replace("!”.", "!”")


def _visit_summary(name, jobs):
    outcome = _distill(name, jobs)
    if not outcome:
        outcome = _outcome(name, jobs)
    elif any(ref["kind"] == "call" for job in jobs for ref in job["record_refs"]):
        outcome += f" {name} also recorded a forecast."
    last = jobs[-1]
    if last["status"] == "completed":
        return outcome
    stage = {"journal": "journaling", "library": "the library search", "inquire": "the inquiry",
             "call": "recording a forecast", "roam": "exploration"}.get(last["action"], "the next choice" if outcome else "the initial choice")
    problem = {"output_truncated": "the model response was cut short",
               "http_rejected": "the provider rejected the request",
               "invalid_journal_sources": "the selected notes could not be used"}.get(last.get("failure_code"))
    if not problem:
        problem = {"uncertain": "the outcome remains uncertain", "stopped": "the wake was stopped"}.get(
            last["status"], "the step failed")
    prefix = outcome or f"{name}’s wake ended without a confirmed result."
    return f"{prefix} During {stage}, {problem}."


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _scope(scope):
    if not isinstance(scope, str) or scope not in (*OWNERS, "steward"):
        raise RehearsalError("invalid witness scope")
    return scope


def _facts(snapshot, scope):
    """Project source facts only; unknown fields cannot become witness prose."""
    if (not isinstance(snapshot, dict) or type(snapshot.get("schema_version")) is not int
            or snapshot["schema_version"] != 1):
        raise RehearsalError("invalid witness snapshot")
    owner = None if scope == "steward" else scope
    if snapshot.get("owner") != owner:
        raise RehearsalError("witness snapshot scope mismatch")
    raw = snapshot["run"]
    run = {"run_id": _uuid(raw["run_id"]), "mode": raw["mode"], "status": raw["status"]}
    if run["mode"] not in ("offline", "real") or run["status"] not in ("prepared", "running", "completed", "stopped", "partial", "uncertain"):
        raise RehearsalError("invalid witness run")
    prepared = raw["prepared_owners"]
    expected = list(OWNERS) if owner is None else [owner]
    if prepared != expected:
        raise RehearsalError("invalid witness prepared owners")
    run["prepared_owners"] = prepared
    for field in ("created_at", "started_at", "ended_at"):
        value = raw.get(field)
        if value is not None and (not isinstance(value, str) or len(value) > 64):
            raise RehearsalError("invalid witness timestamp")
        run[field] = value
    jobs, requests = [], []
    if not isinstance(snapshot.get("jobs"), list) or len(snapshot["jobs"]) > 7 * MAX_WAKES_PER_AGENT:
        raise RehearsalError("invalid witness jobs")
    for raw in snapshot["jobs"]:
        agent = raw["agent_id"]
        if agent not in expected:
            raise RehearsalError("witness foreign owner")
        round_number = _integer(raw["round"], "round", 0, MAX_WAKES_PER_AGENT)
        wake = _safe(raw["wake_id"], "wake_id")
        if wake != f"{agent}-r{round_number}":
            raise RehearsalError("invalid witness wake")
        status, action = raw["status"], raw["action"]
        if status not in (*_TERMINAL, "pending", "running") or action not in (*CHOICE_ACTIONS, None):
            raise RehearsalError("invalid witness job")
        job = {"wake_id": wake, "agent_id": agent, "round": round_number,
               "status": status, "action": action,
               "choice_committed": raw.get("choice_committed") is True,
               "failure_code": _safe(raw.get("failure_code"), "failure_code", nullable=True),
               "record_refs": json.loads(_refs(raw.get("record_refs", [])))}
        mode = raw.get("journal_mode")
        if mode is not None:
            if action != "journal" or mode not in JOURNAL_OPTIONS["modes"]:
                raise RehearsalError("invalid witness journal mode")
            job["journal_mode"] = mode
        if "channels" in raw:
            channels = raw["channels"]
            if (not isinstance(channels, list) or not 1 <= len(channels) <= 3
                    or any(not isinstance(c, str) or c not in JOURNAL_OPTIONS["channels"] for c in channels)
                    or len(set(channels)) != len(channels)):
                raise RehearsalError("invalid witness channels")
            job["channels"] = channels
        context = raw.get("decision_context")
        job["offered_actions"] = None
        job["offered_journal_modes"] = None
        if context is not None:
            if context.get("offered_actions") != list(CAPABILITIES):
                raise RehearsalError("invalid witness offers")
            job["offered_actions"] = list(CAPABILITIES)
            if context.get("journal_options") is not None:
                if _dump(context["journal_options"]) != _dump(JOURNAL_OPTIONS):
                    raise RehearsalError("invalid witness journal offers")
                job["offered_journal_modes"] = list(JOURNAL_OPTIONS["modes"])
                job["offered_journal_options"] = dict(JOURNAL_OPTIONS)
            # A call is offered beside the five frozen offers, never among them.
            if context.get("call_options") is not None:
                if _dump(context["call_options"]) != _dump(CALL_OPTIONS):
                    raise RehearsalError("invalid witness call offers")
                job["call_offered"] = True
        jobs.append(job)
    if len({j["wake_id"] for j in jobs}) != len(jobs):
        raise RehearsalError("duplicate witness wake")
    if not isinstance(snapshot.get("requests"), list) or len(snapshot["requests"]) > LIMIT_CAPS["max_requests"]:
        raise RehearsalError("invalid witness requests")
    for raw in snapshot["requests"]:
        if not any(j["wake_id"] == raw["wake_id"] and j["agent_id"] == raw["agent_id"] for j in jobs):
            raise RehearsalError("witness request linkage mismatch")
        outcome = raw["outcome"]
        if outcome not in ("in_flight", "success", "http_error", "transport_error", "invalid_response", "failed", "uncertain", "not_sent"):
            raise RehearsalError("invalid witness request outcome")
        if raw["activity"] not in (*CAPABILITIES, "choice", "choose_action", "inquiry", "skill") or raw["dispatched"] not in (0, 1):
            raise RehearsalError("invalid witness request")
        requests.append({"request_id": _uuid(raw["request_id"], "request_id"),
                         "wake_id": raw["wake_id"], "agent_id": raw["agent_id"],
                         "activity": raw["activity"], "dispatched": bool(raw["dispatched"]),
                         "outcome": outcome,
                         "failure_code": _safe(raw.get("failure_code"), "failure_code", nullable=True)})
    if len({r["request_id"] for r in requests}) != len(requests):
        raise RehearsalError("duplicate witness request")
    return {"run": run, "jobs": jobs, "requests": requests}


def _render(facts):
    run, jobs, requests = facts["run"], facts["jobs"], facts["requests"]
    refs = [{"kind": "run", "id": run["run_id"]}]
    began = {r["agent_id"] for r in requests if r["dispatched"]}
    per_owner = {owner: [j for j in jobs if j["agent_id"] == owner] for owner in run["prepared_owners"]}
    complete_both = {owner for owner, owned in per_owner.items()
                     if owned and all(j["status"] == "completed" for j in owned)
                     and (len(owned) == 2 or any(len(o) != 2 for o in per_owner.values()))}
    # A rehearsal has exactly two wakes per owner; a day run has any number.
    wakes_phrase = "both wakes" if all(len(o) == 2 for o in per_owner.values()) else "every wake so far"
    counts = {status: sum(j["status"] == status for j in jobs)
              for status in ("completed", "failed", "stopped", "uncertain", "pending", "running")}
    lines = ["I keep only recorded facts; reasons and unrecorded events remain unknown.",
             f"This {run['mode']} run is {run['status']}.",
             f"Prepared owners: {len(run['prepared_owners'])}; owners with a dispatched request (actually began): {len(began)}; owners with {wakes_phrase} completed: {len(complete_both)}.",
             "Wake outcomes: " + "; ".join(f"{key}={value}" for key, value in counts.items() if value) + "."]
    record_counts = {}
    for job in jobs:
        refs.append({"kind": "wake", "id": job["wake_id"], "agent_id": job["agent_id"]})
        for ref in job["record_refs"]:
            owned = {**ref, "agent_id": job["agent_id"]}
            if owned not in refs:
                refs.append(owned)
    for request in requests:
        refs.append({"kind": "request", "id": request["request_id"], "agent_id": request["agent_id"]})
    uncertain = sum(r["outcome"] in ("in_flight", "uncertain") for r in requests)
    lines.append(f"Requests recorded: {len(requests)}; unresolved/uncertain: {uncertain}.")
    offered = [j for j in jobs if j["offered_actions"] is not None]
    if offered:
        lines.append("Recorded menu: " + ", ".join(CAPABILITIES) + ".")
    if any(j["offered_journal_modes"] is not None for j in jobs):
        lines.append("Journal submodes offered: " + ", ".join(JOURNAL_OPTIONS["modes"]) + ".")
    call_offers = sum(j.get("call_offered") is True for j in jobs)
    if call_offers:
        lines.append(f"Call offered beside the market window on {call_offers} wakes.")
    if len(offered) < len(jobs):
        lines.append(f"Historical offers unknown (no historical offer snapshot) for {len(jobs) - len(offered)} wakes.")
    if len(run["prepared_owners"]) == 1:
        for job in jobs:
            selected = str(job["action"]) if job["choice_committed"] else "unknown (no committed choice)"
            line = f"{job['wake_id']}: selected {selected}; outcome: {job['status']}."
            if job["choice_committed"] and job["action"] == "journal":
                line += " Journal mode: " + job.get("journal_mode", "legacy plain journal (no explicit mode recorded)") + "."
            if "channels" in job:
                line += " Channels: " + ", ".join(job["channels"]) + "."
            if job["failure_code"]:
                line += f" Recorded code: {job['failure_code']}."
            lines.append(line)
    else:
        actions = {action: sum(j["choice_committed"] and j["action"] == action for j in jobs) for action in CHOICE_ACTIONS}
        modes = {mode: sum(j["choice_committed"] and j.get("journal_mode") == mode for j in jobs) for mode in JOURNAL_OPTIONS["modes"]}
        lines.append("Committed choices (wake counts): " + (", ".join(f"{k}={v}" for k, v in actions.items() if v) or "0") + ".")
        if any(modes.values()):
            lines.append("Journal modes (wake counts): " + ", ".join(f"{k}={v}" for k, v in modes.items() if v) + ".")
        legacy = sum(j["choice_committed"] and j["action"] == "journal" and "journal_mode" not in j for j in jobs)
        if legacy:
            lines.append(f"Plain journals without an explicit mode recorded: {legacy}.")
    unchosen = sum(not j["choice_committed"] for j in jobs)
    if unchosen:
        lines.append(f"No committed choice recorded for {unchosen} wakes; this is not evidence of rest.")
    for ref in refs:
        if ref["kind"] not in ("run", "wake", "request"):
            record_counts[ref["kind"]] = record_counts.get(ref["kind"], 0) + 1
    lines.append("Distinct attached source references: " + (", ".join(f"{k}={v}" for k, v in sorted(record_counts.items())) or "0") + ". Full facts and identifiers are kept alongside this account; source words remain with their authors.")
    return "\n".join(lines), refs


class WitnessStore:
    def __init__(self, db_path):
        raw = Path(db_path)
        if ".." in raw.parts or raw.name != "witness.sqlite3":
            raise RehearsalError("invalid witness file")
        self.db_path = Path(os.path.abspath(raw))
        self._check()
        with _LOCKS_GUARD:
            self._writer_lock = _LOCKS.setdefault(str(self.db_path), RLock())

    def _check(self):
        for path in [self.db_path, *(Path(str(self.db_path) + s) for s in ("-wal", "-shm", "-journal"))]:
            RehearsalStore._check_path(path)
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue  # A normal transient SQLite sidecar may disappear.
            if not stat.S_ISREG(mode):
                raise RehearsalError("invalid witness file")

    @contextmanager
    def _connection(self, write=False):
        self._check()
        if write:
            missing = []
            parent = self.db_path.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for parent in reversed(missing):
                try:
                    parent.mkdir(mode=0o700)
                except FileExistsError:
                    self._check()
            try:
                fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                self._check()
            else:
                os.close(fd)
        elif not self.db_path.is_file():
            yield None
            return
        conn = None
        try:
            conn = sqlite3.connect(self.db_path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if write:
                for path in [self.db_path, *(Path(str(self.db_path) + s) for s in ("-wal", "-shm", "-journal"))]:
                    try:
                        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                    except FileNotFoundError:
                        continue
                    try:
                        if not stat.S_ISREG(os.fstat(fd).st_mode):
                            raise RehearsalError("invalid witness file")
                        os.fchmod(fd, 0o600)
                    finally:
                        os.close(fd)
                conn.execute("CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, operation_key TEXT UNIQUE NOT NULL, scope TEXT NOT NULL, content TEXT NOT NULL, source_refs TEXT NOT NULL, source_digest TEXT NOT NULL, created_at TEXT NOT NULL, source_facts TEXT)")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
                if "source_facts" not in columns:
                    conn.execute("ALTER TABLE accounts ADD COLUMN source_facts TEXT")
                conn.execute("CREATE TRIGGER IF NOT EXISTS immutable_witness BEFORE UPDATE ON accounts BEGIN SELECT RAISE(ABORT,'append only witness'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS no_delete_witness BEFORE DELETE ON accounts BEGIN SELECT RAISE(ABORT,'append only witness'); END")
            else:
                conn.execute("PRAGMA query_only=ON")
            yield conn
            if write:
                conn.commit()
        except sqlite3.Error:
            raise RehearsalError("unavailable witness state") from None
        finally:
            if conn is not None:
                conn.close()

    @staticmethod
    def _account(row):
        return {"id": row["id"], "scope": row["scope"], "content": row["content"],
                "source_refs": json.loads(row["source_refs"]), "source_digest": row["source_digest"],
                "source_facts": json.loads(row["source_facts"]) if "source_facts" in row.keys() and row["source_facts"] is not None else None,
                "author": "witness", "method": "mechanical", "created_at": row["created_at"]}

    def record(self, snapshot, *, scope="steward", operation_key):
        scope = _scope(scope)
        if (not isinstance(operation_key, str) or not 1 <= len(operation_key) <= 256
                or any(ord(c) < 32 for c in operation_key)):
            raise RehearsalError("invalid witness operation key")
        facts = _facts(snapshot, scope)
        content, refs = _render(facts)
        return self._append(scope, operation_key, facts, content, refs)

    def record_visit(self, run_id, slot, jobs):
        """Only this visit's public actions and links belong in the account."""
        owner = slot["agent_id"]
        if owner not in OWNERS or not jobs or any(job["agent_id"] != owner for job in jobs):
            raise RehearsalError("invalid visit owner")
        refs = [{"kind": "run", "id": run_id}]
        moves = []
        for job in jobs:
            refs.append({"kind": "wake", "id": job["wake_id"], "agent_id": owner})
            for ref in json.loads(_refs(job["record_refs"])):
                refs.append({**ref, "agent_id": owner, "wake_id": job["wake_id"]})
            moves.append({key: job.get(key) for key in
                          ("wake_id", "action", "journal_mode", "channels", "status", "failure_code",
                           "requested_model", "response_model", "updated_at", "takeaway", "research", "source_title")})
        facts = {"run_id": run_id, "scheduled_at": slot["scheduled_at"], "moves": moves}
        content = _visit_summary(owner.replace("_", " ").title(), jobs)
        return self._append(owner, "visit:" + slot["slot_key"], facts, content, refs)

    def record_day(self, day, runs, slots, jobs):
        """A steward-only journal, covering all segments of one local day."""
        visits = [slot for slot in slots if slot["outcome"] == "woke"]
        lines = [f"Daily journal · {day}"]
        totals = Counter(slot["agent_id"] for slot in visits)
        for owner in OWNERS:
            if not totals[owner]:
                continue
            name = owner.replace("_", " ").title()
            activity = _outcome(name, [job for job in jobs if job["agent_id"] == owner])
            count = totals[owner]
            if activity:
                visits_text = "one visit" if count == 1 else f"{count} visits"
                lines.append(f"{activity} ({visits_text})")
            else:
                lines.append(f"{name} had {count} visit{'s' if count != 1 else ''} with no completed moves.")
        issues = Counter(slot["wake_status"] or "unknown" for slot in visits if slot["wake_status"] != "completed")
        skipped = Counter(slot["outcome"] for slot in slots if slot["outcome"] != "woke")
        for title, counts in (("Visits needing attention", issues), ("Scheduled visits skipped", skipped)):
            if counts:
                lines.append(title + " · " + ", ".join(f"{n} {key.replace('_', ' ')}"
                                                       for key, n in sorted(counts.items())) + ".")
        refs = [{"kind": "run", "id": run} for run in runs]
        facts = {"day": day, "runs": runs, "visits": dict(totals), "issues": dict(issues),
                 "skipped": dict(skipped)}
        return self._append("steward", "day:" + day, facts, "\n".join(lines), refs)

    def _append(self, scope, operation_key, facts, content, refs):
        digest = hashlib.sha256(_dump(facts).encode("utf-8")).hexdigest()
        with self._writer_lock, self._connection(write=True) as conn:
            prior = conn.execute("SELECT id,scope,content,source_refs,source_digest,created_at,source_facts FROM accounts WHERE operation_key=? LIMIT 1", (operation_key,)).fetchone()
            if prior is not None:
                if prior["scope"] != scope or prior["source_digest"] != digest or prior["content"] != content or prior["source_refs"] != _dump(refs) or prior["source_facts"] != _dump(facts):
                    raise RehearsalConflict("witness operation conflict")
                return self._account(prior)
            ident, now = str(uuid4()), datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO accounts(id,operation_key,scope,content,source_refs,source_digest,created_at,source_facts) VALUES (?,?,?,?,?,?,?,?)", (ident, operation_key, scope, content, _dump(refs), digest, now, _dump(facts)))
            row = conn.execute("SELECT id,scope,content,source_refs,source_digest,created_at,source_facts FROM accounts WHERE id=? LIMIT 1", (ident,)).fetchone()
            return self._account(row)

    def list_accounts(self, scope, limit=3, offset=0):
        scope = _scope(scope)
        _integer(limit, "limit", 1, 20)
        _integer(offset, "offset", 0, 1_000_000)
        with self._connection() as conn:
            if conn is None or not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounts' LIMIT 1").fetchone():
                return {"status": "missing", "accounts": [], "total": 0}
            total = conn.execute("SELECT COUNT(*) FROM accounts WHERE scope=?", (scope,)).fetchone()[0]
            columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
            facts = "source_facts" if "source_facts" in columns else "NULL AS source_facts"
            rows = conn.execute("SELECT id,scope,content,source_refs,source_digest,created_at," + facts + " FROM accounts WHERE scope=? ORDER BY rowid DESC LIMIT ? OFFSET ?", (scope, limit, offset)).fetchall()
            return {"status": "ok", "accounts": [self._account(row) for row in rows], "total": total}

    def get_account(self, ident, scope):
        scope, ident = _scope(scope), _uuid(ident, "account id")
        with self._connection() as conn:
            if conn is None or not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounts' LIMIT 1").fetchone():
                return None
            columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
            facts = "source_facts" if "source_facts" in columns else "NULL AS source_facts"
            row = conn.execute("SELECT id,scope,content,source_refs,source_digest,created_at," + facts + " FROM accounts WHERE id=? AND scope=? LIMIT 1", (ident, scope)).fetchone()
            return None if row is None else self._account(row)
