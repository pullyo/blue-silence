import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from ownerchef import project_pilot as pilot, project_work as work
from ownerchef.store import connect, locked, state_root


class RepairAuditTests(unittest.TestCase):
    IDS = ["test_math.T.test_fix", "test_math.T.test_preserve"]

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.out = root/"repo", root/"out"
        self.repo.mkdir()
        self.out.mkdir()
        self.src = self.repo/"calc.py"
        self.src.write_text("def double(x):\n    return x+2\n")
        (self.repo/"tests").mkdir()
        self.test = self.repo/"tests/test_math.py"
        self.test.write_text(
            "import unittest\nfrom calc import double\nclass T(unittest.TestCase):\n"
            "    def test_fix(self): self.assertEqual(double(3),6)\n"
            "    def test_preserve(self): self.assertEqual(double(0),0)\n"
        )
        for args in (["init","-q"],["add","."]):
            subprocess.run(["git",*args],cwd=self.repo,check=True)
        state = state_root(root/"state")
        self.enterContext(locked(state))
        self.db = self.enterContext(connect(state))

    @staticmethod
    def edit(before, after):
        return lambda _: json.dumps({"calls":[{"tool":"project.replace",
            "arguments":{"path":"calc.py","before":before,"after":after}}]})

    def checked(self, plan):
        copied=work.run(self.db,plan["id"],plan["approval"])
        return work.test_run(self.db,plan["id"],copied["test_approval"],trusted=True)

    def repair(self, expr="return x*2", *, skip=False, run=True):
        if skip:
            self.test.write_text(self.test.read_text().replace(
                "    def test_preserve", "    @unittest.skip('skip')\n    def test_preserve"))
        parent=self.checked(work.create(self.db,self.repo,self.out,["calc.py"],"fix double",
                          infer=self.edit("return x+2","return x*3")))
        self.assertEqual(parent["status"],"TESTS_FAILED")
        child=work.repair_plan(self.db,parent["id"],["calc.py"],"complete repair",
                               infer=self.edit("return x*3",expr))
        return parent,self.checked(child) if run else child

    def compare(self,p,c,ids=None):
        return pilot.audit_repair(self.db,c["id"],ids or self.IDS,p["id"],trusted_contract=True)

    def test_actual_same_suite_parent_child_and_preservation(self):
        p,c=self.repair()
        result=self.compare(p,c)
        self.assertEqual(result["decision"],"AWAITING_REVIEW")
        self.assertEqual((result["before_passed"],result["after_passed"],result["preserved_pass_count"]),(1,2,1))
        self.assertFalse(result["adopted"] or result["execution_authority"] or result["os_sandbox_verified"])
        self.assertEqual(result["changed_paths"],["calc.py"])
        self.assertIn("return x+2",self.src.read_text())
        self.assertIn("return x*3",(Path(p["receipt"]["artifact"])/"calc.py").read_text())

    def test_failed_repair_rejected_and_no_regression_claim_without_ids(self):
        p,c=self.repair("return x+2")
        result=self.compare(p,c)
        self.assertEqual(result["decision"],"REJECT")
        self.assertIsNone(result["preserved_pass_count"])

    def test_untrusted_unrelated_or_partial_contract_held(self):
        p,c=self.repair()
        with self.assertRaisesRegex(ValueError,"EXPLICIT"):
            pilot.audit_repair(self.db,c["id"],self.IDS,p["id"])
        self.assertEqual(self.compare(c,c)["decision"],"HOLD")
        self.assertEqual(self.compare(p,c,self.IDS[:1])["decision"],"HOLD")
        self.assertEqual(self.compare(p,c,["test_math.T.test_fix","test_math.T.missing"])["decision"],"HOLD")

    def test_skipped_case_held(self):
        p,c=self.repair(skip=True)
        self.assertEqual(self.compare(p,c)["decision"],"HOLD")

    def test_pending_held(self):
        p,c=self.repair(run=False)
        self.assertEqual(self.compare(p,c)["decision"],"HOLD")

    def test_tampered_parent_held(self):
        p,c=self.repair()
        (Path(p["receipt"]["artifact"])/"calc.py").write_text("tampered")
        self.assertEqual(self.compare(p,c)["decision"],"HOLD")

    def test_receipt_tampering_held(self):
        p,c=self.repair()
        self.db.execute("UPDATE project_jobs SET test_receipt=? WHERE id=?",("{}",p["id"]))
        self.db.commit()
        self.assertEqual(self.compare(p,c)["decision"],"HOLD")

    def test_missing_relationship_held(self):
        p,c=self.repair()
        self.db.execute("DELETE FROM project_repairs WHERE parent_job=?", (p["id"],))
        self.db.commit()
        self.assertEqual(self.compare(p,c)["decision"],"HOLD")

    def test_mismatched_relationship_held(self):
        p,c=self.repair()
        self.db.execute("UPDATE project_repairs SET child_job=? WHERE parent_job=?", (p["id"],p["id"]))
        self.db.commit()
        self.assertEqual(self.compare(p,c)["decision"],"HOLD")
