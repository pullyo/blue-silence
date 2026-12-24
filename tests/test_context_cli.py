"""End-to-end CLI and console context archive boundaries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ContextCLI(unittest.TestCase):
    def invoke(self, state, *args, input=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", "ownerchef", "--state", str(state), *args],
            cwd=ROOT, input=input, text=True, capture_output=True, timeout=30,
        )

    def test_context_search_missing_state_does_not_create_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "missing"
            out = self.invoke(state, "context-search", "settings", "fixture_demo_marker")
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertFalse(state.exists())

    def test_context_demo_search_bookmark_and_legacy_console(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            start = self.invoke(state, "start", "examples/settings-demo.json", "--context-demo")
            self.assertEqual(start.returncode, 0, start.stdout + start.stderr)
            result = json.loads(start.stdout)
            self.assertEqual(result["status"], "READY_TO_VERIFY")
            self.assertLessEqual(result["resume_block_bytes"], 2048)
            verify = self.invoke(state, "verify", "settings")
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
            self.assertEqual(json.loads(verify.stdout)["status"], "VERIFIED")
            db = state / "chef.sqlite3"
            before = db.read_bytes()
            search = self.invoke(state, "context-search", "settings", "fixture_demo_marker")
            self.assertEqual(search.returncode, 0, search.stdout + search.stderr)
            self.assertTrue(json.loads(search.stdout))
            self.assertIn("fixture_demo_marker", search.stdout)
            self.assertLess(len(search.stdout.encode()), 8192)
            self.assertEqual(before, db.read_bytes())
            shell = self.invoke(state, "shell", input="/context fixture_demo_marker\n/status settings\n/exit\n")
            self.assertEqual(shell.returncode, 0, shell.stderr)
            self.assertIn("fixture_demo_marker", shell.stdout)
            self.assertNotIn('"job_id":', shell.stdout)
            detail = self.invoke(state,"shell",input="/inspect settings\n/exit\n")
            self.assertEqual(detail.returncode,0,detail.stderr)
            self.assertIn("책갈피",detail.stdout)
            self.assertIn('"job_id":"settings"',detail.stdout)
            self.assertIn("VERIFIED", shell.stdout)
