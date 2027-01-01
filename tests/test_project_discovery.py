"""Black-box discovery checks. The command gets no hints about the culprit."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ownerchef import project_improve as improve, project_work as work
from ownerchef.store import connect, locked, state_root


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = base / "repo"
        self.out = base / "out"
        self.out.mkdir()
        (self.repo / "tests").mkdir(parents=True)
        self.src = self.repo / "arithmetic.py"
        self.src.write_text("def unrelated(x): return 5\n\ndef scale(x):\n    return 9 // x\n")
        (self.repo / "decoy.py").write_text("def scale(x): return x + 1\n")
        self.case("self.assertEqual(scale(0), 0)")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        state = state_root(base / "state")
        self.enterContext(locked(state))
        self.db = self.enterContext(connect(state))
        self.inputs = []

    def case(self, assertion, imports="from arithmetic import scale"):
        self.testfile = self.repo / "tests/test_math.py"
        self.testfile.write_text(f"import unittest\n{imports}\nclass Case(unittest.TestCase):\n"
                                 f"    def test_result(self):\n        {assertion}\n")

    def discover(self, *answers, **options):
        proposals = iter(answers)

        def infer(raw):
            self.inputs.append(json.loads(raw))
            before, after = next(proposals)
            return json.dumps(dict(diagnosis="incorrect expression", before=before, after=after))

        return improve.improve(self.db, root=self.repo, output=self.out, discover=True,
                               trusted=True, approve=True, auto=True, infer=infer, **options)

    def test_traceback_chooses_exact_definition_and_preserves_tests(self):
        result = self.discover(("9 // x", "9 // x if x else 0"))
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertEqual(result["discovery"]["method"], "traceback")
        self.assertEqual(result["discovery"]["function"], "scale")
        self.assertEqual(self.inputs[0]["path"], "arithmetic.py")
        self.assertNotIn("unrelated", self.inputs[0]["source"])
        self.assertIn("return 9 // x\n", self.src.read_text())
        self.assertEqual((Path(result["artifact"]) / "tests/test_math.py").read_bytes(), self.testfile.read_bytes())
        self.assertEqual(work.status(self.db, result["id"])["status"], "TESTS_PASSED")
        baseline = work.status(self.db, result["history"][0]["id"])
        self.assertEqual(baseline["plan"]["write_scope"], [])

    def test_assertion_resolves_aliased_import_and_retries_same_function(self):
        self.case("self.assertEqual(convert(2), 18)", "from arithmetic import scale as convert")
        result = self.discover(("9 // x", "9 + x"), ("9 + x", "9 * x"))
        self.assertEqual(result["discovery"]["method"], "assertion")
        self.assertEqual([row["passed"] for row in result["history"]], [0, 0, 1])
        self.assertEqual(len(self.inputs), 2)
        self.assertIn("9 + x", self.inputs[1]["source"])

    def test_ambiguous_assertion_cannot_start_edits(self):
        self.case("self.assertEqual(a.scale(2), b.scale(2))", "import arithmetic as a, decoy as b")
        result = self.discover()
        self.assertEqual(result["reason"], "AMBIGUOUS_TARGET")
        self.assertEqual(result["status"], "TESTS_FAILED")
        self.assertFalse(self.inputs)

    def test_test_only_failure_and_forged_log_have_no_target(self):
        self.case("print('arithmetic.py line 4 in scale'); self.fail('broken test')")
        self.assertEqual(self.discover()["reason"], "NO_CONFIDENT_TARGET")
        self.assertFalse(self.inputs)

    def test_two_different_tracebacks_stop_at_review(self):
        self.case("scale(0)\n    def test_other(self):\n        other(0)",
                  "from arithmetic import scale\nfrom decoy import scale as other")
        (self.repo / "decoy.py").write_text("def scale(x): return 1 / x\n")
        self.assertEqual(self.discover()["reason"], "AMBIGUOUS_TARGET")

    def test_long_method_uses_actual_error_line(self):
        self.src.write_text("class Numbers:\n    def divide(self, x):\n" +
                            "        # padding\n" * 300 + "        return 9 // x\n")
        self.case("self.assertEqual(Numbers().divide(0), 0)", "from arithmetic import Numbers")
        result = self.discover(("9 // x", "0 if not x else 9 // x"))
        self.assertEqual(result["discovery"]["function"], "Numbers.divide@303")
        self.assertEqual(result["status"], "TESTS_PASSED")

    def test_probes_find_uncovered_guarded_predicate_without_a_failing_test(self):
        self.src.write_text("import re\ndef scale(x): return x\n\ndef accepts(s):\n"
                            "    return isinstance(s, str) and bool(s.encode('ascii'))\n")
        result = self.discover(("bool(s.encode('ascii'))", "s.isascii() and bool(s)"), probes=True)
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertGreater(result["history"][0]["errors"], 0)
        self.assertEqual(result["discovery"]["function"], "accepts")
        self.assertGreater(result["passed"], 1)
        self.assertEqual(result["history"][0]["reported_tests"], result["reported_tests"])
        self.assertEqual(work.status(self.db, result["id"])["status"], "TESTS_PASSED")

    def test_disabled_probes_clean_suite_never_calls_model(self):
        self.src.write_text("def scale(x): return x\n")
        result = self.discover()
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertEqual(result["discovery"]["functions"], 2)
        self.assertFalse(self.inputs)

    def test_cannot_mix_explicit_targets_and_discovery(self):
        with self.assertRaises(ValueError):
            self.discover(path="decoy.py", function="scale")
        self.assertFalse(list(self.out.iterdir()))

    def test_untracked_python_is_opt_in_and_bound_to_receipt(self):
        module = self.repo / "local_helper.py"
        module.write_text("def plus(x): return x + 2\n")
        self.case("self.assertEqual(plus(1), 2)", "from local_helper import plus")
        self.assertEqual(self.discover()["reason"], "ENVIRONMENT_FAILURE")
        result = self.discover(("x + 2", "x + 1"), local_python=True)
        self.assertEqual(result["status"], "TESTS_PASSED")
        module.write_text("def plus(x): return 0\n")
        self.assertEqual(work.status(self.db, result["id"])["status"], "BLOCKED")

    def test_cli_discovery_clean_baseline(self):
        self.case("self.assertEqual(scale(1), 9)")
        run = subprocess.run([sys.executable, "-B", Path(__file__).resolve().parents[1] / "blusil",
                              "--state", self.out.parent / "state2", "project", "improve", self.repo,
                              "--discover", "--output-dir", self.out, "--approve-copies",
                              "--trust-project-code"], text=True, capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["passed"], 1)

    def test_support_files_for_test_execution_and_unicode_ranges(self):
        (self.repo / "launch").write_text("#!/usr/bin/env python3\nprint('ok')\n")
        (self.repo / "launch").chmod(0o700)
        (self.repo / "reference").write_text("#!/usr/bin/env python3\nprint('not executable')\n")
        (self.repo / "reference").chmod(0o600)
        self.src.write_text("RANGE = '豈-﫿'\ndef scale(x): return x\n")
        subprocess.run(["git", "-C", self.repo, "add", "launch", "reference"], check=True)
        self.case("import os; self.assertTrue(os.access('launch', os.X_OK)); self.assertFalse(os.access('reference', os.X_OK)); self.assertEqual(scale(1), 1)")
        self.assertEqual(self.discover()["status"], "TESTS_PASSED")

    def test_top_level_local_python_launcher_is_opt_in(self):
        (self.repo / "setup").write_text("#!/usr/bin/env python3\nprint('ok')\n")
        (self.repo / "extra").write_text("#!/bin/sh\nexit 1\n")
        self.case("import os; self.assertTrue(os.access('setup', os.X_OK)); self.assertFalse(os.path.exists('extra'))")
        result = self.discover(local_python=True)
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertEqual(result["discovery"]["coverage"]["local_python"], 1)

    def test_fix_cannot_turn_previously_unsupported_inputs_into_success(self):
        self.src.write_text("def scale(x): return x\n\ndef accepts(s):\n"
                            "    return isinstance(s, str) and bool(s.encode('ascii'))\n")
        result = self.discover(("bool(s.encode('ascii'))", "bool(s)"),
                               ("bool(s)", "s.isascii() and bool(s)"), probes=True)
        self.assertEqual([entry["status"] for entry in result["history"]],
                         ["TESTS_FAILED", "TESTS_FAILED", "TESTS_PASSED"])
        self.assertEqual(result["history"][1]["failures"], 2)
        self.assertIn("False", self.inputs[1]["failures"][0]["detail"])

    def test_predicate_repair_must_preserve_comparison_and_arguments(self):
        self.src.write_text("import hmac\ndef scale(x): return x\n\ndef same_code(given, saved):\n"
                            "    return isinstance(given,str) and isinstance(saved,str) and hmac.compare_digest(given,saved)\n")
        call = "hmac.compare_digest(given,saved)"
        result = self.discover((call, "given.isascii() and saved.isascii() and given == saved"),
                               (call, "given.isascii() and saved.isascii() and " + call), probes=True)
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertEqual(result["history"][1]["status"], "REJECTED")
        self.assertEqual(self.inputs[1]["previous_rejection"], "PREDICATE_CALL_CHANGED")
        self.assertEqual(len(list(self.out.iterdir())), 2)

    def test_probe_feedback_uses_observed_api_and_exception(self):
        self.src.write_text("import secrets\n"
                            "def scale(x): return x\n\ndef accepts(a,b):\n"
                            "    return isinstance(a,str) and isinstance(b,str) and secrets.compare_digest(a,b)\n")
        result = self.discover(("and secrets.", "and a.isascii() and b.isascii() and secrets."), probes=True)
        self.assertEqual(result["status"], "TESTS_PASSED")
        self.assertIn("secrets.compare_digest", self.inputs[0]["improve_request"])
        self.assertNotIn("hmac.", self.inputs[0]["improve_request"])
        self.assertNotIn("return secrets.compare_digest", self.inputs[0]["improve_request"])
