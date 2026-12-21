import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from ownerchef import worker, workspace
from ownerchef.contracts import BASE
from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root
from test_cli import ROOT, card


class ActionControlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / "state"
        self.spec = self.base / "task.json"

    def cli(self, *args, code=0):
        p = subprocess.run([str(ROOT / "blusil"), "--state", str(self.state), *map(str, args)],
                           cwd=ROOT, capture_output=True, text=True, timeout=25)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def start(self, gated=True, **kwargs):
        data = card(**kwargs)
        if gated:
            data["requires_approval"] = True
        self.spec.write_text(json.dumps(data))
        return self.cli("start", self.spec)

    def approve(self):
        proposed = self.cli("approval-request", "a", "a")
        self.assertFalse(proposed["consumed"])
        return self.cli("approve", "a", proposed["approval_id"])

    def test_unapproved_action_does_not_create_an_attempt(self):
        pending = self.start()
        self.assertEqual(pending["status"], "WAITING_APPROVAL")
        self.assertEqual(pending["attempts"], 0)
        grant = self.cli("approval-request", "a", "a")
        result = self.cli("resume", "a", "--approval", grant["approval_id"], code=2)
        self.assertIn("not approved", result["error"])
        self.assertEqual(self.cli("status", "a")["attempts"], 0)

    def test_changed_exact_args_fail_before_execution(self):
        self.start(provider_chain=["mock", "fallback"])
        grant = self.approve()
        with sqlite3.connect(self.state / "chef.sqlite3") as db:
            db.execute("INSERT INTO provider_exclusions VALUES('a','mock',strftime('%s','now')+600)")
        db.close()
        result = self.cli("resume", "a", "--approval", grant["approval_id"], code=2)
        self.assertIn("arguments", result["error"])
        self.assertEqual(self.cli("status", "a")["attempts"], 0)

    def test_exact_approval_is_visible_consumed_only_once_and_verifies(self):
        self.start()
        grant = self.approve()
        result = self.cli("resume", "a", "--approval", grant["approval_id"])
        self.assertEqual(result["status"], "READY_TO_VERIFY")
        attempt = result["attempt_log"][0]
        for key in ("approval_id", "observation_id", "base_state_hash"):
            self.assertEqual(attempt[key], grant[key])
        self.assertTrue(attempt["consumed"])
        self.assertIn("consumed", self.cli("resume", "a", "--approval",
                                         grant["approval_id"], code=2)["error"])
        self.assertEqual(self.cli("verify", "a")["status"], "VERIFIED")

    def test_base_change_after_dispatch_refuses_integration(self):
        self.spec.write_text(json.dumps(card()))
        root = state_root(self.state)
        with locked(root), connect(root) as db:
            def mutate(*args, **kwargs):
                proposal = worker.run(*args, **kwargs)
                path = workspace.observation_path(root, "a", args[1]) / "storage.txt"
                path.write_text("changed during the worker run\n")
                return proposal
            result = Controller(db, root, run_worker=mutate).start(self.spec)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["reason"], "STALE_OBSERVATION")
            self.assertEqual(json.loads(Controller(db, root).job("a")["done"]), [])
            self.assertEqual((workspace.observation_path(root, "a", BASE) /
                              "storage.txt").read_text(), "changed during the worker run\n")

    def test_changed_metadata_rejects_approved_action_without_consuming(self):
        self.start()
        grant = self.approve()
        path = workspace.observation_path(self.state, "a", BASE) / "storage.txt"
        before = path.read_bytes()
        path.chmod(0o600 if path.stat().st_mode & 0o777 != 0o600 else 0o640)
        result = self.cli("resume", "a", "--approval", grant["approval_id"])
        self.assertEqual(result["reason"], "STALE_OBSERVATION")
        self.assertEqual(result["attempts"], 0)
        self.assertFalse(result["approvals"][0]["consumed"])
        self.assertEqual(path.read_bytes(), before)

    def test_consumption_rolls_back_if_attempt_record_transaction_fails(self):
        self.start()
        grant = self.approve()
        with sqlite3.connect(self.state / "chef.sqlite3") as db:
            db.execute("CREATE TRIGGER deny_trace BEFORE INSERT ON progress_graph "
                       "BEGIN SELECT RAISE(ABORT, 'deliberate failure'); END")
        db.close()
        self.cli("resume", "a", "--approval", grant["approval_id"], code=2)
        result = self.cli("status", "a")
        self.assertEqual(result["attempts"], 0)
        self.assertFalse(result["approvals"][0]["consumed"])

    def test_verifier_rejects_gated_attempt_with_missing_approval(self):
        self.start()
        grant = self.approve()
        self.cli("resume", "a", "--approval", grant["approval_id"])
        with sqlite3.connect(self.state / "chef.sqlite3") as db:
            db.execute("DELETE FROM exact_approvals")
        db.close()
        self.assertEqual(self.cli("verify", "a")["status"], "BLOCKED")
