"""Where I left off: one "next" line an agent leaves for its future self.

docs/specs/LEFT_OFF.md, phase 1. On any move an agent may add ``next`` to its
choice: one line, at most LINE_CHARS. It rides inside the choice, so it costs
no request. The newest line is printed at the top of every later page, through
the rest of the wake and into the next, until the agent replaces it.

- One line, replaced: only the newest line is shown. It never fills up.
- Append-only: every line stays in the record; nothing is edited or deleted.
- Private: one agent's lines are only ever read for that agent.
- Replay safe: one line per move, keyed by (run, wake), so a retried move
  never writes twice.

The database lives in each run (``left_off.sqlite3``) and carries to the next
day with the rest of the home.
"""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3

LEFT_OFF_FILE = "left_off.sqlite3"
LINE_CHARS = 300

LEFT_OFF_INSTRUCTIONS = (
    "\nNEXT: with any choice you may add \"next\":<one line, at most 300 characters> saying what you "
    "mean to do next. It costs nothing extra, only you see it, and it opens every later page, in this "
    "wake and the next, until you write a new one. No line is owed."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lines (
 line_id INTEGER PRIMARY KEY,
 agent_id TEXT NOT NULL, run_id TEXT NOT NULL, wake_id TEXT NOT NULL,
 content TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE (run_id, wake_id)
);
CREATE TRIGGER IF NOT EXISTS lines_no_update BEFORE UPDATE ON lines
 BEGIN SELECT RAISE(ABORT, 'next lines are append-only'); END;
CREATE TRIGGER IF NOT EXISTS lines_no_delete BEFORE DELETE ON lines
 BEGIN SELECT RAISE(ABORT, 'next lines are append-only'); END;
"""


def validate_next(value):
    """A next line: one line of text, 1-300 characters. Raises ValueError."""
    if (not isinstance(value, str) or not value.strip() or len(value) > LINE_CHARS
            or any(ord(c) < 32 for c in value)):
        raise ValueError("invalid next line")
    return value


class LeftOffStore:
    def __init__(self, path):
        self.path = path

    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.executescript(_SCHEMA)
        return connection

    def add(self, agent_id, *, run_id, wake_id, content, now=None):
        """Write this move's line once. A retried move keeps the first line."""
        validate_next(content)
        stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute("INSERT OR IGNORE INTO lines (agent_id, run_id, wake_id, content, created_at)"
                               " VALUES (?,?,?,?,?)", (agent_id, run_id, wake_id, content, stamp))

    def _read(self, query, values=()):
        """Rows from a read-only connection; reads never create or initialize the store."""
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lines'").fetchone() is None:
                return []  # An empty or foreign file holds no lines.
            return [dict(row) for row in connection.execute(query, values)]

    def latest(self, agent_id):
        """The newest line for this agent, or None."""
        rows = self._read("SELECT wake_id, content, created_at FROM lines WHERE agent_id=?"
                          " ORDER BY line_id DESC LIMIT 1", (agent_id,))
        return rows[0] if rows else None

    def set_at(self):
        """When each agent last wrote a line, for the Heartbeat page. Never the text."""
        return {row["agent_id"]: row["at"] for row in self._read(
            "SELECT agent_id, MAX(created_at) AS at FROM lines GROUP BY agent_id")}


def left_off_text(line):
    """The line as printed at the top of the page, or None when there is none."""
    if line is None:
        return None
    return f"WHERE YOU LEFT OFF (your own \"next\" line from {line['wake_id']}; only you see it):\n{line['content']}"
