"""Exercise selective repair through the public command line."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_cli import ROOT, card


class SelectiveRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args, expected=0):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "ownerchef", "--state", str(self.root / "state"), *args],
            cwd=ROOT, capture_output=True, text=True, timeout=25,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def start(self, *cards):
        spec = self.root / "spec.json"
        spec.write_text(json.dumps({"id": "job", "cards": cards}), encoding="utf-8")
        return self.cli("start", str(spec))

    def test_repair_replays_failed_card_and_dependent_only(self):
        first = self.start(
            card("storage", fixture="repair"),
            card("screen", allow_files=["screen.txt"]),
            card("summary", requires=["storage"], allow_files=["summary.txt"]),
        )
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual([x["card"] for x in result["attempt_log"]],
                         ["storage", "screen", "summary", "storage", "summary"])
        self.assertEqual(result["attempt_log"][1], first["attempt_log"][1])
        self.assertNotEqual(result["snapshot_hash"], first["snapshot_hash"])
        self.assertEqual(result["verification"]["snapshot_hash"], result["snapshot_hash"])
        self.assertEqual(self.cli("verify", "job", "--repair-loop")["attempts"], 5)

    def test_overlapping_ownership_stops_without_retry(self):
        self.start(card("first"), card("second", requires=["first"], fixture="repair"))
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "AMBIGUOUS_REPAIR_SCOPE")
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(result["verification"])

    def test_consumed_exact_approval_does_not_authorize_retry(self):
        self.start(card("storage", fixture="repair", requires_approval=True))
        request = self.cli("approval-request", "job", "storage")
        token = request["approval_id"]
        self.cli("approve", "job", token)
        self.assertEqual(self.cli("resume", "job", "--approval", token)["status"], "READY_TO_VERIFY")
        waiting = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(waiting["status"], "WAITING_APPROVAL")
        self.assertEqual(waiting["attempts"], 1)
        self.cli("resume", "job", "--approval", token, expected=2)
        new = self.cli("approval-request", "job", "storage")["approval_id"]
        self.cli("approve", "job", new)
        self.assertEqual(self.cli("resume", "job", "--approval", new)["status"], "READY_TO_VERIFY")
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["attempts"], 2)

    def test_second_verification_failure_stops(self):
        self.start(card("storage", fixture="claim-only"))
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(result["verification"])
