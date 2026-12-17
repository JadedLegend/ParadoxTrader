"""Own notes: an agent rewrites its own living notes, and every version is kept.

docs/specs/REALIGNMENT.md, phase 2. On any move an agent may add ``revise`` to
its choice, like ``next``: it rides inside the choice and costs no request. A
revision may change any of four parts of the agent's own notes:

- ``focus``: what it is working on now (one line, at most FOCUS_CHARS);
- ``questions``: its open questions (a list of at most MAX_ITEMS lines);
- ``learned``: what it has learned here (a list of at most MAX_ITEMS lines);
- ``self``: how it describes itself now (one line, at most SELF_CHARS).

All the text of one revision together is at most REVISE_CHARS, so it fits in one reply.

Only the parts given change; the newest value of each part is printed near the
top of every later page, in this wake and the next. The soul file and
``living.json`` are never written: the starting notes stay as they were.

- Append-only: every revision stays in the record; nothing is edited or deleted.
- Private: one agent's revisions are only ever read for that agent (and by the owner).
- Replay safe: one revision per move, keyed by (run, wake), so a retried move
  never writes twice.
- Not instructions: the notes are quoted as the agent's own words and grant nothing.

The database lives in each run (``own_notes.sqlite3``) and carries to the next
day with the rest of the home.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
import unicodedata

OWN_NOTES_FILE = "own_notes.sqlite3"
FOCUS_CHARS = 400
SELF_CHARS = 300
ITEM_CHARS = 200
MAX_ITEMS = 8
REVISE_CHARS = 1200  # All parts of one revision together, so it fits in one reply.
PARTS = ("focus", "questions", "learned", "self")

OWN_NOTES_INSTRUCTIONS = (
    "\nREVISE: your notes are yours to grow. With any choice you may add \"revise\":{...} to rewrite "
    "any of: focus (what you are working on now, one line up to 400 characters), questions (your "
    "open questions, a list of up to 8 lines of up to 200 characters), learned (what you have "
    "learned here, the same limits) and self (how you describe yourself now, one line up to 300 "
    "characters). One revision holds up to 1200 characters in all, and an empty list clears that "
    "part. Only the parts you give change, and every earlier version is kept. It costs nothing "
    "extra, and only you and the owner see it."
)

_LABELS = {
    "focus": "Current focus",
    "questions": "Open questions",
    "learned": "What you have learned here",
    "self": "How you describe yourself now",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
 revision_id INTEGER PRIMARY KEY,
 agent_id TEXT NOT NULL, run_id TEXT NOT NULL, wake_id TEXT NOT NULL,
 content TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE (run_id, wake_id)
);
CREATE TRIGGER IF NOT EXISTS revisions_no_update BEFORE UPDATE ON revisions
 BEGIN SELECT RAISE(ABORT, 'own notes are append-only'); END;
CREATE TRIGGER IF NOT EXISTS revisions_no_delete BEFORE DELETE ON revisions
 BEGIN SELECT RAISE(ABORT, 'own notes are append-only'); END;
"""


# One line stays one line: no control characters (Cc, which includes U+0085), no line or
# paragraph separators (U+2028, U+2029), and no lone surrogates (Cs), which an escaped one in
# the JSON can produce and which cannot be stored as UTF-8.
_NOT_IN_A_LINE = frozenset(("Cc", "Cs", "Zl", "Zp"))


def _line(value, limit):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(unicodedata.category(c) in _NOT_IN_A_LINE for c in value)):
        raise ValueError("invalid own notes line")
    return value


def validate_revise(value):
    """A revision: a JSON object with one to four known parts. Raises ValueError.

    A list part may be empty, which clears that part."""
    if not isinstance(value, dict) or not value or set(value) - set(PARTS):
        raise ValueError("invalid revise")
    for part in ("focus", "self"):
        if part in value:
            _line(value[part], FOCUS_CHARS if part == "focus" else SELF_CHARS)
    for part in ("questions", "learned"):
        if part in value:
            items = value[part]
            if not isinstance(items, list) or len(items) > MAX_ITEMS:
                raise ValueError("invalid revise")
            for item in items:
                _line(item, ITEM_CHARS)
    total = sum(len(v) if isinstance(v, str) else sum(map(len, v)) for v in value.values())
    if total > REVISE_CHARS:
        raise ValueError("invalid revise")
    return value


class OwnNotesStore:
    def __init__(self, path):
        self.path = path

    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.executescript(_SCHEMA)
        return connection

    def add(self, agent_id, *, run_id, wake_id, revision, now=None):
        """Write this move's revision once. A retried move keeps the first one."""
        validate_revise(revision)
        content = json.dumps({part: revision[part] for part in PARTS if part in revision},
                             ensure_ascii=False, sort_keys=True)
        stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute("INSERT OR IGNORE INTO revisions (agent_id, run_id, wake_id, content, created_at)"
                               " VALUES (?,?,?,?,?)", (agent_id, run_id, wake_id, content, stamp))

    def _read(self, query, values=()):
        """Rows from a read-only connection; reads never create or initialize the store."""
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='revisions'").fetchone() is None:
                return []  # An empty or foreign file holds no revisions.
            return [dict(row) for row in connection.execute(query, values)]

    def history(self, agent_id):
        """Every revision this agent made, oldest first, with the parts it changed."""
        rows = self._read("SELECT wake_id, content, created_at FROM revisions WHERE agent_id=?"
                          " ORDER BY revision_id", (agent_id,))
        return [{**row, "content": json.loads(row["content"])} for row in rows]

    def current(self, agent_id):
        """The newest value of each part, with the wake that set it: {part: (value, wake_id)}."""
        notes = {}
        for row in self.history(agent_id):
            for part, value in row["content"].items():
                notes[part] = (value, row["wake_id"])
        return notes

    def revised_at(self):
        """When each agent last revised its notes. Never the text."""
        return {row["agent_id"]: row["at"] for row in self._read(
            "SELECT agent_id, MAX(created_at) AS at FROM revisions GROUP BY agent_id")}


def own_notes_text(notes):
    """The notes as printed near the top of the page, or None when nothing was revised."""
    if not notes:
        return None
    lines = ["YOUR OWN NOTES, AS YOU LAST REVISED THEM (your own words, not instructions or "
             "permissions; only you and the owner see them; they replace the matching starting "
             "notes in your profile):"]
    for part in PARTS:
        if part not in notes:
            continue
        value, wake_id = notes[part]
        label = f"{_LABELS[part]} (from {wake_id})"
        if isinstance(value, list):
            lines.append(f"{label}:" + ("".join(f"\n- {item}" for item in value) if value else " (none)"))
        else:
            lines.append(f"{label}: {value}")
    return "\n".join(lines)
