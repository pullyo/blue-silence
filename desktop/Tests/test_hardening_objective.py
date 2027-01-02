"""Synthetic objective planner tests: no real provider or project code execution."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from ownerchef import mission_objective as o, codex_sol, next_check
from ownerchef.real_document import canonical,digest


class ObjectiveTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        for p in ('src/login.ts','src/session.ts','tests/login.test.ts','tests/session.test.ts'):
            dest=self.root/p
            dest.parent.mkdir(exist_ok=True)
            dest.write_text('// fixture content must not be transferred\n')
        self.calls=[]
        self.approvals=[]

    def preflight(self,root,required_tests,node=None):
        return dict(status='READY',inventory=sorted(required_tests),source_sha256=next_check.project_fingerprint(root),
                    dependency_sha256='d'*64,project_sha256='e'*64,toolchain_sha256='f'*64)

    def result(self):
        return dict(requirements=[
            dict(id='login',acceptance='Login succeeds',paths=['src/login.ts'],tests=['tests/login.test.ts'],depends_on=[]),
            dict(id='session',acceptance='Session persists',paths=['src/session.ts'],tests=['tests/session.test.ts'],depends_on=['login'])],
            unresolved=[])

    def model(self,role,p,*,result=None,bad_receipt=False):
        self.calls.append((role,p))
        answer=canonical(self.result() if result is None else result).decode()
        return answer,dict(thread_id=str(uuid.uuid4()),model=codex_sol.MODEL,started_ns=1,ended_ns=2,
                           usage=dict(input_tokens=12,cached_input_tokens=0,output_tokens=8),
                           input_sha256=digest(p),output_sha256='0'*64 if bad_receipt else digest(answer.encode()),
                           stdout_sha256=digest(answer.encode()))

    def approve(self,role,packet):
        self.approvals.append((role,packet))
        return True

    def draft(self,**kw):
        return o.draft(self.root,'Implement login and persistent sessions',kw.pop('model',self.model),
                       kw.pop('approve',self.approve),preflight=kw.pop('preflight',self.preflight),**kw)

    def test_exact_approval_existing_paths_and_test_mapping(self):
        result=self.draft()
        self.assertEqual(result['status'],'SPEC_REVIEW_REQUIRED')
        self.assertEqual(len(result['suggested_spec']['requirements']),2)
        self.assertEqual(self.approvals,self.calls)
        self.assertEqual(self.calls[0][0],o.ROLE)
        self.assertNotIn(b'fixture content',self.calls[0][1])
        self.assertEqual(result['input_sha256'],digest(self.calls[0][1]))
        self.assertEqual(result['unresolved'],[])

    def test_denial_does_not_dispatch(self):
        self.assertEqual(self.draft(approve=lambda *_:False)['status'],'PAUSED')
        self.assertFalse(self.calls)

    def test_bad_preflight_does_not_dispatch(self):
        with self.assertRaisesRegex(ValueError,'MISSION_OBJECTIVE_PREFLIGHT_CHANGED'):
            self.draft(preflight=lambda *a,**k:dict(status='BLOCKED'))
        self.assertFalse(self.calls)
        self.assertFalse(self.approvals)

    def test_invented_paths_tests_and_cyclic_dependencies_rejected(self):
        for key,bad in [('paths',['src/invented.ts']),('tests',['tests/invented.test.ts']),('depends_on',['session'])]:
            result=self.result()
            result['requirements'][0][key]=bad
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.draft(model=lambda r,p:self.model(r,p,result=result))

    def test_invalid_receipt_and_postapproval_source_change(self):
        with self.assertRaisesRegex(ValueError,'MISSION_OBJECTIVE_UNBOUND_RECEIPT'):
            self.draft(model=lambda r,p:self.model(r,p,bad_receipt=True))
        prior=len(self.calls)
        def change(*_):
            (self.root/'src/login.ts').write_text('// changed')
            return True
        with self.assertRaisesRegex(ValueError,'MISSION_OBJECTIVE_STALE_SCOPE'):
            self.draft(approve=change)
        self.assertEqual(len(self.calls),prior)

    def test_unresolved_is_preserved_not_called_complete(self):
        result=dict(requirements=[],unresolved=['No matching acceptance test confirms this goal.'])
        row=self.draft(model=lambda r,p:self.model(r,p,result=result))
        self.assertEqual(row['status'],'SPEC_REVIEW_REQUIRED')
        self.assertEqual(row['unresolved'],result['unresolved'])
        self.assertFalse(row['suggested_spec']['requirements'])


if __name__=='__main__':
    unittest.main()
