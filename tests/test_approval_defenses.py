from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from ownerchef.approval_gate import action_binding, authorize_action, notify_lease
from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root

ROOT = Path(__file__).resolve().parents[1]
ACTION = "synthetic-worker/v1"


class ApprovalDefenses(unittest.TestCase):
    def test_even_valid_grant_cannot_authorize_protected_target(self):
        target = "tests/contract.txt"
        policy = dict(allow_files=[target], forbid_files=[], requires_approval=True)
        grant = dict(binding=action_binding(ACTION, target, "settings"), approved=True,
                     consumed=False, expires_at=time.time() + 60)
        self.assertEqual(authorize_action(ACTION, target, "settings", grant, policy)["reason"],
                         "PROTECTED_TARGET")
        self.assertEqual(authorize_action("delete", "storage.txt", "settings", grant, policy)["decision"], "DENY")

    def test_policy_exception_blocks_before_worker(self):
        def fail(*args):
            raise RuntimeError("injected policy failure")
        worker = Mock(side_effect=AssertionError("worker must not run"))
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp) / "state")
            with locked(root), connect(root) as db:
                result = Controller(db, root, run_worker=worker, action_policy=fail).start(
                    ROOT / "examples/settings-demo.json")
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["reason"], "POLICY_UNAVAILABLE")
        worker.assert_not_called()

    def test_channel_unavailable_denies_and_does_not_queue(self):
        self.assertEqual(notify_lease("approval-demo", False, "WAITING_APPROVAL")["reason"], "NO_CHANNEL")
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp) / "state")
            with locked(root), connect(root) as db:
                ctl = Controller(db, root, channel_available=False)
                r = ctl.start(ROOT / "examples/approval-demo.json")
                self.assertEqual((r["status"], r["reason"]), ("BLOCKED", "NO_CHANNEL"))
                self.assertEqual(ctl.approval_request("approval-demo", "approval-demo")["reason"], "NO_CHANNEL")
                self.assertEqual(db.execute("SELECT count(*) FROM notification_leases").fetchone()[0], 0)

    def test_ending_run_revokes_every_pending_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = state_root(Path(tmp) / "state")
            with locked(root), connect(root) as db:
                ctl = Controller(db, root)
                ctl.start(ROOT / "examples/approval-demo.json")
                first = ctl.approval_request("approval-demo", "approval-demo")
                second = ctl.approval_request("approval-demo", "approval-demo")
                self.assertEqual(first["notification_lease"]["state"], "PENDING")
                ctl.approve("approval-demo", first["approval_id"])
                result = ctl.resume("approval-demo", approval_id=first["approval_id"])
                self.assertEqual(result["status"], "READY_TO_VERIFY")
                self.assertEqual(ctl.verify("approval-demo")["status"], "VERIFIED")
                statuses = dict(db.execute("SELECT id,status FROM notification_leases").fetchall())
                self.assertEqual(statuses, {first["approval_id"]: "DELIVERED", second["approval_id"]: "CANCELLED"})
