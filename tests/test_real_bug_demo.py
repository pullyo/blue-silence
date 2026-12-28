"""Replay an actual historical router regression using the real project workflow."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class RealBugDemoTests(unittest.TestCase):
    def test_real_bug_demo_rejects_partial_patch_and_verifies_historical_fix(self):
        for commit in ("0f5e6c5eec8a4a918df582e2e9e472046c2d9493", "64c89697b25ed24090d31604f0a09395cca31402"):
            available = subprocess.run(
                ["git", "cat-file", "-e", commit + "^{commit}"], cwd=ROOT,
                capture_output=True, timeout=10,
            )
            if available.returncode:
                self.skipTest("historical replay commits are absent from this checkout")
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "examples/demo_real_bug.py"), "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=40,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["baseline"]["returncode"], 1)
        self.assertEqual(evidence["baseline"]["reported_tests"], 9)
        self.assertIn("ValueError", evidence["baseline"]["output_tail"])
        self.assertEqual(evidence["failed"]["status"], "TESTS_FAILED")
        self.assertEqual(evidence["failed"]["receipt"]["returncode"], 1)
        self.assertEqual(evidence["failed"]["cli_exit"], 2)
        self.assertEqual(evidence["failed"]["receipt"]["reported_tests"], 9)
        self.assertEqual(evidence["fixed"]["status"], "TESTS_PASSED")
        self.assertEqual(evidence["fixed"]["receipt"]["returncode"], 0)
        self.assertEqual(evidence["fixed"]["receipt"]["reported_tests"], 9)
        self.assertTrue(evidence["original_preserved"])
        self.assertTrue(evidence["final_matches_commit"])
        self.assertTrue(evidence["fresh_approvals"])
        self.assertFalse(evidence["os_sandbox_verified"])
        self.assertGreater(evidence["elapsed_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
