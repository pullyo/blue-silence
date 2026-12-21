import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from test_cli import ROOT


class IntermediateCheckpointTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"

    def cli(self, *args, code=0):
        result = subprocess.run([str(ROOT / "blusil"), "--state", str(self.state),
                                 *map(str, args)], cwd=ROOT, capture_output=True,
                                text=True, timeout=25)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def prepare(self):
        partial = self.cli("start", ROOT / "examples/settings-demo.json", "--one-batch")
        self.assertEqual(partial["attempts"], 2)
        self.assertEqual(partial["status"], "RUNNING")
        self.assertIsNone(partial["verification"])
        return self.cli("checkpoint", "settings")

    def db_change(self, sql):
        db = sqlite3.connect(self.state / "chef.sqlite3")
        try:
            with db:
                db.execute(sql)
        finally:
            db.close()

    def test_separate_process_proves_two_cards_and_writes_nothing(self):
        published = self.prepare()
        db = self.state / "chef.sqlite3"
        before = db.read_bytes()
        observed = self.cli("checkpoint-inspect", "settings")
        self.assertEqual(observed, published)
        self.assertEqual(observed["verified_cards"], ["screen", "storage"])
        self.assertEqual(observed["remaining_cards"], ["summary"])
        self.assertFalse(observed["execution_authority"])
        self.assertFalse(observed["os_sandbox_verified"])
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(self.cli("status", "settings")["attempts"], 2)
        self.assertNotIn(str(self.state), json.dumps(observed))

    def test_artifact_change_is_rejected(self):
        report = self.prepare()
        path = self.state / ("checkpoint-settings-" + report["snapshot_sha256"])
        (path / "storage.txt").write_text("tampered\n")
        self.assertIn("snapshot", self.cli("checkpoint-inspect", "settings", code=2)["error"])

    def test_missing_evidence_is_rejected(self):
        self.prepare()
        self.db_change("DELETE FROM intermediate_checkpoints")
        self.assertIn("checkpoint", self.cli("checkpoint-inspect", "settings", code=2)["error"])

    def test_changed_receipt_is_rejected(self):
        self.prepare()
        self.db_change("UPDATE intermediate_checkpoints SET receipts='[]'")
        self.assertIn("evidence", self.cli("checkpoint-inspect", "settings", code=2)["error"])

    def test_unresolved_attempt_prevents_publication(self):
        self.prepare()
        self.db_change("UPDATE attempts SET receipt=NULL WHERE card='storage'")
        self.assertIn("unfinished", self.cli("checkpoint", "settings", code=2)["error"])

    def test_advanced_job_rejects_old_checkpoint_and_verifies_normally(self):
        self.prepare()
        self.assertEqual(self.cli("resume", "settings")["status"], "READY_TO_VERIFY")
        self.assertEqual(self.cli("verify", "settings")["status"], "VERIFIED")
        self.assertIn("partial", self.cli("checkpoint-inspect", "settings", code=2)["error"])
