from pathlib import Path
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest

from ownerchef import project_work as work


class ProjectLogBudgetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "tests").mkdir()

    def run_fixture(self, code):
        (self.root / "tests/test_budget.py").write_text(
            "import unittest\nclass Case(unittest.TestCase):\n"
            "    def test_output(self):\n        " + code + "\n")
        return work._tests(self.root, [sys.executable, *work.TEST_COMMAND])

    def test_large_log_keeps_real_success(self):
        proof = self.run_fixture("print('x' * 100000); self.assertTrue(True)")
        self.assertEqual(work._test_outcome(proof), "TESTS_PASSED")
        self.assertEqual(proof["passed"], 1)
        self.assertEqual(proof["test_timeout_seconds"],120)
        self.assertGreater(proof["output_bytes"], 65536)
        self.assertTrue(proof["output_truncated"])
        self.assertLessEqual(len(proof["output_tail"].encode("utf-8")), 12288)

    def test_large_log_keeps_real_failure(self):
        proof = self.run_fixture("print('x' * 100000); self.fail('actual failure')")
        self.assertEqual(work._test_outcome(proof), "TESTS_FAILED")
        self.assertEqual(proof["failures"], 1)
        self.assertIn("actual failure", proof["diagnostics"][0]["detail"])

    def test_cap_and_full_digest(self):
        record = dict.fromkeys(work.COUNT_KEYS, 0)
        record.update(reported_tests=1, passed=1, suite_sha256="a"*64,
                      omitted_sha256="b"*64, diagnostics=[])
        data = b"p" * 100000 + b"tail\n"
        # Actual subprocess with a deterministic byte stream and result descriptor.
        cmd = [sys.executable, "-I", "-B", "-c",
               f"import os; os.write(2,b'p'*100000+b'tail\\n'); os.write(1,{json.dumps(record).encode()!r})"]
        proof = work._tests(self.root, cmd)
        self.assertEqual(proof["output_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(proof["output_tail"], data[-4096:].decode())
        self.assertEqual(proof["output_bytes"], len(data))
        with self.assertRaisesRegex(ValueError, "TEST_OUTPUT_LIMIT"):
            self.run_fixture("print('x' * (8 * 1024 * 1024 + 1))")

    def test_no_receipt_for_missing_structured_result_after_large_log(self):
        with self.assertRaisesRegex(ValueError, "TEST_RESULT_MISSING"):
            self.run_fixture("import os; print('x' * 100000, flush=True); os._exit(0)")


    def test_real_project_receipt_keeps_noisy_success_and_binds_metadata(self):
        from ownerchef.store import connect, locked, state_root
        from ownerchef.real_document import canonical, digest
        repo=self.root
        out=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (repo/'calc.py').write_text('def value(): return 1\n')
        (repo/'tests/test_calc.py').write_text(
            'import unittest\nfrom calc import value\nclass Case(unittest.TestCase):\n'
            '    def test_value(self):\n        print("x"*100000); self.assertEqual(value(),2)\n')
        subprocess.run(['git','init','-q',str(repo)],check=True)
        subprocess.run(['git','-C',str(repo),'add','calc.py','tests'],check=True)
        state=state_root(out/'state')
        self.enterContext(locked(state))
        db=self.enterContext(connect(state))
        plan=work.create(db,repo,out,['calc.py'],'Fix value',function='value',
                         replacement=('return 1','return 2'))
        copy=work.run(db,plan['id'],plan['approval'])
        result=work.test_run(db,plan['id'],copy['test_approval'],trusted=True,long_suite=True)
        self.assertEqual(result['status'],'TESTS_PASSED')
        proof=result['test_receipt']
        self.assertEqual(proof['test_timeout_seconds'],600)
        self.assertGreater(proof['output_bytes'],65536)
        self.assertTrue(proof['output_truncated'])
        self.assertEqual(work.status(db,plan['id'])['status'],'TESTS_PASSED')
        self.assertEqual((repo/'calc.py').read_text(),'def value(): return 1\n')
        # Even syntactically valid/receipt-hashed but inconsistent metadata fails.
        corrupt=canonical(proof | {'output_truncated':False})
        with db:
            db.execute('UPDATE project_jobs SET test_receipt=? WHERE id=?',
                       (corrupt.decode(),plan['id']))
            db.execute('UPDATE project_test_evidence SET receipt_sha256=? WHERE job=?',
                       (digest(corrupt),plan['id']))
        self.assertEqual(work.status(db,plan['id'])['status'],'BLOCKED')
