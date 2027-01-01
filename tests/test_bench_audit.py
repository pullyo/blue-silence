import json
import subprocess
import sys
import unittest
from pathlib import Path


class BenchAuditTests(unittest.TestCase):
    def command(self, *args, data=None):
        result = subprocess.run(
            [sys.executable, "-B", "blusil", "bench", *args],
            input=data,
            text=True,
            capture_output=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_all_model_passes_are_checked_without_changing_raw_score(self):
        suite = self.command("export")
        data = json.dumps(
            dict(
                suite=suite["suite"],
                responses=[
                    dict(id=item["id"], answer="PASS")
                    for item in suite["items"]
                    if item["mode"] == "review"
                ],
            )
        )
        report = self.command("audit", data=data)
        self.assertEqual(report["raw"], self.command("score", data=data))
        self.assertEqual(report["raw"]["false_accepts"], 30)
        self.assertEqual(report["summary"]["model_pass_counterexamples"], 30)
        self.assertEqual(report["summary"]["missing_context"], 10)
        self.assertEqual(report["summary"]["awaiting_independent_review"], 30)
        self.assertFalse(report["adopted"])
        self.assertFalse(report["execution_authority"])
        self.assertEqual(len(report["results"]), 70)

    def test_negative_model_verdict_with_passing_tests_is_not_reclassified(self):
        suite = self.command("export")
        data = json.dumps(
            dict(
                suite=suite["suite"],
                responses=[
                    dict(id=item["id"], answer="FAIL")
                    for item in suite["items"]
                    if item["mode"] == "review"
                ],
            )
        )
        report = self.command("audit", data=data)
        self.assertEqual(report["raw"]["false_rejects"], 30)
        self.assertEqual(report["summary"]["model_negative_disagreements"], 30)
        self.assertEqual(report["summary"]["awaiting_independent_review"], 0)
        self.assertEqual(report["summary"]["counterexamples"], 30)

    def test_independent_vectors_detect_new_boundary_case(self):
        from ownerchef.benchmark import check_review_candidate

        bad = {"another.py": "def f(x):\n    return max(0, x-4)\n"}
        vectors = {"another.py": [(0, 0), (4, 1), (9, 6)]}
        result = check_review_candidate(bad, vectors)
        self.assertEqual(result["status"], "COUNTEREXAMPLE")
        self.assertIn(
            {"path": "another.py", "input": 4, "expected": 1, "actual": 0},
            result["counterexamples"],
        )
        good = {"another.py": "def f(x):\n    return max(0, x-3)\n"}
        self.assertEqual(check_review_candidate(good, vectors)["status"], "TESTS_PASS")

    def test_missing_or_unsafe_contract_is_held_not_executed(self):
        from ownerchef.benchmark import check_review_candidate

        source = {"f.py": "def f(x):\n    return x\n"}
        self.assertEqual(check_review_candidate(source, {})["status"], "UNCHECKABLE")
        self.assertEqual(
            check_review_candidate(source, {"f.py": [(0, 0)]})["status"], "UNCHECKABLE"
        )
        self.assertEqual(
            check_review_candidate(source, {"f.py": [(0, 0), (0, 1)]})["status"],
            "UNCHECKABLE",
        )
        source["f.py"] = 'def f(x):\n    return __import__("os").system("true")\n'
        self.assertEqual(
            check_review_candidate(source, {"f.py": [(0, 0), (1, 1)]})["status"],
            "UNCHECKABLE",
        )
