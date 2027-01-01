import json
import unittest
from ownerchef import project_work as work
from ownerchef.real_document import digest
import test_project_work
import test_project_sol

class LeanRiskReviewTests(unittest.TestCase):
    setUp=test_project_work.ProjectWorkTests.setUp
    def proposal(self, change='return a*b', oracle=True, skip=False, guarded=True):
        (self.repo/'calc.py').write_text('def total(a,b):\n'+('    if type(a) is not int or type(b) is not int: return None\n' if guarded else '')+'    return a+b\n')
        (self.repo/'tests/test_calc.py').write_text('import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_mul(self): self.assertEqual(total(2,3),6)\n'+('    def test_skip(self): self.skipTest("no")\n' if skip else ''))
        base,_=test_project_sol.ProjectSolTests.transport(self)
        calls=[]
        def send(role,packet):
            calls.append(role)
            answer,rec=base(role,packet)
            if role=='worker':
                obj=json.loads(answer);obj['calls'][0]['arguments']['after']=change
                answer=json.dumps(obj);rec['output_sha256']=digest(answer.encode())
            return answer,rec
        kwargs={'review_policy':True}
        if oracle: kwargs['oracle_tests']=['test_calc.T.test_mul']
        p=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'multiply total',function='total',confirm=lambda _:'YES',transport=send,dependency_context='v2',verification_first=True,**kwargs)
        return p,calls
    def _tested(self,p):
        copy=work.run(self.db,p['id'],p['approval'])
        return work.test_run(self.db,p['id'],copy['test_approval'],trusted=True)
    def test_exact_oracle_and_pure_function(self):
        p,calls=self.proposal()
        r=self._tested(p)
        self.assertEqual(r['status'],'TESTS_PASSED')
        self.assertEqual(r['verification_state'],'VERIFIED_BY_POLICY')
        self.assertEqual(calls,['worker'])
        self.assertEqual(r['review_policy']['claim_scope'],'EXACT_DECLARED_PRIMITIVE_ORACLE_ONLY')
        self.assertEqual(r['review_policy']['literal_contract'][0]['args'],[{'type':'int','value':2},{'type':'int','value':3}])
        self.assertEqual(work.status(self.db,p['id'])['review_policy'],r['review_policy'])
    def test_no_oracle(self):
        p,_=self.proposal(oracle=False)
        r=self._tested(p)
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        self.assertIn('ORACLE_ABSENT',r['review_policy']['reasons'])
    def test_skipped_test(self):
        p,_=self.proposal(skip=True)
        r=self._tested(p)
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        self.assertIn('ORACLE_SUITE_MISMATCH',r['review_policy']['reasons'])
    def test_unbound_preserved(self):
        p,_=self.proposal(change='return MISSING*a*b')
        self.assertEqual(p['status'],'BLOCKED')
        self.assertEqual(p['plan']['codex_sol']['blocked_candidate'][0]['after'],'return MISSING*a*b')
        self.assertEqual(p['plan']['changes'],[])
        self.assertIsNone(p['approval'])
    def test_call_review_required(self):
        p,_=self.proposal(change='return abs(a*b)')
        r=self._tested(p)
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
    def test_policy_receipt_tamper(self):
        p,_=self.proposal();self._tested(p)
        with self.db:self.db.execute('UPDATE project_risk_review_evidence SET decision_sha256=? WHERE job=?',('0'*64,p['id']))
        self.assertEqual(work.status(self.db,p['id'])['status'],'BLOCKED')

    def test_unrelated_passing_oracle_never_sufficient(self):
        # Simulate an operator declaring an unrelated test suite at planning.
        from ownerchef.project_risk_review import _target_oracle
        files={'calc.py':b'def total(a,b):\n    if type(a) is not int or type(b) is not int: return None\n    return a+b\n','tests/test_calc.py':b'import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_mul(self): self.assertEqual(2+2,4)\n'}
        self.assertFalse(_target_oracle(files,'calc.py',{'name':'total'},['test_calc.T.test_mul']))
    def test_risk_scope_rejects_sensitive_and_dynamic_module(self):
        from ownerchef.project_risk_review import classify
        old=b'def total(a,b):\n    return a+b\n'
        self.assertTrue(classify('payments.py',old,old,{'name':'total'}))
        old=b'import external\n'+old
        self.assertTrue(classify('calc.py',old,old,{'name':'total'}))
    def test_artifact_mutation_revokes_policy(self):
        p,_=self.proposal();r=self._tested(p)
        from pathlib import Path
        (Path(r['receipt']['artifact'])/'calc.py').write_text('def total(a,b): return 0\n')
        self.assertEqual(work.status(self.db,p['id'])['status'],'BLOCKED')

    def test_unguarded_overloads_require_review(self):
        p,_=self.proposal(guarded=False)
        r=self._tested(p)
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        self.assertIn('RISK_FUNCTION_SHAPE',r['review_policy']['reasons'])
    def test_type_annotation_not_runtime_guard(self):
        from ownerchef.project_risk_review import classify
        old=b'def total(a:int,b:int):\n    return a+b\n'
        self.assertTrue(classify('calc.py',old,old,{'name':'total'}))

    def test_review_after_exact_trusted_tests_one_shot(self):
        from ownerchef.project_post_test_review import run
        p,calls=self.proposal(guarded=False)
        with self.assertRaises(ValueError): run(self.db,p['id'],confirm=lambda _: 'YES')
        tested=self._tested(p)
        sent=[]
        base,_=test_project_sol.ProjectSolTests.transport(self)
        def send(role,raw):
            sent.append(json.loads(raw));return base(role,raw)
        result=run(self.db,p['id'],confirm=lambda p:'YES',transport=send)
        self.assertEqual(result['verification_state'],'VERIFIED_BY_REVIEW')
        self.assertEqual(len(sent),1)
        self.assertEqual(sent[0]['trusted_test_evidence']['test_receipt_sha256'],tested['review_policy']['test_receipt_sha256'])
        self.assertEqual(calls,['worker'])
        with self.assertRaises(ValueError): run(self.db,p['id'],confirm=lambda _: 'YES',transport=send)
        self.assertEqual(len(sent),1)
    def test_review_decline_then_reject(self):
        from ownerchef.project_post_test_review import run
        p,_=self.proposal(guarded=False);self._tested(p)
        base,calls=test_project_sol.ProjectSolTests.transport(self,reject=True)
        r=run(self.db,p['id'],confirm=lambda _:'NO',transport=base)
        self.assertEqual(calls,[])
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        r=run(self.db,p['id'],confirm=lambda _:'YES',transport=base)
        self.assertEqual(r['verification_state'],'REVIEW_REJECTED')
        self.assertEqual(calls,['review'])
    def test_review_pass_missing_oracle_not_verified(self):
        from ownerchef.project_post_test_review import run
        p,_=self.proposal(oracle=False);self._tested(p)
        base,_=test_project_sol.ProjectSolTests.transport(self)
        r=run(self.db,p['id'],confirm=lambda _:'YES',transport=base)
        self.assertEqual(r['verification_state'],'REVIEW_PASSED_ORACLE_INCOMPLETE')
    def test_review_binding_tamper_revokes(self):
        from ownerchef.project_post_test_review import run
        p,_=self.proposal(guarded=False);self._tested(p)
        base,_=test_project_sol.ProjectSolTests.transport(self)
        r=run(self.db,p['id'],confirm=lambda _:'YES',transport=base)
        self.assertEqual(r['verification_state'],'VERIFIED_BY_REVIEW')
        with self.db:self.db.execute('UPDATE project_post_test_review_evidence SET record_sha256=? WHERE job=?',('0'*64,p['id']))
        self.assertEqual(work.status(self.db,p['id'])['status'],'BLOCKED')

    def test_review_reused_worker_thread_rejected(self):
        from ownerchef.project_post_test_review import run
        p,_=self.proposal(guarded=False);self._tested(p)
        base,_=test_project_sol.ProjectSolTests.transport(self)
        worker=p['plan']['codex_sol']['cards'][0]['attempts'][-1]['receipt']['thread_id']
        def send(role,raw):
            answer,receipt=base(role,raw);receipt['thread_id']=worker
            return answer,receipt
        r=run(self.db,p['id'],confirm=lambda _:'YES',transport=send)
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        self.assertEqual(r['post_test_review']['reason'],'REVIEW_NOT_INDEPENDENT')
        with self.assertRaises(ValueError):run(self.db,p['id'],confirm=lambda _:'YES',transport=send)
    def test_review_stale_after_consent_no_transport(self):
        from ownerchef.project_post_test_review import run
        p,_=self.proposal(guarded=False);self._tested(p)
        base,calls=test_project_sol.ProjectSolTests.transport(self)
        def confirm(_):
            (self.repo/'calc.py').write_text('def total(a,b): return 9\n')
            return 'YES'
        with self.assertRaises(ValueError):run(self.db,p['id'],confirm=confirm,transport=base)
        self.assertEqual(calls,[])
    def test_type_guard_contract_rejects_bool_as_int(self):
        from ownerchef.project_risk_review import _target_oracle
        files={'calc.py':b'def total(a,b):\n    if type(a) is not int or type(b) is not int: return None\n    return a+b\n',
               'tests/test_calc.py':b'import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_mul(self): self.assertEqual(total(True,2),3)\n'}
        self.assertEqual(_target_oracle(files,'calc.py',{'name':'total'},['test_calc.T.test_mul']),[])
    def test_review_wrong_candidate_tag_rejected(self):
        from ownerchef.project_post_test_review import run
        p,_=self.proposal(guarded=False);self._tested(p)
        base,_=test_project_sol.ProjectSolTests.transport(self)
        def send(role,raw):
            answer,rec=base(role,raw)
            answer=json.dumps({'candidate_sha256':'0'*64,'verdict':'PASS'})
            rec['output_sha256']=digest(answer.encode());return answer,rec
        r=run(self.db,p['id'],confirm=lambda _:'YES',transport=send)
        self.assertEqual(r['verification_state'],'REVIEW_REQUIRED')
        self.assertEqual(r['post_test_review']['reason'],'REVIEW_BINDING_MISMATCH')
