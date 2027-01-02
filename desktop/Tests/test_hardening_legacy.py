"""Offline regression tests for legacy dispatch accounting and resumption."""
import unittest
from ownerchef import flow
import test_flow
import test_studio3


class HardeningLegacy(unittest.TestCase):
    def fixture(self, cls):
        f = cls()
        f.setUp()
        self.addCleanup(f.doCleanups)
        return f

    def test_failed_worker_does_not_discard_completed_siblings_or_replay(self):
        f = self.fixture(test_flow.Flow)
        original = f.model
        def model(role, body):
            if body.get("path") == "m0.py":
                f.calls.append("m0.py")
                raise ValueError("uncertain dispatch")
            return original(role, body)
        f.model = model
        with self.assertRaisesRegex(ValueError, "uncertain dispatch"):
            f.go()
        row = flow.read_state(f.out)
        self.assertEqual(set(row["pending"]), {"m0.py"})
        self.assertEqual({step["edit"]["path"] for step in row["edits"]},
                         {"m1.py", "m2.py"})
        self.assertEqual(row["calls"], 3)
        before = list(f.calls)
        self.assertEqual(f.go(resume=True)["reason"], "LEGACY_UNCERTAIN_RESERVATION")
        self.assertEqual(before, f.calls)

    def test_completed_reviews_are_not_replayed_after_accept_pause(self):
        f = self.fixture(test_flow.Flow)
        f.approve = lambda stage, info: stage != "accept"
        self.assertEqual(f.go()["status"], "PAUSED")
        before = list(f.calls)
        f.approve = lambda *args: True
        row = f.go(resume=True)
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "LEGACY_REVIEW_RESUME_REQUIRES_RECONCILIATION")
        self.assertEqual(before, f.calls)

    def test_uncertain_planner_no_second_dispatch(self):
        f = self.fixture(test_studio3.Studio3)
        f.py()
        f.cfg.update(planner="local", files=[])
        def model(role, body):
            self.assertEqual(role, "planner")
            f.calls.append(role)
            raise ValueError("lost planner output")
        f.model = model
        with self.assertRaisesRegex(ValueError, "lost planner output"):
            f.execute()
        self.assertEqual(f.calls, ["planner"])
        row = f.execute(True)
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "PLANNER_UNCERTAIN_RESERVATION")
        self.assertEqual(f.calls, ["planner"])

    def test_planner_decline_has_safe_resume(self):
        f = self.fixture(test_studio3.Studio3)
        f.py()
        f.cfg.update(planner="local", files=[])
        f.deny = "send_planner"
        self.assertEqual(f.execute()["status"], "PAUSED")
        self.assertFalse(f.calls)
        f.deny = ""
        self.assertEqual(f.execute(True)["status"], "ACCEPTED")
        self.assertEqual([role for role, body in f.calls].count("planner"), 1)

    def test_legacy_preplanner_resume_is_held(self):
        f = self.fixture(test_studio3.Studio3)
        f.py()
        f.cfg.update(planner="local", files=[])
        row = f.execute(True)
        self.assertEqual(row["status"], "HOLD")
        self.assertEqual(row["reason"], "PLANNER_LEGACY_UNCERTAIN")
        self.assertFalse(f.calls)

    def test_proposal_retry_drains_original_batch_first(self):
        f = self.fixture(test_flow.Flow)
        original = f.model
        def model(role, body):
            edit = original(role, body)
            if body.get("path") == "m0.py":
                if not body.get("diagnostic"):
                    edit["after"] = "return ("
                else:
                    row = flow.read_state(f.out)
                    self.assertEqual({s["edit"]["path"] for s in row["edits"]},
                                     {"m1.py", "m2.py"})
                    raise ValueError("lost retry output")
            return edit
        f.model = model
        with self.assertRaisesRegex(ValueError, "lost retry output"):
            f.go()
        row = flow.read_state(f.out)
        self.assertEqual(set(row["pending"]), {"m0.py"})
        self.assertEqual(row["calls"], 4)
        before = list(f.calls)
        self.assertEqual(f.go(resume=True)["reason"], "LEGACY_UNCERTAIN_RESERVATION")
        self.assertEqual(before, f.calls)
