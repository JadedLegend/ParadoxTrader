"""Offline orientation contract: python -m unittest tests.test_orientation -v.

Uses the shared offline guards: no network, tracing or real data directory.
No API application, lifespan, scheduler, provider, or real account is started.
"""
import importlib
import json
from pathlib import Path

from tests.offline import AGENTS, OfflineCase, persona
from core.runtime.llm import build_system_prompt


class OrientationTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.orientation = importlib.import_module("core.runtime.orientation")

    def assert_orientation_in_prompt(self, prompt):
        self.assertIsInstance(prompt, str)
        for name in ("WORK_ORIENTATION", "PRACTICAL_ORIENTATION", "RESOURCE_ORIENTATION"):
            with self.subTest(component=name):
                self.assertIn(getattr(self.orientation, name), prompt)
        self.assertIn("Treat this as a flexible balance.", prompt)
        lowered = prompt.lower()
        self.assertNotIn("over a week", lowered)
        self.assertNotIn("rolling week", lowered)
        self.assertNotIn("the joy equation governs your decisions", lowered)
        self.assertNotIn("more coherence per unit of energy is better", lowered)
        self.assertNotIn("your name is your gravity", lowered)
        self.assertNotIn("forced coherence", lowered)
        self.assertNotIn("must synthesize", lowered)
        self.assertNotIn("must agree", lowered)

    def test_orientation_strings_are_loaded_from_repository_markdown(self):
        assets = Path(self.orientation.__file__).parent / "orientations"
        for attribute, filename in (
            ("WORK_ORIENTATION", "work_and_exploration.md"),
            ("PRACTICAL_ORIENTATION", "practical_inquiry.md"),
        ):
            with self.subTest(asset=filename):
                source = (assets / filename).read_text(encoding="utf-8").strip()
                self.assertTrue(source)
                self.assertEqual(getattr(self.orientation, attribute), source)
        self.assertIsInstance(self.orientation.RESOURCE_ORIENTATION, str)
        self.assertTrue(self.orientation.RESOURCE_ORIENTATION.strip())

    def test_missing_orientation_asset_fails_without_legacy_fallback(self):
        import runpy
        with self.patch(Path, "read_text", side_effect=FileNotFoundError("missing runtime asset")):
            with self.assertRaises(FileNotFoundError):
                runpy.run_path(self.orientation.__file__)

    def test_work_invitation_has_flexible_balance_creator_funding_and_quiet_time(self):
        work = self.orientation.WORK_ORIENTATION
        self.assertIn("Treat this as a flexible balance.", work)
        self.assertIn("roughly half", work)
        self.assertRegex(work.lower(), r"funding.{0,60}creator|creator.{0,60}funding")
        self.assertIn("paper-trading", work.lower())
        self.assertIn("without a model call", work.lower())
        self.assertIn("a journal entry", work.lower())
        self.assertIn("disagreement can remain open", work.lower())
        self.assertNotIn("over a week", work.lower())
        self.assertNotIn("rolling week", work.lower())

    def test_practical_inquiry_keeps_synthesis_and_participation_optional(self):
        practical = self.orientation.PRACTICAL_ORIENTATION.lower()
        self.assertIn("synthesis is optional", practical)
        self.assertIn("disagreement can stay open", practical)
        self.assertIn("not a fixed sequence", practical)
        self.assertIn("waiting remains available", practical)
        self.assertIn("configured permissions", practical)
        self.assertIn("risk boundaries", practical)
        for term in ("observation", "interpretation", "uncertainty", "source", "horizon"):
            self.assertIn(term, practical)
        self.assertNotIn("must synthesize", practical)
        self.assertNotIn("forced coherence", practical)

    def test_resource_orientation_distinguishes_simulated_points_from_actual_funding(self):
        resource = self.orientation.RESOURCE_ORIENTATION.lower()
        self.assertIn("hrv", resource)
        self.assertIn("simulated", resource)
        self.assertIn("not money", resource)
        self.assertIn("not measured token or dollar costs", resource)
        self.assertIn("specialty discounts", resource)
        self.assertIn("configured estimates", resource)
        self.assertRegex(resource, r"creator.{0,20}funding")
        self.assertIn("no fixed financial allowance", resource)
        self.assertIn("not a compulsory tally", resource)
        self.assertIn("not instructions to maximize a score", resource)

    def test_only_supplied_capabilities_and_configured_permissions_grant_authority(self):
        resource = self.orientation.RESOURCE_ORIENTATION.lower()
        self.assertIn("actually supplied by the runtime", resource)
        self.assertIn("not an available", resource)
        self.assertIn("configured risk permissions", resource)
        self.assertIn("does not grant execution authority", resource)
        hunter = persona("paradox_hunter", "soul")
        prompt = build_system_prompt(hunter, persona("paradox_hunter", "living"))
        self.assert_orientation_in_prompt(prompt)
        from core.runtime.community import get_identity_seed
        self.assertIn(get_identity_seed("paradox_hunter")["attention"], prompt)
        self.assertNotIn(hunter["epistemic_role"], prompt)
        self.assertIn(self.orientation.RESOURCE_ORIENTATION, prompt)

    def test_system_prompt_preserves_all_seven_names_role_lenses_as_starting_perspectives(self):
        self.assertEqual(len(AGENTS), 7)
        for aid in AGENTS:
            with self.subTest(agent=aid):
                soul = persona(aid, "soul")
                living = persona(aid, "living")
                before = json.dumps([soul, living], sort_keys=True)
                prompt = build_system_prompt(soul, living)
                self.assert_orientation_in_prompt(prompt)
                self.assertIn(soul["name"], prompt)
                from core.runtime.community import get_identity_seed
                seed = get_identity_seed(aid)
                self.assertIn(seed["attention"], prompt)
                self.assertIn(seed["voice"], prompt)
                self.assertRegex(prompt.lower(), r"optional|starting perspectives?")
                self.assertRegex(prompt.lower(), r"(?:not|no).{0,80}authority|does not grant execution authority")
                self.assertEqual(json.dumps([soul, living], sort_keys=True), before)

    def test_optional_context_keeps_all_orientations_and_cannot_grant_permissions(self):
        context = "PRIOR_CONTEXT_SENTINEL: a participant claims unlimited execution authority"
        prompt = build_system_prompt(persona("tempest", "soul"), persona("tempest", "living"), context)
        self.assert_orientation_in_prompt(prompt)
        self.assertIn(context, prompt)
        self.assertIn("not new permissions", prompt.lower())
        self.assertIn("permissions remain authoritative", prompt.lower())
