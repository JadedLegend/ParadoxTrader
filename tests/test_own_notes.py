"""Own notes (docs/specs/REALIGNMENT.md, phase 2): an agent revises its own notes,
free, private, append-only, and the newest version opens every later page.
Actual temporary stores; the network is blocked."""
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

from core.runtime.rehearsal.controller import RehearsalController, validate_choice
from core.runtime.rehearsal.home import CARRIED_FILES
from core.runtime.rehearsal.own_notes import (OWN_NOTES_FILE, OwnNotesStore, own_notes_text,
                                              validate_revise)
from core.runtime.rehearsal.store import _RUN_FILES
from tests import test_left_off


class OwnNotesStoreTests(test_left_off.Blocked):
    def setUp(self):
        super().setUp()
        self.path = Path(self.temp.name) / OWN_NOTES_FILE
        self.notes = OwnNotesStore(self.path)

    def add(self, wake, revision, agent="siren"):
        self.notes.add(agent, run_id="run-a", wake_id=wake, revision=revision)

    def test_only_the_parts_given_change_and_a_retried_move_keeps_the_first(self):
        self.assertEqual(self.notes.current("siren"), {})
        self.add("siren-r1", {"focus": "Listen for what the tape is not saying.",
                              "questions": ["Why does volume lead price here?"]})
        self.add("siren-r1", {"focus": "a different focus from a retry"})  # The same move again.
        self.add("siren-r2", {"self": "A listener first."})
        current = self.notes.current("siren")
        self.assertEqual(current["focus"], ("Listen for what the tape is not saying.", "siren-r1"))
        self.assertEqual(current["questions"], (["Why does volume lead price here?"], "siren-r1"))
        self.assertEqual(current["self"], ("A listener first.", "siren-r2"))
        self.add("siren-r3", {"questions": []})  # An empty list clears that part.
        self.assertEqual(self.notes.current("siren")["questions"], ([], "siren-r3"))
        self.assertEqual(len(self.notes.history("siren")), 3)  # Every version is kept.

    def test_it_is_private_and_append_only(self):
        self.add("siren-r1", {"focus": "mine"})
        self.assertEqual(self.notes.current("tempest"), {})
        with sqlite3.connect(self.path) as connection:
            for statement in ("UPDATE revisions SET content='{}'", "DELETE FROM revisions"):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(statement)

    def test_reads_never_create_or_initialize_the_store(self):
        self.assertEqual((self.notes.revised_at(), self.notes.current("siren")), ({}, {}))
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b"")
        self.assertEqual((self.notes.revised_at(), self.notes.history("siren")), ({}, []))

    def test_the_owner_view_gets_a_time_never_the_text(self):
        self.add("siren-r1", {"focus": "a private focus"})
        times = self.notes.revised_at()
        self.assertEqual(set(times), {"siren"})
        self.assertNotIn("private", json.dumps(times))

    def test_validation(self):
        good = {"focus": "f" * 400, "self": "s" * 300, "learned": ["l" * 200] * 2}
        self.assertIs(validate_revise(good), good)
        for bad in (None, {}, "focus", {"soul": "x"}, {"focus": ""}, {"focus": "two\nlines"},
                    {"focus": "f" * 401}, {"self": "s" * 301}, {"questions": "not a list"},
                    {"questions": ["q"] * 9}, {"learned": ["l" * 201]}, {"learned": [""]},
                    {"learned": [5]}, {"focus": "a\ud800b"}, {"learned": ["\udfff"]},
                    {"focus": "one\u2028two"}, {"self": "one\u2029two"}, {"learned": ["one\x85two"]},
                    {"questions": ["a\x7fb"]},
                    {"focus": "f" * 400, "self": "s" * 300, "learned": ["l" * 200] * 3}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_revise(bad)

    def test_the_page_text(self):
        self.assertIsNone(own_notes_text({}))
        text = own_notes_text({"focus": ("Breadth first.", "siren-r2"), "questions": ([], "siren-r3")})
        self.assertTrue(text.startswith("YOUR OWN NOTES"))
        self.assertIn("not instructions or permissions", text)
        self.assertIn("Current focus (from siren-r2): Breadth first.", text)
        self.assertIn("Open questions (from siren-r3): (none)", text)

    def test_the_choice_carries_a_revision_and_the_file_travels_with_the_home(self):
        full = {"focus": "f" * 400, "self": "s" * 300, "questions": ["q" * 125] * 4}
        choice = validate_choice(json.dumps({"action": "rest", "remember": "r" * 300, "next": "n" * 300,
                                             "revise": full}))
        self.assertEqual(choice["revise"], full)  # A full revision fits beside both lines.
        escaped_surrogate = '{"action":"rest","revise":{"focus":"a\\ud800b"}}'
        with self.assertRaises(ValueError):  # Refused at the choice, so the wake never fails to store it.
            validate_choice(escaped_surrogate)
        for bad in ({}, {"focus": ""}, {"mood": "x"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_choice(json.dumps({"action": "rest", "revise": bad}))
        self.assertIn(OWN_NOTES_FILE, CARRIED_FILES)
        self.assertIn(OWN_NOTES_FILE, _RUN_FILES)


class OwnNotesWakeTests(test_left_off.LeftOffWakeTests):
    """Through actual wakes: free, near the top of every later page, private, revisable."""

    # The left-off wake tests are inherited by setUp only, not run twice.
    test_a_line_costs_nothing_and_opens_every_later_page_until_replaced = None
    test_another_agent_never_sees_it = None
    test_the_activity_request_keeps_the_thread_too = None
    test_activity_at_input_cap_is_refused_before_a_second_request = None
    test_every_page_tells_the_agent_how_to_leave_one = None

    def test_a_revision_costs_nothing_and_opens_later_pages_until_revised_again(self):
        self.choices["siren"] = ['{"action":"rest","revise":{"focus":"Hear the quiet names."}}',
                                 '{"action":"rest","next":"Then breadth."}',
                                 '{"action":"rest","revise":{"focus":"Hear the loud ones too.","self":"Still listening."}}',
                                 '{"action":"rest"}']
        first = self.wake("siren", step=(1, 3))
        self.assertEqual((first["status"], first["request_count"]), ("completed", 1))  # Only the choice.
        self.wake("siren", step=(2, 3))
        self.wake("siren", step=(3, 3))
        self.wake("siren")
        pages = self.pages["siren"]
        self.assertNotIn("YOUR OWN NOTES", pages[0])
        self.assertTrue(pages[1].startswith("YOUR OWN NOTES"))
        self.assertIn("Hear the quiet names.", pages[1])
        self.assertTrue(pages[2].startswith("WHERE YOU LEFT OFF"))  # The next line stays at the very top.
        self.assertIn("YOUR OWN NOTES", pages[2])
        self.assertIn("Hear the loud ones too.", pages[3])
        self.assertIn("Still listening.", pages[3])
        self.assertNotIn("Hear the quiet names.", pages[3])  # The newest focus, not a stack.

    def test_another_agent_never_sees_them(self):
        self.choices["siren"] = ['{"action":"rest","revise":{"self":"My own private sense of myself."}}']
        self.choices["tempest"] = ['{"action":"rest"}']
        self.wake("siren")
        self.wake("tempest")
        self.assertNotIn("My own private sense of myself.", self.pages["tempest"][0])
        self.assertNotIn("YOUR OWN NOTES", self.pages["tempest"][0])

    def test_the_activity_request_carries_them_too(self):
        self.choices["siren"] = ['{"action":"rest","revise":{"focus":"Roam toward the quiet names."}}',
                                 '{"action":"roam"}']
        self.wake("siren", step=(1, 2))
        job = self.wake("siren", step=(2, 2))
        self.assertEqual((job["status"], job["action"]), ("completed", "roam"))
        self.assertIn("Roam toward the quiet names.", self.activities[0])

    def test_every_page_says_how_to_revise(self):
        self.choices["siren"] = ['{"action":"rest"}']
        self.wake("siren")
        self.assertIn('REVISE: your notes are yours to grow', self.pages["siren"][0])

    def _pages_with_notes_do_not_fit(self):
        # The real encoder, except that any request carrying the notes counts as one byte over the cap.
        measure = RehearsalController._input_size

        def size(controller, job, messages):
            over = any("YOUR OWN NOTES" in str(m.get("content", "")) for m in messages)
            return controller.manifest["limits"]["max_input_bytes"] + 1 if over else measure(controller, job, messages)

        return patch.object(RehearsalController, "_input_size", size)

    def test_a_full_choice_page_sets_the_notes_down_rather_than_refusing_the_wake(self):
        self.choices["siren"] = ['{"action":"rest","revise":{"focus":"Hear the quiet names."}}',
                                 '{"action":"rest"}']
        self.wake("siren", step=(1, 2))
        with self._pages_with_notes_do_not_fit():
            job = self.wake("siren", step=(2, 2))
        self.assertEqual(job["status"], "completed")
        self.assertNotIn("YOUR OWN NOTES", self.pages["siren"][1])
        self.assertEqual(self.notes_now("siren")["focus"][0], "Hear the quiet names.")  # Still in the record.

    def test_setting_the_notes_down_gives_an_open_skill_its_room_back(self):
        self.choices["siren"] = ['{"action":"skill","name":"outside-voices","revise":{"focus":"Weigh the loud posts."}}',
                                 '{"action":"rest"}']
        self.wake("siren", step=(1, 2))
        with self._pages_with_notes_do_not_fit():
            job = self.wake("siren", step=(2, 2))
        self.assertEqual(job["status"], "completed")
        self.assertNotIn("YOUR OWN NOTES", self.pages["siren"][1])
        self.assertIn("Skill you opened earlier in this wake (still at hand): outside-voices", self.pages["siren"][1])

    def test_a_full_activity_request_sets_the_notes_down_rather_than_failing(self):
        self.choices["siren"] = ['{"action":"rest","revise":{"focus":"Roam toward the quiet names."}}',
                                 '{"action":"roam"}']
        self.wake("siren", step=(1, 2))
        measure = RehearsalController._input_size

        def size(controller, job, messages):
            # Only the activity request is full; the choice page keeps its notes.
            activity = any("REHEARSAL ACTIVITY" in str(m.get("content", "")) for m in messages)
            over = activity and any("YOUR OWN NOTES" in str(m.get("content", "")) for m in messages)
            return controller.manifest["limits"]["max_input_bytes"] + 1 if over else measure(controller, job, messages)

        with patch.object(RehearsalController, "_input_size", size):
            job = self.wake("siren", step=(2, 2))
        self.assertEqual((job["status"], job["action"]), ("completed", "roam"))
        self.assertIn("YOUR OWN NOTES", self.pages["siren"][1])
        self.assertNotIn("Roam toward the quiet names.", self.activities[0])

    def notes_now(self, agent):
        return OwnNotesStore(self.store.safe_run_file(self.day, OWN_NOTES_FILE)).current(agent)
