"""Shared offline guards: a temporary data directory, no tracing and no network."""
import contextlib
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ("tempest", "siren", "alchemist", "weaver", "oracle", "shadow", "paradox_hunter")
TRACING_ENV = (
    "LANGCHAIN_API_KEY", "LANGSMITH_API_KEY", "LANGCHAIN_TRACING",
    "LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING_V2",
)


def isolated_environment(stack, data_dir):
    stack.enter_context(mock.patch.dict(os.environ, {"DATA_DIR": data_dir}))
    for key in TRACING_ENV:
        os.environ.pop(key, None)
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"


def block_network(stack):
    """Block both direct sockets and requests, including during project import."""
    guards = [stack.enter_context(mock.patch.object(
        target, name, side_effect=AssertionError("Network forbidden in offline tests")
    )) for target, name in (
        (socket.socket, "connect"), (socket.socket, "connect_ex"),
        (socket, "create_connection"),
    )]
    try:
        import requests
    except ImportError:
        pass
    else:
        guards.append(stack.enter_context(mock.patch.object(
            requests.sessions.Session, "request",
            side_effect=AssertionError("HTTP forbidden in offline tests"),
        )))
    return guards


def persona(agent_id, name):
    return json.loads((ROOT / "agents" / agent_id / f"{name}.json").read_text(encoding="utf-8"))


# DATA_DIR is resolved at module import by several stores. Never import the
# project before installing a temporary directory and disabling tracing.
_IMPORT_DATA = TemporaryDirectory(prefix="paradox-import-")
with contextlib.ExitStack() as _imports:
    isolated_environment(_imports, _IMPORT_DATA.name)
    _import_guards = block_network(_imports)
    from core import data_dir
    from core.memory.engine import ThresholdMemory
    for _guard in _import_guards:
        _guard.assert_not_called()


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = self.stack.enter_context(TemporaryDirectory(prefix="paradox-test-"))
        isolated_environment(self.stack, self.tmp)
        for guard in block_network(self.stack):
            self.addCleanup(guard.assert_not_called)
        self.patch(data_dir, "DATA_DIR", Path(self.tmp))
        self.identities = {p: p.read_bytes() for p in (ROOT / "agents").glob("*/*.json")}
        self.addCleanup(self.assert_identities_unchanged)
        self.memories = {}

    def patch(self, target, name, *args, **kwargs):
        return self.stack.enter_context(mock.patch.object(target, name, *args, **kwargs))

    def assert_identities_unchanged(self):
        for path, original in self.identities.items():
            self.assertEqual(path.read_bytes(), original, str(path))

    def memory(self, agent_id="tempest"):
        if agent_id not in self.memories:
            self.memories[agent_id] = ThresholdMemory(str(Path(self.tmp) / agent_id / "memory.sqlite3"))
        return self.memories[agent_id]
