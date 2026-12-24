import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RebrandTests(unittest.TestCase):
    def invoke(self, launcher, state, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / launcher), "--state", str(state), *args],
            cwd=ROOT, text=True, capture_output=True, timeout=25, check=True,
        ).stdout

    def test_new_and_legacy_cli_share_brand_and_help(self):
        with tempfile.TemporaryDirectory() as d:
            for launcher in ("kimjang", "blusil"):
                with self.subTest(launcher=launcher):
                    output = self.invoke(launcher, Path(d) / "state", "--help")
                    self.assertIn("usage: kimjang", output)
                    self.assertIn("KIMJANG", output)

    def test_legacy_state_is_read_and_verified_by_new_cli(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state"
            self.invoke("blusil", state, "start", "examples/settings-demo.json")
            status = json.loads(self.invoke("kimjang", state, "status", "settings"))
            self.assertEqual(status["status"], "READY_TO_VERIFY")
            verified = json.loads(self.invoke("kimjang", state, "verify", "settings"))
            self.assertEqual(verified["status"], "VERIFIED")
            legacy = json.loads(self.invoke("blusil", state, "status", "settings"))
            self.assertEqual(legacy["status"], "VERIFIED")
