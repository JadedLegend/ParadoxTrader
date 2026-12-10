"""One continuing home: memory and witness carry from one run into the next.

Actual temporary private stores, scripted offline HTTP, structurally blocked network.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.runtime.rehearsal.continuity import _excerpt, owner_continuity
from core.runtime.rehearsal.controller import RehearsalController
from core.runtime.rehearsal.examples import ScriptedHTTP
from core.runtime.rehearsal.home import _write_link, continue_home, previous_run_ids, read_home
from core.runtime.rehearsal.provider import OpenRouterTransport
from core.runtime.rehearsal.store import RehearsalConflict, RehearsalError, RehearsalStore
from core.runtime.rehearsal.witness import WitnessStore
from tests.test_rehearsal_provider import manifest


def digest_tree(path):
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()}


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RehearsalStore(Path(self.temp.name) / "runs")
        for target, name in ((socket.socket, "connect"), (socket, "create_connection")):
            blocked = patch.object(target, name, side_effect=AssertionError("network forbidden"))
            blocked.start()
            self.addCleanup(blocked.stop)

    def day(self):
        run_id = self.store.prepare(manifest())["run_id"]
        return run_id

    def live(self, run_id):
        controller = RehearsalController(self.store, run_id,
                                         transport=OpenRouterTransport("scripted-offline", http_post=ScriptedHTTP()))
        return controller.run()

    def test_a_new_day_starts_with_yesterdays_notes_and_witness(self):
        first = self.day()
        self.assertEqual(self.live(first)["status"], "completed")
        before = digest_tree(self.store.run_path(first))
        yesterday = {job["agent_id"]: job for job in self.store.list_jobs(first) if job["round"] == 1}
        siren_note = next(ref for ref in yesterday["siren"]["record_refs"] if ref["kind"] == "journal")

        second = self.day()
        result = continue_home(self.store, second, first)
        self.assertEqual(result["previous_run_id"], first)
        self.assertIn("memory/siren.sqlite3", result["present"])
        self.assertIn("witness.sqlite3", result["present"])
        self.assertEqual(read_home(self.store, second)["previous_run_id"], first)
        self.assertEqual(previous_run_ids(self.store, second), [first])

        # Siren's first wake today is offered her own note from yesterday.
        job = next(j for j in self.store.list_jobs(second) if j["agent_id"] == "siren" and j["round"] == 1)
        context = owner_continuity(self.store, second, job)
        self.assertEqual(context["status"], "available")
        self.assertIn({"kind": "journal", "id": siren_note["id"]}, context["refs"])
        self.assertIn("scripted private example note", context["excerpts"][0]["body"])
        self.assertEqual(context["excerpts"][0]["earlier_run_id"], first)
        self.assertNotIn("wake_id", context["excerpts"][0])

        # Alchemist's open questions from yesterday are offered today too.
        yesterday_questions = [ref["id"] for job in self.store.list_jobs(first) if job["agent_id"] == "alchemist"
                               for ref in job["record_refs"] if ref["kind"] == "inquiry"]
        self.assertEqual(len(yesterday_questions), 2)
        alchemist = next(j for j in self.store.list_jobs(second) if j["agent_id"] == "alchemist" and j["round"] == 1)
        context = owner_continuity(self.store, second, alchemist)
        offered = [item for item in context["excerpts"] if item["kind"] == "inquiry"]
        self.assertEqual({item["id"] for item in offered}, set(yesterday_questions))
        self.assertTrue(all(item["state"] == "open" and item["earlier_run_id"] == first for item in offered))

        # The witness's earlier accounts about each owner are readable today.
        carried = WitnessStore(self.store.safe_run_file(second, "witness.sqlite3")).list_accounts("siren", limit=20)
        self.assertGreater(carried["total"], 0)

        # Today runs normally and yesterday is never changed.
        self.assertEqual(self.live(second)["status"], "completed")
        self.assertEqual(digest_tree(self.store.run_path(first)), before)
        self.assertGreater(WitnessStore(self.store.safe_run_file(second, "witness.sqlite3"))
                           .list_accounts("siren", limit=20)["total"], carried["total"])

        # Today's questions are new ones, not replays of yesterday's, and
        # yesterday's stay alongside them in today's store.
        today_questions = [ref["id"] for job in self.store.list_jobs(second) if job["agent_id"] == "alchemist"
                           for ref in job["record_refs"] if ref["kind"] == "inquiry"]
        self.assertEqual(len(today_questions), 2)
        self.assertFalse(set(today_questions) & set(yesterday_questions))
        with sqlite3.connect(self.store.safe_run_file(second, "trade_queue.sqlite3")) as conn:
            stored = {row[0] for row in conn.execute(
                "SELECT inquiry_id FROM lineage_inquiries WHERE agent_id='alchemist'")}
        self.assertEqual(stored, set(today_questions) | set(yesterday_questions))

    def test_notes_carry_across_several_days(self):
        days = [self.day()]
        self.live(days[0])
        for _ in range(2):
            days.append(self.day())
            continue_home(self.store, days[-1], days[-2])
            self.live(days[-1])
        self.assertEqual(previous_run_ids(self.store, days[-1]), [days[1], days[0]])
        with sqlite3.connect(self.store.safe_run_file(days[-1], "memory/siren.sqlite3")) as conn:
            notes = conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0]
        with sqlite3.connect(self.store.safe_run_file(days[0], "memory/siren.sqlite3")) as conn:
            first_day = conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0]
        self.assertEqual(notes, 3 * first_day)

    def test_retry_is_safe_and_a_different_previous_day_is_refused(self):
        first, other = self.day(), self.day()
        self.live(first)
        self.live(other)
        second = self.day()
        continue_home(self.store, second, first)
        again = continue_home(self.store, second, first)
        self.assertEqual(again["carried_now"], [])
        with self.assertRaises(RehearsalConflict):
            continue_home(self.store, second, other)

    def test_refuses_unfinished_started_self_and_cycles(self):
        unfinished = self.day()
        second = self.day()
        with self.assertRaises(RehearsalError):
            continue_home(self.store, second, unfinished)
        with self.assertRaises(RehearsalError):
            continue_home(self.store, second, second)
        self.assertIsNone(read_home(self.store, second))

        finished = self.day()
        self.live(finished)
        started = self.day()
        self.live(started)
        with self.assertRaises(RehearsalError):
            continue_home(self.store, started, finished)

    def test_an_uncertain_day_is_carried_but_an_uncertain_rehearsal_or_open_day_is_not(self):
        from core.runtime.rehearsal.home import carries_home
        day = {"kind": "day"}
        self.assertTrue(carries_home({**day, "status": "uncertain"}))
        for status in ("prepared", "open", "running"):
            self.assertFalse(carries_home({**day, "status": status}))
        self.assertFalse(carries_home({"status": "uncertain"}))  # A rehearsal can still be resumed.
        for status in ("completed", "partial", "stopped"):
            self.assertTrue(carries_home({"status": status}))

    def test_a_day_of_unanswered_requests_does_not_hide_the_notes_before_it(self):
        first = self.day()
        self.live(first)  # The last segment that went well.
        chain = [first]
        for _ in range(7):  # Nov 25 had this many segments.
            chain.append(self.day())
            _write_link(self.store, chain[-1], chain[-2])
        self.assertEqual(previous_run_ids(self.store, chain[-1]), chain[-2::-1])
        job = next(j for j in self.store.list_jobs(chain[-1]) if j["agent_id"] == "siren" and j["round"] == 1)
        target = self.store.safe_run_file(chain[-1], "memory/siren.sqlite3")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.store.safe_run_file(first, "memory/siren.sqlite3").read_bytes())
        self.assertEqual(owner_continuity(self.store, chain[-1], job)["status"], "available")

    def test_a_900_character_note_comes_back_whole(self):
        run = self.day()
        self.live(run)
        row = next(j for j in self.store.list_jobs(run) if j["agent_id"] == "siren" and j["round"] == 1)
        note = next(ref["id"] for ref in row["record_refs"] if ref["kind"] == "journal")
        with closing(sqlite3.connect(self.store.safe_run_file(run, "memory/siren.sqlite3"))) as conn, conn:
            conn.execute("UPDATE journal SET content=? WHERE id=?", ("n" * 900, note))
        excerpt, cut = _excerpt(self.store, run, "siren", {"kind": "journal", "id": note})
        self.assertEqual((len(excerpt["body"]), excerpt["body_truncated"], cut), (900, False, False))

    def test_must_continue_before_the_run_is_prepared_further(self):
        from core.runtime.rehearsal.controller import snapshot_profiles
        first = self.day()
        self.live(first)
        second = self.day()
        snapshot_profiles(self.store, second)
        with self.assertRaises(RehearsalError):
            continue_home(self.store, second, first)
        self.assertIsNone(read_home(self.store, second))

    def test_refuses_a_different_mode(self):
        first = self.day()
        self.live(first)
        second = self.day()
        real = dict(self.store.get_manifest(second), mode="real")
        with patch.object(self.store, "get_manifest", side_effect=lambda rid: real if rid == second else manifest()):
            with self.assertRaises(RehearsalError):
                continue_home(self.store, second, first)

    def test_a_corrupt_link_is_refused_not_trusted(self):
        second = self.day()
        self.store.safe_run_file(second, "home.json").write_text(json.dumps({"previous_run_id": "../x"}))
        with self.assertRaises(RehearsalError):
            read_home(self.store, second)
        job = next(j for j in self.store.list_jobs(second) if j["agent_id"] == "siren" and j["round"] == 1)
        self.assertEqual(owner_continuity(self.store, second, job)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
