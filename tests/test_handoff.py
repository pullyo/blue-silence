import fcntl
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from test_cli import ROOT, card


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.state = self.base / "state"

    def cli(self, *args, code=0):
        run = subprocess.run([str(ROOT / "blusil"), "--state", str(self.state), *map(str, args)],
                             cwd=ROOT, capture_output=True, text=True, timeout=25)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def start(self):
        spec = self.base / "task.json"
        spec.write_text(json.dumps(card(goal="한글 작업 목표")))
        return self.cli("start", spec)

    def contents(self):
        return {p.name: p.read_bytes() for p in self.state.iterdir() if p.is_file()}

    def test_gate_status_and_handoff_reject_missing_verification(self):
        self.start()
        self.cli("verify", "a")
        with sqlite3.connect(self.state / "chef.sqlite3") as db:
            db.execute("UPDATE jobs SET verification=NULL WHERE id='a'")
        db.close()
        self.assertEqual(self.cli("handoff","a")["status"],"BLOCKED")
        self.assertEqual(self.cli("status","a")["status"],"BLOCKED")

    def test_verified_handoff_contains_only_portable_data(self):
        self.start()
        verified = self.cli("verify", "a")
        before = self.contents()
        report = self.cli("handoff", "a")
        self.assertEqual(self.contents(), before)
        self.assertEqual(report["format"], "blusil-handoff/v1")
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["snapshot"]["sha256"], verified["snapshot_hash"])
        self.assertEqual(report["snapshot"]["changed_files"], ["storage.txt"])
        self.assertEqual(report["verification"]["exit_code"], 0)
        self.assertEqual(report["verification"]["snapshot_hash"], verified["snapshot_hash"])
        self.assertEqual(report["cards"][0]["goal"], "한글 작업 목표")
        self.assertEqual(report["cards"][0]["allow_files"], ["storage.txt"])
        self.assertEqual(report["cards"][0]["forbid_files"], ["tests/contract.txt"])
        self.assertEqual(report["next_step"], "compare_snapshot_before_reusing_evidence")
        self.assertNotIn(str(self.base), json.dumps(report))
        for field in ("log", "attempt_log", "result", "patch", "verify_cmd"):
            self.assertNotIn(field, json.dumps(report))

    def test_handoff_before_verification_does_not_run_checks(self):
        self.start()
        before = self.contents()
        report = self.cli("handoff", "a")
        self.assertEqual(self.contents(), before)
        self.assertEqual(report["status"], "READY_TO_VERIFY")
        self.assertIsNone(report["verification"])
        self.assertEqual(report["next_step"], "verify_snapshot")

    def test_changed_artifact_withholds_receipt_without_changing_database(self):
        self.start()
        verified = self.cli("verify", "a")
        (Path(verified["result"]) / "storage.txt").write_text("changed")
        before = self.contents()
        report = self.cli("handoff", "a")
        self.assertEqual(self.contents(), before)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIsNone(report["snapshot"])
        self.assertIsNone(report["verification"])
        self.assertEqual(report["next_step"], "review_snapshot_mismatch")

    def test_job_record_without_matching_runner_receipt_is_not_verified(self):
        self.start()
        self.cli("verify", "a")
        with sqlite3.connect(self.state / "chef.sqlite3") as db:
            db.execute("DELETE FROM checks")
        db.close()
        report = self.cli("handoff", "a")
        self.assertIsNone(report["verification"])
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["next_step"], "review_missing_verification")

    def test_active_writer_prevents_export(self):
        self.start()
        with (self.state / ".controller.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            error = self.cli("handoff", "a", code=2)
        self.assertIn("active controller", error["error"])

    def test_uncheckpointed_wal_is_not_silently_ignored(self):
        self.start()
        db = sqlite3.connect(self.state / "chef.sqlite3")
        try:
            db.execute("UPDATE jobs SET reason='new state'")
            db.commit()
            error = self.cli("handoff", "a", code=2)
            self.assertIn("checkpointed state", error["error"])
        finally:
            db.close()

    def test_missing_state_is_not_created(self):
        self.cli("handoff", "a", code=2)
        self.assertFalse(self.state.exists())
