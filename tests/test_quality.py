import json
from pathlib import Path
import tempfile
import unittest

from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root
from test_cli import card


class QualityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = state_root(self.base / "state")

    def start(self, ctl, fixture="normal", **kwargs):
        spec = self.base / "spec.json"
        spec.write_text(json.dumps(card(fixture=fixture, **kwargs)))
        return ctl.start(spec)

    def test_normal_run_has_no_penalties(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            self.start(ctl)
            self.assertEqual(ctl.verify("a")["quality"]["penalty_points"], 0)

    def test_repeated_failed_checks_are_distinct_and_not_recounted(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            self.start(ctl, fixture="claim-only")
            ctl.verify("a")
            failed = ctl.verify("a")
            self.assertEqual(failed["status"], "FAILED")
            self.assertEqual(failed["quality"]["penalty_points"], 6)
            self.assertEqual([e["reason"] for e in failed["quality"]["events"]],
                             ["VERIFICATION_FAILED", "REPEATED_VERIFICATION_FAILURE"])
            self.assertEqual(ctl.status("a")["quality"], failed["quality"])

    def test_rejected_edit_scores_but_unapproved_action_does_not(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            rejected = self.start(ctl, fixture="bad-edit")
            self.assertEqual(rejected["status"], "REJECTED")
            self.assertEqual(rejected["quality"]["penalty_points"], 3)

    def test_approval_wait_has_no_penalty(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            waiting = self.start(ctl, requires_approval=True)
            self.assertEqual(waiting["status"], "WAITING_APPROVAL")
            self.assertEqual(waiting["quality"]["penalty_points"], 0)

    def test_repair_pass_does_not_erase_historical_penalty(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            self.start(ctl, fixture="repair")
            ctl.verify("a")
            verified = ctl.verify("a")
            self.assertEqual(verified["status"], "VERIFIED")
            self.assertEqual(verified["quality"]["penalty_points"], 2)
