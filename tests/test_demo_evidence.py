"""Run the actual synthetic repair demonstration through its public entry point."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "demo_evidence.py"


class DemoEvidenceTests(unittest.TestCase):
    def test_demo_entry_point_exposes_real_verifier_and_replay_evidence(self):
        result = subprocess.run(
            [sys.executable, "-B", str(DEMO), "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["before"]["storage"], "wrong")
        self.assertIsNone(evidence["before"]["verification"])
        self.assertEqual(evidence["failed_check"]["failed_paths"], ["storage.txt"])
        self.assertEqual(evidence["failed_check"]["exit_code"], 1)
        self.assertEqual(evidence["failed_check"]["snapshot_hash"], evidence["before"]["snapshot_hash"])
        self.assertEqual(evidence["replay_cards"], ["storage", "summary"])
        self.assertTrue(evidence["screen_receipt_preserved"])
        self.assertEqual(evidence["verified_check"]["exit_code"], 0)
        self.assertEqual(evidence["verified_check"]["failed_paths"], [])
        self.assertEqual(evidence["after"]["storage"], "ready")
        self.assertEqual(evidence["after"]["status"], "VERIFIED")
        self.assertEqual(evidence["after"]["snapshot_hash"], evidence["verified_check"]["snapshot_hash"])
        self.assertNotEqual(evidence["before"]["snapshot_hash"], evidence["after"]["snapshot_hash"])
        self.assertEqual(evidence["attempts_before"], 3)
        self.assertEqual(evidence["attempts_after"], 5)
        self.assertEqual(evidence["attempts_after_reverify"], 5)
        self.assertGreater(evidence["elapsed_seconds"], 0)
        self.assertFalse(evidence["os_sandbox_verified"])


if __name__ == "__main__":
    unittest.main()
