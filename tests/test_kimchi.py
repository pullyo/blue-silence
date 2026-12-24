import hashlib
import json
import unittest

from ownerchef.kimchi import Kimchi, Event


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


SCOPE = digest("scope")
SNAPSHOT = digest("snapshot")


class KimchiTests(unittest.TestCase):
    def setUp(self):
        self.memory = Kimchi()
        self.memory.record_event(Event("job1", "check1", "VERIFY", SCOPE, "PASS", SNAPSHOT, SNAPSHOT))

    def candidate(self, version=1, scope=SCOPE, **kwargs):
        return self.memory.review_candidate("memo", version, scope, "fixture.ready-evidence",
                                            ("check1",), **kwargs)

    def approve(self, version=1, scope=SCOPE, expiry=100):
        self.memory.approve("memo", version, scope, now=1, expires_at=expiry)

    def reuse(self, job, check, outcome="PASS", scope=SCOPE):
        self.memory.record_reuse("memo", 1, scope, job, SNAPSHOT, now=2)
        self.memory.record_event(Event(job, check, "VERIFY", scope, outcome, SNAPSHOT, SNAPSHOT))
        self.memory.evaluate_reuse("memo", 1, job, check, now=3)

    def test_pass_journal_idempotence_and_unknown(self):
        event = Event("job1", "check1", "VERIFY", SCOPE, "PASS", SNAPSHOT, SNAPSHOT)
        self.assertEqual(self.memory.record_event(event), "check1")
        with self.assertRaises(ValueError):
            self.memory.record_event(Event("job2", "check1", "INTENT", SCOPE, "UNKNOWN"))
        self.memory.record_event(Event("job2", "intent2", "INTENT", SCOPE, "UNKNOWN"))
        self.assertEqual(len(self.memory.journal), 2)

    def test_evidence_required_and_scope_matched(self):
        self.assertEqual(self.candidate(scope=digest("other")).decision, "DEFER")
        self.assertEqual(self.memory.review_candidate("bad", 1, SCOPE, "fixture.ready-evidence",
                                                      ("absent",)).decision, "DEFER")
        self.memory.record_event(Event("job2", "claim", "ATTEMPT", SCOPE, "PASS"))
        self.assertEqual(self.memory.review_candidate("bad2", 1, SCOPE, "fixture.ready-evidence",
                                                      ("claim",)).decision, "DEFER")

    def test_explicit_approval_scope_version_expiry(self):
        self.assertEqual(self.candidate().decision, "KEEP")
        self.assertEqual(self.memory.recall(SCOPE, now=1)["items"], [])
        with self.assertRaises(ValueError):
            self.approve(version=2)
        self.approve(expiry=10)
        self.assertEqual(len(self.memory.recall(SCOPE, now=2)["items"]), 1)
        self.assertEqual(self.memory.recall(digest("other"), now=2)["items"], [])
        self.assertEqual(self.memory.recall(SCOPE, now=10)["items"], [])

    def test_duplicate_and_unrecognized_review(self):
        self.candidate()
        self.assertEqual(self.candidate().decision, "KEEP")
        self.assertEqual(self.memory.review_candidate("duplicate", 1, SCOPE, "fixture.ready-evidence",
                                                      ("check1",)).decision, "DROP")
        with self.assertRaises(ValueError):
            self.memory.review_candidate("new", 1, SCOPE, "untrusted freeform", ("check1",))

    def test_revoke_and_retired_version_history(self):
        self.candidate()
        self.approve()
        self.memory.revoke("memo", 1, SCOPE)
        self.assertEqual(self.memory.recall(SCOPE, now=3)["items"], [])
        self.assertEqual(self.candidate(version=2).decision, "KEEP")
        self.assertEqual(self.memory.recall(SCOPE, now=3)["items"], [])
        self.approve(version=2)
        self.assertEqual(self.memory.recall(SCOPE, now=3)["items"][0]["version"], 2)
        self.assertTrue(any(e["status"] == "RETIRED" for e in self.memory.history))

    def test_distinct_reuse_and_explicit_maturity(self):
        self.candidate()
        self.approve()
        with self.assertRaises(ValueError):
            self.memory.record_reuse("memo", 1, SCOPE, "job1", SNAPSHOT, now=2)
        self.reuse("job2", "check2")
        self.memory.evaluate_reuse("memo", 1, "job2", "check2", now=3)
        self.assertEqual(self.memory.recall(SCOPE, now=4)["items"][0]["independent_verified_reuses"], 1)
        with self.assertRaises(ValueError):
            self.memory.mature("memo", 1, SCOPE, now=4)
        self.reuse("job3", "check3")
        self.assertEqual(self.memory.recall(SCOPE, now=4)["items"][0]["status"], "ACTIVE_CANDIDATE")
        self.memory.mature("memo", 1, SCOPE, now=4)
        self.assertEqual(self.memory.recall(SCOPE, now=4)["items"][0]["status"], "MATURE_ADVISORY")

    def test_failure_excludes_recall(self):
        self.candidate()
        self.approve()
        self.reuse("job2", "check2", "FAIL")
        self.assertEqual(self.memory.recall(SCOPE, now=4)["items"], [])
        self.assertTrue(any(e["status"] == "NEEDS_RECHECK" for e in self.memory.history))

    def test_snapshot_mismatch_no_credit(self):
        self.candidate()
        self.approve()
        self.memory.record_reuse("memo", 1, SCOPE, "job2", SNAPSHOT, now=2)
        self.memory.record_event(Event("job2", "check2", "VERIFY", SCOPE, "PASS",
                                       digest("different"), SNAPSHOT))
        with self.assertRaises(ValueError):
            self.memory.evaluate_reuse("memo", 1, "job2", "check2", now=3)
        self.assertEqual(self.memory.recall(SCOPE, now=4)["items"][0]["independent_verified_reuses"], 0)

    def test_recall_budget_utf8(self):
        self.candidate()
        self.approve()
        for limit in (128, 512, 2048):
            pack = self.memory.recall(SCOPE, now=2, budget_bytes=limit)
            self.assertLessEqual(len(json.dumps(pack, ensure_ascii=False, separators=(",", ":")).encode()), limit)
            self.assertFalse(pack["execution_authority"])
        self.assertGreater(self.memory.recall(SCOPE, now=2, budget_bytes=128)["omitted"], 0)

    def test_scope_change_invalidates(self):
        self.candidate()
        self.approve()
        self.memory.review_freshness(SCOPE, digest("changed"), now=2)
        self.assertEqual(self.memory.recall(SCOPE, now=2)["items"], [])

    def test_explicit_retirement_after_recheck_preserves_history(self):
        self.candidate()
        self.approve(expiry=5)
        self.memory.review_freshness(SCOPE, SCOPE, now=5)
        self.memory.retire("memo", 1, SCOPE, reason_code="OBSOLETE")
        self.memory.retire("memo", 1, SCOPE, reason_code="OBSOLETE")
        self.assertEqual(self.memory.recall(SCOPE, now=6)["items"], [])
        retired = [e for e in self.memory.history if e["status"] == "RETIRED"]
        self.assertEqual(len(retired), 1)
        self.assertEqual(retired[0]["reason"], "OBSOLETE")
        with self.assertRaises(ValueError):
            self.approve()
        self.assertEqual(self.candidate(version=2).decision, "KEEP")
        self.assertEqual(self.memory.recall(SCOPE, now=6)["items"], [])
        with self.assertRaises(ValueError):
            self.memory.retire("memo", 1, SCOPE, reason_code="OBSOLETE")

    def test_active_retire_and_invalid_reason_denied(self):
        self.candidate()
        with self.assertRaises(ValueError):
            self.memory.retire("memo", 1, SCOPE, reason_code="OBSOLETE")
        self.memory.revoke("memo", 1, SCOPE)
        with self.assertRaises(ValueError):
            self.memory.retire("memo", 1, SCOPE, reason_code="untrusted freeform")
        self.memory.retire("memo", 1, SCOPE, reason_code="RECHECK_FAILED")
        self.assertEqual(self.memory.recall(SCOPE, now=2)["items"], [])

    def test_repeated_identical_approval_and_revocation_idempotent(self):
        self.candidate()
        self.approve()
        before = self.memory.history
        self.approve()
        self.assertEqual(before, self.memory.history)
        self.memory.revoke("memo", 1, SCOPE)
        before = self.memory.history
        self.memory.revoke("memo", 1, SCOPE)
        self.assertEqual(before, self.memory.history)
