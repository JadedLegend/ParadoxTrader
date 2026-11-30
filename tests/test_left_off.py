"""Where I left off (docs/specs/LEFT_OFF.md, phase 1): one "next" line an agent leaves
for its future self, free, private, at the top of every later page until replaced.
Actual temporary stores; the network is blocked."""
import json
from pathlib import Path
import sqlite3
import socket
import tempfile
import unittest
from unittest.mock import patch

from core.runtime.rehearsal.controller import RehearsalController, validate_choice
from core.runtime.rehearsal.examples import ScriptedHTTP, ScriptedResponse
from core.runtime.rehearsal.home import CARRIED_FILES
from core.runtime.rehearsal.left_off import LEFT_OFF_FILE, LeftOffStore, left_off_text
from core.runtime.rehearsal.provider import OpenRouterTransport
from core.runtime.rehearsal.store import RehearsalStore
from tests.test_day_runs import day_manifest


class Blocked(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for target, name in ((socket.socket, "connect"), (socket, "create_connection")):
            blocked = patch.object(target, name, side_effect=AssertionError("network forbidden"))
            blocked.start()
            self.addCleanup(blocked.stop)


class LeftOffStoreTests(Blocked):
    def setUp(self):
        super().setUp()
        self.path = Path(self.temp.name) / LEFT_OFF_FILE
        self.lines = LeftOffStore(self.path)

    def add(self, wake, text, agent="tempest"):
        self.lines.add(agent, run_id="run-a", wake_id=wake, content=text)

    def test_the_newest_line_is_shown_and_a_retried_move_keeps_the_first(self):
        self.assertIsNone(self.lines.latest("tempest"))
        self.add("tempest-r1", "Check GLD after the rate news.")
        self.add("tempest-r1", "a different line from a retry")  # The same move again.
        self.assertEqual(self.lines.latest("tempest")["content"], "Check GLD after the rate news.")
        self.add("tempest-r2", "Write up the volatility gap.")
        self.assertEqual(self.lines.latest("tempest")["content"], "Write up the volatility gap.")

    def test_it_is_private_and_every_line_stays_in_the_record(self):
        self.add("tempest-r1", "first")
        self.add("tempest-r2", "second")
        self.assertIsNone(self.lines.latest("siren"))
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 2)
            for statement in ("UPDATE lines SET content='x'", "DELETE FROM lines"):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(statement)

    def test_reads_never_create_or_initialize_the_store(self):
        self.assertEqual((self.lines.set_at(), self.lines.latest("tempest")), ({}, None))
        self.assertFalse(self.path.exists())  # Reading a missing store creates nothing.
        self.path.write_bytes(b"")
        self.assertEqual((self.lines.set_at(), self.lines.latest("tempest")), ({}, None))
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0], 0)

    def test_the_heartbeat_page_gets_a_time_never_the_text(self):
        self.add("tempest-r1", "a private plan")
        times = self.lines.set_at()
        self.assertEqual(set(times), {"tempest"})
        self.assertNotIn("private", json.dumps(times))

    def test_the_page_text(self):
        self.assertIsNone(left_off_text(None))
        text = left_off_text({"wake_id": "tempest-r3", "content": "Look at breadth again."})
        self.assertTrue(text.startswith("WHERE YOU LEFT OFF"))
        self.assertIn("Look at breadth again.", text)

    def test_the_choice_carries_one_short_line(self):
        choice = validate_choice(json.dumps({"action": "rest", "remember": "keep this", "next": "then this"}))
        self.assertEqual(choice["next"], "then this")
        for bad in ("", "x" * 301, "two\nlines", 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_choice(json.dumps({"action": "rest", "next": bad}))
        long_both = json.dumps({"action": "rest", "remember": "r" * 300, "next": "n" * 300})
        self.assertEqual(validate_choice(long_both)["next"], "n" * 300)  # Both lines fit in one reply.
        self.assertIn(LEFT_OFF_FILE, CARRIED_FILES)


class LeftOffWakeTests(Blocked):
    """Through actual wakes: free, at the top of every later page, private, replaced."""

    def setUp(self):
        super().setUp()
        self.store = RehearsalStore(Path(self.temp.name) / "sessions")
        self.day = self.store.prepare(day_manifest(wakes=10))["run_id"]
        self.choices, self.pages = {}, {}
        scripted = ScriptedHTTP()

        self.activities = []

        def http(url, *, json=None, **kwargs):
            text = "\n".join(str(m.get("content", "")) for m in (json or {}).get("messages", []))
            if "REHEARSAL ACTIVITY" in text:
                self.activities.append(text)
            for owner, queue in self.choices.items():
                if "REHEARSAL CHOICE" in text and f"Stable owner ID: {owner}" in text and queue:
                    content = queue.pop(0)
                    self.pages.setdefault(owner, []).append(
                        next(m["content"] for m in json["messages"] if "REHEARSAL CHOICE" in str(m.get("content", ""))))
                    return ScriptedResponse({"id": "x", "model": json.get("model"), "provider": "scripted-offline",
                                             "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                                       "total_tokens": 2, "cost": "0"}})
            return scripted(url, json=json, **kwargs)

        self.http = http

    def wake(self, owner="tempest", step=None):
        return RehearsalController(self.store, self.day, transport=OpenRouterTransport(
            "scripted-offline", http_post=self.http)).run_wake(owner, step=step)

    def test_a_line_costs_nothing_and_opens_every_later_page_until_replaced(self):
        self.choices["tempest"] = ['{"action":"rest","next":"Compare breadth with yesterday."}',
                                   '{"action":"rest"}', '{"action":"rest","next":"Draft a call on GLD."}',
                                   '{"action":"rest"}']
        first = self.wake(step=(1, 3))
        self.assertEqual((first["status"], first["request_count"]), ("completed", 1))  # Only the choice.
        self.wake(step=(2, 3))
        self.wake(step=(3, 3))
        self.wake()  # The next wake.
        pages = self.pages["tempest"]
        self.assertNotIn("WHERE YOU LEFT OFF", pages[0])
        for page in pages[1:3]:
            self.assertTrue(page.startswith("WHERE YOU LEFT OFF"))  # The very top of the page.
            self.assertIn("Compare breadth with yesterday.", page)
        self.assertIn("Draft a call on GLD.", pages[3])
        self.assertNotIn("Compare breadth with yesterday.", pages[3])  # Replaced, not stacked.

    def test_another_agent_never_sees_it(self):
        self.choices["tempest"] = ['{"action":"rest","next":"My own private plan."}']
        self.choices["siren"] = ['{"action":"rest"}']
        self.wake()
        self.wake("siren")
        self.assertNotIn("My own private plan.", self.pages["siren"][0])
        self.assertNotIn("WHERE YOU LEFT OFF", self.pages["siren"][0])

    def test_the_activity_request_keeps_the_thread_too(self):
        self.choices["tempest"] = ['{"action":"rest","next":"Roam toward the volatility gap."}',
                                   '{"action":"roam"}']
        self.wake(step=(1, 2))
        job = self.wake(step=(2, 2))
        self.assertEqual((job["status"], job["action"]), ("completed", "roam"))
        self.assertEqual(len(self.activities), 1)  # The roam itself is a separate request.
        self.assertIn("Roam toward the volatility gap.", self.activities[0])

    def test_activity_at_input_cap_is_refused_before_a_second_request(self):
        self.choices["tempest"] = ['{"action":"rest","next":"Compare volatility."}', '{"action":"roam"}']
        self.wake(step=(1, 2))
        assemble = RehearsalController._activity_continuity

        def at_capacity(controller, job, messages, details, **kwargs):
            # Use the real encoder and the prepared profile. The activity alone fits exactly.
            messages = [dict(message) for message in messages]
            room = controller.manifest["limits"]["max_input_bytes"] - controller._input_size(job, messages)
            self.assertGreater(room, 0)
            messages[-1]["content"] += "x" * room
            return assemble(controller, job, messages, details, **kwargs)

        with patch.object(RehearsalController, "_activity_continuity", at_capacity):
            job = self.wake(step=(2, 2))
        self.assertEqual((job["status"], job["failure_code"]), ("failed", "input_bound_exceeded"))
        self.assertEqual(job["request_count"], 1)  # Only the choice was admitted.
        self.assertEqual(self.activities, [])


    def test_every_page_tells_the_agent_how_to_leave_one(self):
        self.choices["tempest"] = ['{"action":"rest"}']
        self.wake()
        self.assertIn('"next":<one line, at most 300 characters>', self.pages["tempest"][0])


if __name__ == "__main__":
    unittest.main()
