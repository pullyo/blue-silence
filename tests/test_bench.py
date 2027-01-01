import json
import subprocess
import sys
import unittest
from pathlib import Path


class BenchmarkTests(unittest.TestCase):
    def command(self, *args, data=None, ok=True):
        result = subprocess.run(
            [sys.executable, "-B", "blusil", "bench", *args],
            input=data,
            capture_output=True,
            text=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=30,
        )
        if not ok:
            self.assertEqual(result.returncode, 2)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_missing_results_count_as_misses(self):
        export = self.command("export")
        self.assertEqual(len(export["items"]), 100)
        self.assertTrue(
            all(set(i) == {"id", "request", "files", "mode"} for i in export["items"])
        )
        raw = dict(suite=export["suite"], responses=[])
        report = self.command("score", data=json.dumps(raw))
        self.assertEqual(report["missing"], 100)
        self.assertEqual(report["review_correct"], 0)
        self.assertEqual(report["resolved"], 0)
        self.assertIsNone(report["usage"])

    def test_reject_foreign_or_repeated_response(self):
        export = self.command("export")
        row = dict(id=export["items"][0]["id"], answer="PASS")
        for suite, rows in [
            ("old", []),
            (export["suite"], [row, row]),
            (export["suite"], [dict(row, id="unknown")]),
        ]:
            self.command(
                "score", data=json.dumps(dict(suite=suite, responses=rows)), ok=False
            )

    def test_noop_partial_and_regression_never_get_full_credit(self):
        result = self.command("check")
        self.assertEqual(
            result["categories"],
            dict(normal=30, defect=30, unknown=10, single=10, multi=10, regression=10),
        )
        self.assertEqual(result["reference_resolved"], 30)
        self.assertEqual(result["partial_rejected"], 10)
        self.assertEqual(result["regressions_detected"], 10)
        self.assertEqual(result["baseline_resolved"], 0)
        self.assertEqual(result["paired_checks"], 30)

    def test_always_pass_reports_false_accepts_and_billing_separately(self):
        export = self.command("export")
        rows = [
            dict(
                id=i["id"],
                answer="PASS",
                input_tokens=100,
                cached_tokens=80,
                output_tokens=10,
                elapsed_ms=7,
            )
            for i in export["items"]
            if i["mode"] == "review"
        ]
        raw = dict(suite=export["suite"], responses=rows)
        report = self.command("score", "--rates", "3", "1", "5", data=json.dumps(raw))
        self.assertEqual(report["false_accepts"], 30)
        self.assertEqual(report["review_correct"], 30)
        self.assertEqual(report["missing"], 30)
        self.assertEqual(report["usage"]["estimated_micros"], 13300)
        rows[0]["cached_tokens"] = 101
        self.command("score", data=json.dumps(raw), ok=False)

    def test_arbitrary_code_cannot_run(self):
        export = self.command("export")
        it = next(i for i in export["items"] if i["mode"] == "repair")
        path = next(iter(it["files"]))
        rows = [dict(id=it["id"], answer={path: "__import__('sys').exit(0)"})]
        report = self.command(
            "score", data=json.dumps(dict(suite=export["suite"], responses=rows))
        )
        self.assertEqual(report["invalid"], 1)
        self.assertEqual(report["resolved"], 0)

    def test_comparison_rescores_matching_ids_and_does_not_credit_empty_entries(self):
        export = self.command("export")
        it = next(
            i
            for i in export["items"]
            if i["mode"] == "repair" and "distance.py" in i["files"]
        )
        before = dict(suite=export["suite"], responses=[dict(id=it["id"], answer={})])
        after = dict(
            suite=export["suite"],
            responses=[dict(id=it["id"], answer={"distance.py": "abs(x)"})],
        )
        delta = self.command("compare", data=json.dumps([before, after]))
        self.assertEqual(delta["gained"], [it["id"]])
        self.assertEqual(delta["resolved_delta"], 1)
        self.assertEqual(delta["paired"], 1)
        self.command(
            "compare", data=json.dumps([before, dict(after, responses=[])]), ok=False
        )

    def test_visible_context_omission_is_not_silently_autopassed(self):
        data = self.command("export")
        raw = dict(
            suite=data["suite"],
            responses=[
                dict(id=i["id"], answer="PASS")
                for i in data["items"]
                if i["mode"] == "review"
            ],
        )
        result = self.command("score", "--require-context", data=json.dumps(raw))
        self.assertEqual(result["unknown_correct"], 10)
        self.assertEqual(result["false_accepts"], 30)
        self.assertEqual(result["context_holds"], 10)
        self.assertEqual(result["review_correct"], 40)
