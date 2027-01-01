import json
import unittest
from ownerchef import project_sol,project_scope,project_work as work
import test_project_work
import test_project_sol
from ownerchef.real_document import digest

class StaticBindingTests(unittest.TestCase):
    def test_new_undefined_global_detected(self):
        from ownerchef.project_preflight import analyze
        old=b'BASE = {"a": 1}\ndef target(tree):\n    return tree == BASE\n'; new=old.replace(b'tree == BASE',b'tree == BASE and EDITABLE')
        self.assertEqual(analyze(old,new)['new_unbound'],['EDITABLE'])
    def test_import_inside_function_and_nested_scopes(self):
        from ownerchef.project_preflight import analyze
        old=b'def target(x):\n    return x\n'; new=b'def target(x):\n    from .contracts import identifier\n    def helper(y):\n        return identifier(y)\n    return helper(x)\n'; self.assertEqual(analyze(old,new)['new_unbound'],[])
    def test_preexisting_and_dynamic_not_certain(self):
        from ownerchef.project_preflight import analyze
        old=b'from m import *\ndef target(x):\n    return other(x)\n'; new=old.replace(b'other(x)',b'other(x) + maybe(x)'); result=analyze(old,new); self.assertTrue(result['uncertain']);self.assertEqual(result['new_unbound'],[])
    def test_new_global_from_nested_comprehension(self):
        from ownerchef.project_preflight import analyze
        old=b'def target(xs):\n    return list(xs)\n'; new=old.replace(b'list(xs)',b'[x for x in xs if x in EDITABLE]');self.assertEqual(analyze(old,new)['new_unbound'],['EDITABLE'])

class VerificationFirstTests(unittest.TestCase):
    setUp=test_project_work.ProjectWorkTests.setUp
    def plan(self,*,change='return a*b',verification_first=True):
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        (self.repo/'tests'/'test_calc.py').write_text('import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_mul(self): self.assertEqual(total(2,3),6)\n')
        base,counts=test_project_sol.ProjectSolTests.transport(self)
        calls=[]
        def send(role,packet):
            calls.append(role);answer,rec=base(role,packet)
            if role=='worker':
                obj=json.loads(answer);obj['calls'][0]['arguments']['after']=change;answer=json.dumps(obj);rec['output_sha256']=digest(answer.encode())
            return answer,rec
        result=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'multiply total',function='total',confirm=lambda _:'YES',transport=send,dependency_context=True,verification_first=verification_first)
        return result,calls
    def test_copy_and_trusted_test_before_review(self):
        result,calls=self.plan();self.assertEqual(calls,['worker']);self.assertEqual(result['status'],'WAITING_APPROVAL');self.assertIsNone(result['plan']['codex_sol']['review']); self.assertEqual(result['verification_state'],'AWAITING_INDEPENDENT_TESTS')
        copy=work.run(self.db,result['id'],result['approval']);self.assertEqual(copy['status'],'VERIFIED_COPY');self.assertEqual(copy['verification_state'],'AWAITING_INDEPENDENT_TESTS')
        with self.assertRaises(ValueError):work.test_run(self.db,result['id'],copy['test_approval'])
        tested=work.test_run(self.db,result['id'],copy['test_approval'],trusted=True);self.assertEqual(tested['status'],'TESTS_PASSED');self.assertEqual(tested['verification_state'],'REVIEW_POLICY_PENDING');self.assertEqual(calls,['worker']);self.assertIn('return a+b',(self.repo/'calc.py').read_text())
    def test_unbound_blocks_before_review_and_copy(self):
        result,calls=self.plan(change='return EDITABLE*a*b');self.assertEqual(calls,['worker']);self.assertEqual(result['status'],'BLOCKED');self.assertEqual(result['reason'],'CODEX_UNRESOLVED_GLOBAL');self.assertIsNone(result['approval'])
    def test_legacy_review_still_required(self):
        result,calls=self.plan(verification_first=False);self.assertEqual(calls,['worker','review']);self.assertEqual(result['plan']['codex_sol']['review']['verdict'],'PASS');self.assertNotIn('verification_state',result)
