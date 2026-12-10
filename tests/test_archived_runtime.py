"""The older runtime stays archived: not in the main tree, not imported, not shipped."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
ARCHIVED = ("main.py", "start.sh", "api/app.py", "core/runtime/agent_loop.py", "core/runtime/scheduler.py",
            "core/trading/alpaca.py", "core/trading/council.py")
MODULES = tuple(path[:-3].replace("/", ".") for path in ARCHIVED if path.endswith(".py"))


class ArchivedRuntimeTests(unittest.TestCase):
    def test_the_old_files_are_only_in_the_archive(self):
        for path in ARCHIVED:
            self.assertFalse((ROOT / path).exists(), path)

    def test_nothing_imports_them(self):
        for folder in ("api", "core", "data", "deploy", "scripts", "tests"):
            for path in (ROOT / folder).rglob("*.py"):
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
                        [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
                        if isinstance(node, ast.ImportFrom) and node.module else [])
                    self.assertFalse(set(names) & set(MODULES), f"{path.relative_to(ROOT)}: {names}")

    def test_the_server_build_leaves_the_archive_out(self):
        script = (ROOT / "deploy/build_release.sh").read_text(encoding="utf-8")
        self.assertIn('rm -rf "$WORK/paradoxtrader-$SHA/archive"', script)
