import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from ownerchef import project_work as work
from ownerchef.store import connect, locked, state_root


class ImprovementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.repo, self.out = base / "repo", base / "out"
        self.repo.mkdir()
        self.out.mkdir()
        self.src = self.repo / "calc.py"
        self.original = "def total(a,b):\n    return a+b\n\ndef other():\n    return 42\n"
        self.src.write_text(self.original)
        (self.repo / "tests").mkdir()
        self.tests = self.repo / "tests/test_calc.py"
        self.case("self.assertEqual(total(2,3),6)")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        state = state_root(base / "state")
        self.enterContext(locked(state))
        self.db = self.enterContext(connect(state))
        self.options = dict(root=self.repo, output=self.out, path="calc.py", function="total",
                            request="Correct the calculation", trusted=True, approve=True, auto=True)

    def case(self, body):
        self.tests.write_text("import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n"
                              "    def test_control(self): self.assertTrue(True)\n"
                              "    def test_total(self): " + body + "\n")

    def improve(self, *answers, **options):
        from ownerchef import project_improve
        self.inputs = []
        replies = iter(answers)

        def model(raw):
            packet = json.loads(raw)
            self.inputs.append(packet)
            answer = next(replies)
            if callable(answer):
                return answer()
            before, after = answer
            return json.dumps(dict(diagnosis="wrong operator", before=before, after=after))

        return project_improve.improve(self.db, infer=model, **(self.options | options))

    def test_second_candidate_uses_latest_failed_copy_and_real_assertion(self):
        self.case("print('fake stdout'); self.assertEqual(total(2,3),6)")
        result = self.improve(("a+b", "a-b"), ("a-b", "a*b"))
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertEqual([s["status"] for s in result["history"]],
                         ["TESTS_FAILED", "TESTS_FAILED", "TESTS_PASSED"])
        first, second = self.inputs
        self.assertNotIn("fake stdout", json.dumps(first))
        self.assertEqual(first["failures"][0]["type"], "AssertionError")
        self.assertIn("test_total", first["failures"][0]["test"])
        self.assertEqual(first["failures"][0]["assertion"], "self.assertEqual(total(2,3),6)")
        self.assertIn("5 != 6", first["failures"][0]["detail"])
        self.assertIn("-1 != 6", second["failures"][0]["detail"])
        self.assertIn("a+b", second["original_source"])
        self.assertIn("5 != 6", second["initial_failure"]["detail"])
        self.assertIn("a-b", second["source"])
        self.assertNotIn("other", second["source"])
        job = work.status(self.db, result["id"])
        self.assertEqual(job["status"], "TESTS_PASSED")
        copy = Path(job["receipt"]["artifact"])
        self.assertEqual((copy / "calc.py").read_text(), self.original.replace("a+b", "a*b"))
        self.assertEqual((copy / "tests/test_calc.py").read_bytes(), self.tests.read_bytes())
        self.assertEqual(self.src.read_text(), self.original)
        with self.db:
            self.db.execute("UPDATE project_jobs SET test_receipt=NULL WHERE id=?",
                            (result["history"][0]["id"],))
        self.assertEqual(work.status(self.db, result["id"])["status"], "BLOCKED")

    def test_invalid_proposal_gets_feedback_without_execution(self):
        result = self.improve(("a+b", "("), ("a+b", "a*b"))
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertIn("FILE_SYNTAX_INVALID", self.inputs[1]["previous_rejection"])
        self.assertEqual(len(list(self.out.iterdir())), 2)

    def test_out_of_scope_and_exhaustion(self):
        result = self.improve(("return 42", "return 1"), attempts=1)
        self.assertEqual(result["status"], "TESTS_FAILED")
        self.assertEqual(result["reason"], "ATTEMPT_LIMIT")
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_cycle_stops_before_retesting_old_bytes(self):
        result = self.improve(("a+b", "a-b"), ("a-b", "a+b"), attempts=3)
        self.assertEqual(result["reason"], "REPEATED_CANDIDATE")
        self.assertEqual(len(list(self.out.iterdir())), 2)

    def test_passing_baseline_never_calls_model(self):
        self.case("self.assertEqual(total(2,3),5)")
        self.assertEqual(self.improve()["status"], "TESTS_PASSED")
        self.assertFalse(self.inputs)

    def test_missing_dependency_is_not_a_code_repair(self):
        self.case("import definitely_unavailable_blusil_fixture")
        result = self.improve()
        self.assertEqual(result["reason"], "ENVIRONMENT_FAILURE")
        self.assertEqual(result["status"], "TESTS_FAILED")
        self.assertFalse(self.inputs)

    def test_skip_cannot_replace_a_failed_test(self):
        self.case("self.skipTest('hidden') if total(2,3)==6 else self.fail('bug')")
        result = self.improve(("a+b", "a*b"))
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(work.status(self.db, result["id"])["status"], "BLOCKED")

    def test_unverified_baseline_stops_without_inference(self):
        self.tests.write_text("import unittest\n")
        self.assertEqual(self.improve()["status"], "TESTS_UNVERIFIED")
        self.assertFalse(self.inputs)

    def test_approval_and_scope_are_mandatory(self):
        for options in (dict(trusted=False), dict(approve=False), dict(attempts=4),
                        dict(path="tests/test_calc.py", function="T.test_total")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.improve(**options)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_review_can_decline_without_executing_candidate(self):
        result = self.improve(("a+b", "a*b"), auto=False, review=lambda _: False)
        self.assertEqual(result["reason"], "REVIEW_DECLINED")
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_source_drift_during_inference_stops(self):
        def drift():
            self.src.write_text(self.original + "# changed\n")
            return json.dumps(dict(diagnosis="operator", before="a+b", after="a*b"))
        with self.assertRaisesRegex(ValueError, "STALE_PROJECT_SNAPSHOT"):
            self.improve(drift)
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_existing_failed_edit_inherits_exact_function(self):
        plan = work.create(self.db, self.repo, self.out, ["calc.py"], "fix total",
                           function="total", replacement=("a+b", "a-b"))
        copy = work.run(self.db, plan["id"], plan["approval"])
        work.test_run(self.db, copy["id"], copy["test_approval"], trusted=True)
        options = dict(root=None, output=None, path=None, function=None, from_job=plan["id"])
        result = self.improve(("a-b", "a*b"), **options)
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertEqual(result["history"][0]["id"], plan["id"])
        with self.assertRaisesRegex(ValueError, "REPAIR_LIMIT_REACHED"):
            self.improve(**options)

    def test_cli_baseline_needs_no_model_if_already_passing(self):
        import sys
        self.case("self.assertEqual(total(2,3),5)")
        cmd = [sys.executable, "-B", Path(__file__).resolve().parents[1] / "blusil",
               "--state", self.out.parent / "cli-state", "project", "improve", self.repo,
               "--output-dir", self.out, "--file", "calc.py", "--function", "total",
               "--request", "fix total", "--approve-copies", "--trust-project-code"]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "TESTS_PASSED")
