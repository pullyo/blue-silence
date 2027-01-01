import json
from pathlib import Path
import tempfile
import subprocess
import unittest
from importlib.util import find_spec

from ownerchef import project_work, project_guide
from ownerchef.store import state_root, connect, locked


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("ownerchef.project_pilot"))
        from ownerchef import project_pilot

        self.api = project_pilot
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.out = self.root / "out"
        self.repo.mkdir()
        self.out.mkdir()
        self.src = self.repo / "numbers_demo.py"
        self.src.write_text("def double(x):\n    return x+2\n\ndef keep(): return 3\n")
        (self.repo / "tests").mkdir()
        self.test = self.repo / "tests/test_math.py"
        self.test.write_text(
            "import unittest\nfrom numbers_demo import double\nclass T(unittest.TestCase):\n    def test_fix(self): self.assertEqual(double(3),6)\n    def test_old(self): self.assertEqual(double(2),4)\n"
        )
        for args in (["init", "-q"], ["add", "."]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        self.state = state_root(self.root / "state")
        self.enterContext(locked(self.state))
        self.db = self.enterContext(connect(self.state))
        self.request = "fix double"
        self.log = []

    def run_plan(self, *answers, stale=False, attempts=2):
        plan = project_guide.Index().inspect(self.repo, self.request, [self.src.name])[
            "plan"
        ]

        def worker(raw):
            self.log.append(json.loads(raw))
            return json.dumps(
                {
                    "calls": [
                        {
                            "tool": "project.replace",
                            "arguments": {
                                "path": self.src.name,
                                "before": "return x+2",
                                "after": answers[len(self.log) - 1],
                            },
                        }
                    ]
                }
            )

        return self.api.propose(
            self.db,
            self.repo,
            self.out,
            self.request,
            self.src.name,
            "double",
            "invalid" if stale else plan["id"],
            worker,
            attempts,
        )

    def test_invalid_syntax_can_be_corrected_but_never_auto_applied(self):
        j = self.run_plan("return x*", "return x*2")
        self.assertEqual(j["status"], "WAITING_APPROVAL")
        self.assertEqual(len(self.log), 2)
        self.assertIn("FILE_SYNTAX_INVALID", str(self.log[1]))
        self.assertNotIn("def keep", str(self.log))
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertIn("return x+2", self.src.read_text())
        with self.assertRaises(ValueError):
            project_work.run(self.db, j["id"], "wrong")

    def test_wrong_plan_prevents_call(self):
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.run_plan("return x*2", stale=True)
        self.assertFalse(self.log)

    def test_repeat_or_exhaustion_stops_without_saving(self):
        with self.assertRaises(ValueError):
            self.run_plan("return x*", "return x*", attempts=3)
        self.assertEqual(len(self.log), 2)
        self.assertEqual(
            self.db.execute("select count(*) from project_jobs").fetchone()[0], 0
        )

    def test_scope_change_aborts_without_retry(self):
        with self.assertRaises(ValueError):
            self.run_plan("return 1\n\ndef surprise(): return 2")
        self.assertEqual(len(self.log), 1)

    def checked(self, expr):
        self.log.clear()
        j = self.run_plan(expr)
        c = project_work.run(self.db, j["id"], j["approval"])
        return project_work.test_run(self.db, j["id"], c["test_approval"], trusted=True)

    def test_exact_inventory_and_mandatory_review(self):
        j = self.checked("return x*2")
        ids = ["test_math.T.test_fix", "test_math.T.test_old"]
        answer = self.api.audit(self.db, j["id"], ids)
        self.assertEqual(answer["decision"], "AWAITING_REVIEW")
        self.assertFalse(answer["adopted"])
        self.assertEqual(self.api.audit(self.db, j["id"], ids[:1])["decision"], "HOLD")
        self.src.write_text("x=0\n")
        self.assertEqual(self.api.audit(self.db, j["id"], ids)["decision"], "HOLD")

    def test_failure_and_skip_never_accepted(self):
        j = self.checked("return x+3")
        ids = ["test_math.T.test_fix", "test_math.T.test_old"]
        self.assertEqual(self.api.audit(self.db, j["id"], ids)["decision"], "REJECT")
        self.test.write_text(
            self.test.read_text().replace(
                "def test_old", "@unittest.skip('x')\n    def test_old"
            )
        )
        j = self.checked("return x*2")
        self.assertEqual(self.api.audit(self.db, j["id"], ids)["decision"], "HOLD")
