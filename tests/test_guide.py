import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class GuideTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.files = {
            "src/calc.py": "RATE = 2\ndef invoice_total(x):\n    return x * RATE\n",
            "src/view.py": "from calc import invoice_total\ndef show(x): return invoice_total(x)\n",
            "tests/test_view.py": "from view import show\ndef test_run(): assert show(1)==2\n",
            "other.py": "def irrelevant(): pass\n",
            "secret.py": "def invoice_total(): pass\n",
        }
        for path, body in self.files.items():
            p = self.root / path
            p.parent.mkdir(exist_ok=True)
            p.write_text(body)
        for args in (["init", "-q"], ["add", "."]):
            subprocess.run(["git", *args], cwd=self.root, check=True)

    def guide(self, *args, ok=True):
        r = subprocess.run(
            [sys.executable, "-B", "blusil", "guide", str(self.root), *args],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            capture_output=True,
            timeout=15,
        )
        if not ok:
            self.assertEqual(r.returncode, 2)
            return
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_exact_definition_beats_caller_and_traces_reverse_tests(self):
        data = self.guide("--request", "invoice_total 함수 수정")
        self.assertEqual(data["context"][0]["path"], "src/calc.py")
        self.assertEqual(
            data["impact"]["tests/test_view.py"],
            ["src/calc.py", "src/view.py", "tests/test_view.py"],
        )
        self.assertFalse(data["execution_authority"])
        self.assertNotIn("secret.py", json.dumps(data))
        self.assertNotIn("return x * RATE", json.dumps(data))
        self.assertNotIn("other.py", json.dumps(data))
        self.guide("--request", "x", "--file", "secret.py", ok=False)

    def test_reused_syntax_does_not_cache_stale_edges_or_syntax_errors(self):
        import ownerchef
        from importlib.util import find_spec

        self.assertIsNotNone(find_spec(ownerchef.__name__ + ".project_guide"))
        from ownerchef.project_guide import Index

        index = Index()
        first = index.inspect(self.root, "invoice_total")
        second = index.inspect(self.root, "invoice_total")
        self.assertEqual(first["snapshot_sha256"], second["snapshot_sha256"])
        self.assertEqual(second["parsed"], 0)
        (self.root / "src/view.py").write_text("def broken(:")
        new = index.inspect(self.root, "invoice_total")
        self.assertEqual(new["parsed"], 1)
        self.assertIn("src/view.py", new["unparsed"])
        self.assertNotIn("tests/test_view.py", new["impact"])
        self.assertNotEqual(first["snapshot_sha256"], new["snapshot_sha256"])
        self.guide(
            "--request",
            "invoice_total",
            "--snapshot",
            first["snapshot_sha256"],
            ok=False,
        )

    def test_unresolved_query_never_invents_targets(self):
        d = self.guide("--request", "알수없는요청")
        self.assertEqual(d["targets"], [])
        self.assertFalse(d["execution_authority"])

    def test_risk_and_size_are_independent(self):
        simple = self.guide("--request", "오타 수정", "--file", "other.py")
        self.assertIn("plan", simple)
        self.assertEqual(simple["plan"]["strategy"], "direct")
        risk = self.guide("--request", "결제 금액 오타 수정", "--file", "other.py")[
            "plan"
        ]
        self.assertEqual(risk["strategy"], "direct")
        self.assertTrue(risk["independent_review"])
        self.assertEqual(risk["risk"], "high")
        self.assertNotEqual(risk["id"], simple["plan"]["id"])
        self.assertEqual(
            self.guide("--request", "invoice_total 분석")["plan"]["workers"], 0
        )

    def test_automatic_selection_only_suggests_and_refreshes(self):
        p = self.guide("--request", "invoice_total 수정")
        self.assertIn("plan", p)
        self.assertTrue(p["plan"]["confirm_targets"])
        self.assertEqual(p["plan"]["strategy"], "partial")
        self.assertEqual(
            self.guide("--request", "모호한 요청")["plan"]["strategy"], "clarify"
        )
        (self.root / "src/view.py").write_text("from calc import invoice_total\n")
        self.assertNotEqual(
            p["plan"]["id"], self.guide("--request", "invoice_total 수정")["plan"]["id"]
        )

    def test_dependency_order_and_cycles(self):
        args = [
            "--request",
            "기능 추가",
            "--file",
            "src/view.py",
            "--file",
            "src/calc.py",
            "--file",
            "other.py",
        ]
        result = self.guide(*args)
        self.assertIn("plan", result)
        self.assertEqual(
            result["plan"]["waves"], [["other.py", "src/calc.py"], ["src/view.py"]]
        )
        self.assertEqual(result["plan"]["workers"], 2)
        (self.root / "src/calc.py").write_text("from view import show\n")
        self.assertEqual(self.guide(*args)["plan"]["strategy"], "blocked")
