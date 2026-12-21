"""A receiving process compares an untrusted report to local evidence."""
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from test_cli import ROOT


class HandoffReceiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.state = self.base / "state"
        self.report_file = self.base / "handoff.json"
        self.cli("start", ROOT / "examples/settings-demo.json", "--one-batch")
        self.report = self.cli("checkpoint", "settings")
        self.save(self.report)

    def cli(self, *args, code=0):
        result = subprocess.run(
            [str(ROOT / "blusil"), "--state", str(self.state), *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def save(self, report):
        self.report_file.write_text(json.dumps(report), encoding="utf-8")

    def receive(self, code=0):
        return self.cli("handoff-check", "settings", self.report_file, code=code)

    def test_receiver_classifies_without_changing_state(self):
        def contents():
            return {str(p.relative_to(self.state)): p.read_bytes()
                    for p in self.state.rglob("*") if p.is_file()}
        before = contents()
        result = self.receive()
        self.assertEqual(result["status"], "MATCHED_LOCAL_CHECKPOINT")
        self.assertEqual(result["reusable_cards"], ["screen", "storage"])
        self.assertEqual(result["pending_cards"], ["summary"])
        self.assertEqual(result["worker_runs"], 0)
        self.assertFalse(result["execution_authority"])
        self.assertEqual(contents(), before)

    def test_claimed_completion_is_rejected(self):
        self.save(self.report | {"verified_cards": ["screen", "storage", "summary"]})
        self.assertIn("mismatch", self.receive(code=2)["error"])

    def test_authority_escalation_is_rejected(self):
        self.save(self.report | {"execution_authority": True})
        self.assertIn("mismatch", self.receive(code=2)["error"])

    def test_missing_independent_evidence_is_rejected(self):
        with sqlite3.connect(self.state / "chef.sqlite3") as db:
            db.execute("DELETE FROM intermediate_checkpoints")
        db.close()
        self.assertIn("checkpoint", self.receive(code=2)["error"])

    def test_stale_report_is_rejected(self):
        self.cli("resume", "settings")
        self.assertIn("checkpoint", self.receive(code=2)["error"])

    def test_ambiguous_json_is_rejected(self):
        self.report_file.write_text('{"job_id":"settings","job_id":"other"}')
        self.assertIn("duplicate", self.receive(code=2)["error"])

    def test_oversized_report_is_rejected(self):
        self.report_file.write_bytes(b" " * 16385)
        self.assertIn("size", self.receive(code=2)["error"])


if __name__ == "__main__":
    unittest.main()
