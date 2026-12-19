import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CARD_DEFAULT = dict(goal="fixture", requires=[], ensures=["ready"], allow_files=["storage.txt"],
                    forbid_files=["tests/contract.txt"], max_tokens=8000, max_attempts=2,
                    max_seconds=30, verify_cmd="fixture-ready")

def card(id="a", **kwargs):
    return dict(CARD_DEFAULT, id=id) | kwargs

class CLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state = self.base / "state"
        self.spec = self.base / "spec.json"

    def run_cli(self, *args, expected=0, env=None):
        p = subprocess.run([sys.executable, "-B", "-m", "ownerchef", "--state", str(self.state),
                            *map(str,args)], cwd=ROOT, capture_output=True, text=True,
                           env=os.environ | (env or {}), timeout=25)
        self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return json.loads(p.stdout) if p.stdout else None

    def start(self, data=None, **kwargs):
        self.spec.write_text(json.dumps(data or card()))
        return self.run_cli("start", self.spec, **kwargs)

    def test_verification_receipt_and_changed_result(self):
        out = self.start()
        self.assertEqual(out["status"], "READY_TO_VERIFY")
        verified = self.run_cli("verify", "a")
        self.assertEqual(verified["status"], "VERIFIED")
        self.assertEqual(verified["verification"]["snapshot_hash"], out["snapshot_hash"])
        (Path(out["result"]) / "storage.txt").write_text("tampered")
        after = self.run_cli("status", "a")
        self.assertEqual(after["status"], "BLOCKED")
        self.assertIsNone(after["verification"])

    def test_actual_parallel_overlap_and_join(self):
        out = self.start({"id":"meal", "cards":[card("a"), card("b", allow_files=["screen.txt"]),
             card("c", requires=["a","b"], allow_files=["summary.txt"])]})
        a,b,c = out["attempt_log"]
        self.assertLess(max(a["started"],b["started"]), min(a["ended"],b["ended"]))
        self.assertGreaterEqual(c["started"], max(a["ended"],b["ended"]))
        self.assertEqual(self.run_cli("verify","meal")["status"], "VERIFIED")

    def test_crash_stops_without_reexecuting(self):
        self.start(env={"OWNER_CHEF_FIXTURE_CRASH":"after-write"}, expected=86)
        out = self.run_cli("resume","a")
        self.assertEqual(out["status"],"BLOCKED")
        self.assertEqual(len(out["attempt_log"]),1)
        self.assertEqual(self.run_cli("resume","a")["attempt_log"],out["attempt_log"])

    def test_receipted_crash_resumes_without_duplicate(self):
        self.start(env={"OWNER_CHEF_FIXTURE_CRASH":"after-receipt"}, expected=86)
        out = self.run_cli("resume","a")
        self.assertEqual(out["status"],"READY_TO_VERIFY")
        self.assertEqual(len(out["attempt_log"]),1)
        self.assertEqual(self.run_cli("verify","a")["status"],"VERIFIED")

    def test_duplicate_start_and_spec_conflict(self):
        first = self.start()
        second = self.start()
        self.assertEqual(first["attempt_log"],second["attempt_log"])
        self.start(card(goal="changed"),expected=2)

    def test_context_request_caches_and_charges(self):
        out = self.start()
        rec = out["attempt_log"][0]
        self.assertEqual(rec["cache_hits"],1)
        self.assertEqual(rec["calls"],3)
        self.assertGreater(rec["tokens"],0)

    def test_budget_and_unsafe_command(self):
        self.assertEqual(self.start(card(max_tokens=1))["status"],"BLOCKED")
        self.start(card(verify_cmd="arbitrary"),expected=2)

    def test_write_boundary_and_protected_test(self):
        for i, name in enumerate(("README.txt","tests/contract.txt",".git")):
            with self.subTest(name=name):
                out=self.start(card(id=f"a{i}", fixture="bad-edit", target=name))
                self.assertEqual(out["status"],"REJECTED")
                self.assertIsNone(out["snapshot_hash"])

    def test_parallel_overlap_is_a_conflict(self):
        out=self.start({"id":"meal", "cards":[card("a"),card("b")]})
        self.assertEqual(out["status"],"BLOCKED")
        self.assertIn("conflict",out["reason"])
        self.assertIsNone(out["snapshot_hash"])

    def test_one_retry_with_evidence(self):
        first=self.start(card(fixture="repair"))
        self.assertEqual(first["status"],"READY_TO_VERIFY")
        second=self.run_cli("verify","a")
        self.assertEqual(second["status"],"READY_TO_VERIFY")
        self.assertEqual(len(second["attempt_log"]),2)
        self.assertEqual(self.run_cli("verify","a")["status"],"VERIFIED")

    def test_cycle_rejected(self):
        self.start({"id":"meal","cards":[card("a",requires=["b"]),card("b",requires=["a"])]},expected=2)

    def test_head_chef_turns_named_recipe_into_three_cards(self):
        data = {"id":"settings", "goal":"Save settings and show them", "recipe":"settings-demo"}
        out = self.start(data)
        self.assertEqual(out["status"],"READY_TO_VERIFY")
        self.assertEqual([a["card"] for a in out["attempt_log"]],["storage","screen","summary"])
        self.assertEqual(self.run_cli("verify","settings")["status"],"VERIFIED")

    def test_protected_test_delete_and_skip(self):
        for fixture in ("bad-delete","bad-skip"):
            out = self.start(card(id=fixture,fixture=fixture))
            self.assertEqual(out["status"],"REJECTED")

    def test_false_completion_does_not_verify(self):
        self.start(card(fixture="claim-only"))
        self.assertEqual(self.run_cli("verify","a")["status"],"READY_TO_VERIFY")
        out = self.run_cli("verify","a")
        self.assertEqual(out["status"],"FAILED")
        self.assertIsNone(out["verification"])

    def test_attempt_budget_prevents_retry(self):
        self.start(card(fixture="repair",max_attempts=1))
        out = self.run_cli("verify","a")
        self.assertEqual(out["status"],"BLOCKED")
        self.assertEqual(out["attempts"],1)
