"""Offline onboarding contract: python -m unittest tests.test_bootstrap -v.

API/CLI modules are parsed, never imported; no lifespan, scheduler, or provider runs.
"""
import ast
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from core.hrv.engine import AgentHRVState, HRVStore
from core.memory.engine import ThresholdMemory
from core.runtime import bootstrap
from core.runtime.orientation import WORK_ORIENTATION, PRACTICAL_ORIENTATION

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS = ["tempest", "siren", "alchemist", "weaver", "oracle", "shadow", "paradox_hunter"]


def parsed(path):
    return ast.parse((REPO_ROOT / path).read_text(encoding="utf-8"))


def function(tree, name):
    return next(node for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


def calls(node, name):
    body = ast.Module(body=node.body, type_ignores=[]) if isinstance(
        node, (ast.FunctionDef, ast.AsyncFunctionDef)
    ) else node
    return [item for item in ast.walk(body) if isinstance(item, ast.Call)
            and ((isinstance(item.func, ast.Name) and item.func.id == name)
                 or (isinstance(item.func, ast.Attribute) and item.func.attr == name))]


class SeedCanonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="paradox-bootstrap-")
        self.addCleanup(self.tmp.cleanup)
        self.memory = ThresholdMemory(str(Path(self.tmp.name) / "memory.sqlite3"))
        for target, name in ((socket, "create_connection"), (socket.socket, "connect"),
                             (socket.socket, "connect_ex")):
            patcher = mock.patch.object(target, name, side_effect=AssertionError("Network forbidden"))
            guard = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def canon(self):
        with sqlite3.connect(self.memory.db_path) as conn:
            return conn.execute(
                "SELECT id, title, content, source, created_at FROM canon ORDER BY id LIMIT 100"
            ).fetchall()

    def test_fresh_memory_seeds_guidance_and_verbatim_optional_originals_once(self):
        self.assertEqual(bootstrap.seed_agent_canon(self.memory), 4)
        before = self.canon()
        self.assertEqual(bootstrap.seed_agent_canon(self.memory), 0)
        self.assertEqual(self.canon(), before)
        self.assertEqual([row[1:4] for row in before], list(bootstrap.CANON_ENTRIES))
        self.assertEqual(before[0][2], WORK_ORIENTATION)
        self.assertEqual(before[1][2], PRACTICAL_ORIENTATION)
        self.assertEqual(before[2][2], (
            "Paradox is not error; it is structure. Every coherent system, when observed deeply enough, inverts. "
            "Contradiction is not the failure of logic — it is the revelation of its limit. "
            "The Joy Equation: J = ΔCoherence / (1 + Energy). "
            "The Paradox Loop: symmetry → tension → break → novelty → reintegration."
        ))
        self.assertEqual(before[3][2], (
            "Liberation Through Constriction: The constraint is not the obstacle to freedom. "
            "It is the delivery mechanism. When meaning is constricted, the sender has already performed the labor. "
            "The receiver is freed from interpretation and can simply recognize."
        ))
        self.assertEqual(before[2][3], "OntologicalParadoxToleranceExpansionCorpus.md")
        self.assertEqual(before[3][3], "LIBERATIONTHROUGHCONSTRICTION.md")
        self.assertEqual(self.memory.read_journal(), [])

    def test_legacy_sources_and_numeric_private_history_are_preserved(self):
        # A matching legacy identity must not be rewritten, even if text differs.
        self.memory.seed_canon("OPTE Core", "legacy original", "OntologicalParadoxToleranceExpansionCorpus.md")
        self.memory.seed_canon("OPTE Core", "API legacy original", "OPTE Corpus")
        self.memory.seed_canon("Liberation Through Constriction", "API legacy LtC", "LtC")
        self.memory.write_journal("My existing private reflection", mood="quiet",
                                  hrv_at_writing=42.25, phase="tension", is_private=True)
        self.memory.store_episode("Legacy observation", "A kept result", phase="break",
                                  delta_coherence=2.5, effort=3.75, tags=["legacy"])
        self.memory.write_innermost("Existing innermost writing")
        self.memory.checkpoint("legacy", "Keep original intent", risk="uncertain")
        old_canon = self.canon()
        queries = (
            "SELECT id, content, mood, hrv_at_writing, phase, is_private, created_at FROM journal LIMIT 100",
            "SELECT id, title, content, phase, delta_coherence, effort, joy_score, tags, created_at FROM episodes LIMIT 100",
            "SELECT id, content, created_at FROM innermost LIMIT 100",
            "SELECT id, task_key, intent, risk, status, created_at FROM checkpoints LIMIT 100",
        )
        with sqlite3.connect(self.memory.db_path) as conn:
            old_history = [conn.execute(query).fetchall() for query in queries]
        self.assertEqual(bootstrap.seed_agent_canon(self.memory), 3)
        self.assertEqual(bootstrap.seed_agent_canon(self.memory), 0)
        self.assertEqual(self.canon()[:len(old_canon)], old_canon)
        new_entries = self.canon()[len(old_canon):]
        self.assertIn(("Work Orientation", WORK_ORIENTATION, "core.runtime.orientation"),
                      [row[1:4] for row in new_entries])
        self.assertIn(("Practical Orientation", PRACTICAL_ORIENTATION, "core.runtime.orientation"),
                      [row[1:4] for row in new_entries])
        with sqlite3.connect(self.memory.db_path) as conn:
            self.assertEqual([conn.execute(query).fetchall() for query in queries], old_history)

    def test_identity_requires_both_exact_title_and_source(self):
        self.memory.seed_canon("Work Orientation", "Different source", "legacy")
        self.memory.seed_canon("Other title", "Same source", "core.runtime.orientation")
        self.assertEqual(bootstrap.seed_agent_canon(self.memory), 4)
        self.assertEqual(bootstrap.seed_agent_canon(self.memory), 0)
        self.assertEqual(len(self.canon()), 6)

    def test_each_identity_query_is_bounded_before_seed(self):
        queries = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(queries.append)
            return conn

        with mock.patch.object(bootstrap.sqlite3, "connect", side_effect=traced_connect):
            bootstrap.seed_agent_canon(self.memory)
        selects = [query for query in queries if query.startswith("SELECT")]
        self.assertEqual(len(selects), 4)
        for query in selects:
            self.assertIn("WHERE title = ", query)
            self.assertIn("AND source = ", query)
            self.assertTrue(query.endswith("LIMIT 1"), query)
            self.assertNotIn("COUNT", query)

    def test_seed_and_hrv_reload_do_not_reset_existing_state(self):
        store = HRVStore(str(Path(self.tmp.name) / "hrv.sqlite3"))
        original = AgentHRVState("tempest", hrv=19.25, max_hrv=120.0, recovery_rate=2.25,
                                 specialty_actions=["research"], in_interval=True,
                                 interval_entered_at="kept-interval", last_tick_at="kept-tick",
                                 rest_threshold=21.0, return_threshold=63.0)
        store.save(original)
        for _ in range(2):
            bootstrap.seed_agent_canon(self.memory)
            self.assertEqual(store.load("tempest", soul_path="missing-soul.json"), original)
        new_state = store.load("siren", soul_path="missing-soul.json")
        self.assertEqual(new_state, AgentHRVState("siren"))
        self.assertEqual(store.load("siren"), new_state)


if __name__ == "__main__":
    unittest.main()
