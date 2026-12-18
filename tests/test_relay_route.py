"""The RelayAI route beside OpenRouter (docs/specs/RELAY_ROUTE.md). Offline: every
request is injected and sockets are blocked."""
from pathlib import Path
import re
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.runtime.rehearsal import relay
from core.runtime.rehearsal.provider import (
    AGENT_IDS, CAPABILITIES, LIMIT_CEILINGS, ManifestError, OpenRouterTransport, ProviderError,
    catalog_snapshot, validate_manifest,
)
from core.runtime.rehearsal.store import RehearsalStore

REPO = Path(__file__).resolve().parents[1]
KEY_OR = "sk-or-openrouter-fake-key-0000000000"
KEY_RELAY = "relay-fake-key-1111111111"


def mixed_models():
    models = {owner: "example/" + owner for owner in AGENT_IDS}
    models["tempest"] = "relayai/gpt-6-luna"
    return models


def real_manifest(models):
    open_rows = [{"id": m, "context_length": 65536, "max_completion_tokens": 1024,
                  "supported_parameters": ["max_tokens"],
                  "pricing": {"prompt": "0.000001", "completion": "0.000002", "request": "0.001"}}
                 for m in sorted(set(models.values())) if not relay.is_relay(m)]
    snapshot = catalog_snapshot(models, {"data": open_rows + relay.catalog_rows(models.values())})
    return {"schema_version": 1, "mode": "real", "agent_models": models,
            "limits": dict(LIMIT_CEILINGS, budget_usd="10"),
            "catalog_snapshot": snapshot, "capabilities": list(CAPABILITIES)}


class Response:
    def __init__(self, *, status=200, model="gpt-6-luna", usage=None, finish="stop"):
        self.status_code = status
        self.data = {"choices": [{"message": {"content": '{"action":"rest"}'}, "finish_reason": finish}]}
        if model is not None:
            self.data["model"] = model
        if usage is not None:
            self.data["usage"] = usage

    def json(self):
        return self.data


class RelayTransportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        blocked = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        blocked.start()
        self.addCleanup(blocked.stop)
        self.store = RehearsalStore(temp.name)
        self.run_id = self.store.prepare(real_manifest(mixed_models()))["run_id"]
        self.token = self.store.begin(self.run_id)
        self.calls = []

    def call(self, agent="tempest", response=None, *, api_key=KEY_OR, relay_key=KEY_RELAY):
        job = self.store.claim_job(self.run_id, f"{agent}-r1", self.token)

        def http(url, **request):
            self.calls.append((url, request))
            return response or Response(model="gpt-6-luna" if agent == "tempest" else "example/" + agent)
        transport = OpenRouterTransport(api_key, relay_key=relay_key, http_post=http, is_live=True)
        return transport.generate(store=self.store, run_id=self.run_id, token=self.token,
                                  wake_id=job["wake_id"], agent_id=agent, activity="choice",
                                  messages=[{"role": "user", "content": "bounded prompt"}])

    def events(self):
        return self.store.list_requests(self.run_id)["events"]

    def test_a_relay_model_goes_to_the_relay_with_its_own_key(self):
        self.assertEqual(self.call(), '{"action":"rest"}')
        url, request = self.calls[0]
        self.assertEqual(url, relay.CHAT_URL)
        self.assertEqual(request["headers"]["Authorization"], "Bearer " + KEY_RELAY)
        self.assertFalse(request["allow_redirects"])
        payload = request["json"]
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertIn("max_completion_tokens", payload)
        for field in ("provider", "max_tokens"):
            self.assertNotIn(field, payload)
        event = self.events()[0]
        self.assertEqual(event["response_model"], "relayai/gpt-6-luna")
        self.assertEqual(event["reserved_usd"], "0")

    def test_an_openrouter_model_is_unchanged(self):
        self.call(agent="siren")
        url, request = self.calls[0]
        self.assertEqual(url, "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request["headers"]["Authorization"], "Bearer " + KEY_OR)
        self.assertEqual(request["json"]["model"], "example/siren")
        self.assertIn("provider", request["json"])

    def test_relay_cost_is_unknown_and_counts_nothing(self):
        self.call(response=Response(usage={"prompt_tokens": 10, "completion_tokens": 5, "cost": 12}))
        event = self.events()[0]
        self.assertEqual(event["cost_status"], "unknown")
        self.assertIsNone(event["cost_usd"])
        self.assertEqual(event["input_tokens"], 10)
        self.assertEqual(self.store.get_run(self.run_id)["counted_usd"], "0")

    def test_a_relay_error_with_a_cost_still_records_it_unknown(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(response=Response(status=500, usage={"cost": 3}))
        self.assertEqual(caught.exception.code, "http_unconfirmed")
        self.assertEqual(self.events()[0]["cost_status"], "unknown")
        self.assertEqual(self.store.get_run(self.run_id)["counted_usd"], "0")

    def test_a_different_or_malformed_model_name_is_a_mismatch(self):
        for echoed in ("gpt-6-sol", "bad name with spaces"):
            with self.subTest(echoed=echoed):
                self.setUp()
                with self.assertRaises(ProviderError) as caught:
                    self.call(response=Response(model=echoed))
                self.assertEqual(caught.exception.code, "returned_model_mismatch")
                self.assertIsNone(self.events()[0]["response_model"])

    def test_a_missing_route_key_fails_before_anything_is_reserved(self):
        with self.assertRaises(ProviderError) as caught:
            self.call(relay_key=None)
        self.assertEqual(caught.exception.code, "route_key_missing")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.events(), [])

    def test_the_other_route_still_works_without_the_missing_key(self):
        self.assertEqual(self.call(agent="siren", relay_key=None), '{"action":"rest"}')

    def test_the_relay_key_alone_is_enough_to_build_a_transport(self):
        self.assertEqual(self.call(api_key=None), '{"action":"rest"}')
        with self.assertRaises(ProviderError):
            OpenRouterTransport(None, relay_key=None, http_post=lambda *a, **k: None, is_live=True)

    def test_neither_key_reaches_the_request_record(self):
        self.call()
        self.call(agent="siren")
        text = repr(self.events())
        self.assertNotIn(KEY_RELAY, text)
        self.assertNotIn(KEY_OR, text)


class RelayCatalogTests(unittest.TestCase):
    def test_a_mixed_snapshot_freezes_both_kinds_of_row(self):
        manifest = validate_manifest(real_manifest(mixed_models()))
        rows = {row["id"]: row for row in manifest["catalog_snapshot"]["models"]}
        self.assertEqual(rows["relayai/gpt-6-luna"]["pricing"], {"prompt": "0", "completion": "0", "request": "0"})
        self.assertEqual(manifest["catalog_snapshot"]["source"], "openrouter")

    def test_an_unknown_relay_model_is_absent(self):
        models = mixed_models()
        models["tempest"] = "relayai/not-a-model"
        with self.assertRaises(ManifestError) as caught:
            real_manifest(models)
        self.assertEqual(str(caught.exception), "selected_model_absent")

    def test_a_frozen_run_survives_a_model_leaving_the_table(self):
        manifest = real_manifest(mixed_models())
        with patch.dict(relay.MODELS, clear=True):
            self.assertEqual(validate_manifest(manifest)["agent_models"]["tempest"], "relayai/gpt-6-luna")

    def test_a_relay_only_prepare_never_fetches_openrouter(self):
        sys.path.insert(0, str(REPO / "scripts"))
        import rehearsal as cli
        models = {owner: "relayai/gpt-6-luna" for owner in AGENT_IDS}
        with patch("requests.get", side_effect=AssertionError("no catalog fetch")):
            manifest = cli.manifest_for("real", models=models, fetch_catalog=True, budget_usd="5")
        self.assertEqual([row["id"] for row in manifest["catalog_snapshot"]["models"]], ["relayai/gpt-6-luna"])

    def test_the_dashboard_list_matches_the_table(self):
        text = (REPO / "frontend" / "src" / "relayModels.ts").read_text(encoding="utf-8")
        listed = re.findall(r"^\s+'([^']+)',$", text, re.M)
        self.assertEqual(listed, list(relay.MODELS))


class RelayCheckTests(unittest.TestCase):
    def test_relay_models_are_never_sent_to_openrouter(self):
        from core.runtime.openrouter_check import check_connection

        def http_get(url, **kwargs):
            self.assertNotIn("relayai", repr(kwargs))
            raise OSError("offline")
        models = {owner: "relayai/gpt-6-luna" for owner in AGENT_IDS}
        models["witness"] = None
        result = check_connection(None, models, http_get=http_get, http_post=http_get)
        self.assertEqual({row["kind"] for row in result["models"]}, {"relay"})
        self.assertEqual(result["status"], "ok")  # No OpenRouter key is needed when no one uses OpenRouter.

    def test_an_unknown_relay_model_fails_the_check(self):
        from core.runtime.openrouter_check import check_connection
        models = {"tempest": "relayai/not-a-model"}
        result = check_connection(None, models, http_get=lambda *a, **k: None, http_post=lambda *a, **k: None)
        self.assertEqual(result["models"][0]["status"], "fail")

    def test_a_relay_model_with_no_relay_key_fails_the_check(self):
        from core.runtime.openrouter_check import check_connection
        models = {owner: "relayai/gpt-6-luna" for owner in AGENT_IDS}
        result = check_connection(None, models, http_get=lambda *a, **k: None,
                                  http_post=lambda *a, **k: None, relay_key_set=False)
        self.assertEqual((result["status"], result["models"][0]["status"]), ("fail", "fail"))
        self.assertIn("No RelayAI key", result["models"][0]["message"])


class RelayKeyRouteTests(unittest.TestCase):
    def test_each_route_in_use_needs_its_own_key(self):
        mixed = ["relayai/gpt-6-luna", "example/model"]
        self.assertTrue(relay.keys_ready(mixed, KEY_OR, KEY_RELAY))
        self.assertFalse(relay.keys_ready(mixed, None, KEY_RELAY))
        self.assertFalse(relay.keys_ready(mixed, KEY_OR, None))
        self.assertTrue(relay.keys_ready(["relayai/gpt-6-luna"], None, KEY_RELAY))
        self.assertFalse(relay.keys_ready(["example/model"], None, KEY_RELAY))
        self.assertTrue(relay.keys_ready([None], None, KEY_RELAY))  # Nothing chosen yet: either key.
        self.assertFalse(relay.keys_ready([], None, None))

    def heartbeat_cli(self, folder, models, secrets):
        import importlib.util
        import json
        from core.runtime.owner_settings import OwnerSettings
        settings = OwnerSettings(Path(folder) / "settings")
        settings.update({"models": models, **({"secrets": secrets} if secrets else {})})
        config = Path(folder) / "heartbeat.json"
        config.write_text(json.dumps({"timezone": "UTC", "active_window": ["09:00", "10:00"],
                                      "active_interval_minutes": 14, "grace_minutes": 10,
                                      "daily_budget_usd": "5.00", "mode": "real", "dispatch": "live",
                                      "settings_dir": str(Path(folder) / "settings")}))
        spec = importlib.util.spec_from_file_location("heartbeat_cli_relay", REPO / "scripts" / "heartbeat.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        return cli.build(str(Path(folder) / "sessions"), str(config))

    def test_the_relay_key_alone_does_not_wake_openrouter_agents(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"REHEARSAL_OPENROUTER_API_KEY": ""}):
            beat = self.heartbeat_cli(folder, {owner: "example/model" for owner in AGENT_IDS}, {"relayai": KEY_RELAY})
            self.assertFalse(beat.key_present())

    def test_the_relay_key_alone_wakes_relay_agents(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"REHEARSAL_OPENROUTER_API_KEY": ""}):
            beat = self.heartbeat_cli(folder, {owner: "relayai/gpt-6-luna" for owner in AGENT_IDS},
                                      {"relayai": KEY_RELAY})
            self.assertTrue(beat.key_present())

    def test_rehearsal_start_hands_the_relay_key_to_the_transport(self):
        if str(REPO / "scripts") not in sys.path:
            sys.path.insert(0, str(REPO / "scripts"))
        import rehearsal as cli
        manifest = {"mode": "real", "agent_models": {owner: "relayai/gpt-6-luna" for owner in AGENT_IDS}}
        made = []

        class Store:
            def __init__(self, root): pass
            def get_manifest(self, run_id): return manifest

        class Controller:
            def __init__(self, store, run_id, transport, repo_root): made.append(transport)
            def run(self, resume): return {"ok": True}

        env = {"REHEARSAL_OPENROUTER_API_KEY": "", "REHEARSAL_RELAYAI_API_KEY": KEY_RELAY}
        with patch.dict("os.environ", env), patch("core.runtime.rehearsal.store.RehearsalStore", Store), \
                patch("core.runtime.rehearsal.controller.RehearsalController", Controller), \
                patch("builtins.print"):
            cli.main(["--root", tempfile.gettempdir(), "start", "run-1", "--allow-real-models"])
        self.assertEqual(made[0]._relay_key, KEY_RELAY)
        self.assertIsNone(made[0]._api_key)
        with patch.dict("os.environ", {"REHEARSAL_OPENROUTER_API_KEY": KEY_OR, "REHEARSAL_RELAYAI_API_KEY": ""}), \
                patch("core.runtime.rehearsal.store.RehearsalStore", Store), \
                patch("core.runtime.rehearsal.controller.RehearsalController", Controller):
            with self.assertRaises(ValueError) as caught:
                cli.main(["--root", tempfile.gettempdir(), "start", "run-1", "--allow-real-models"])
        self.assertEqual(str(caught.exception), "dedicated_rehearsal_key_missing")


class RelaySettingsTests(unittest.TestCase):
    def test_the_relay_key_is_write_only(self):
        from core.runtime.owner_settings import OwnerSettings
        with tempfile.TemporaryDirectory() as folder:
            settings = OwnerSettings(folder)
            settings.update({"secrets": {"relayai": KEY_RELAY}})
            self.assertEqual(settings.secret("relayai"), KEY_RELAY)
            shown = settings.read()
            self.assertTrue(shown["secrets"]["relayai"]["set"])
            self.assertNotIn(KEY_RELAY, repr(shown))


if __name__ == "__main__":
    unittest.main()
