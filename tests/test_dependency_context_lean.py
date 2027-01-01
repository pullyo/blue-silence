import json
import unittest
from ownerchef import project_sol,project_scope,project_dependencies
from test_dependency_context import DependencyContext,DependencyIntegration

class LeanPacket(unittest.TestCase):
    def test_lossless_deterministic_and_bounded(self):
        files,path,scope=DependencyContext().fixture()
        for goal in ('Check EDITABLE','Use contracts.identifier first'):
            legacy=json.loads(project_sol.worker_packet(path,files[path],goal,scope,dependency_context=True,files=files))
            lean=json.loads(project_sol.worker_packet(path,files[path],goal,scope,dependency_context='v2',files=files))
            self.assertEqual(project_dependencies.unpack_lean(lean.pop('dependency_context')),legacy.pop('dependency_context'))
            self.assertEqual(legacy,lean)
            self.assertEqual(project_sol.worker_packet(path,files[path],goal,scope,dependency_context='v2',files=files),project_sol.worker_packet(path,files[path],goal,scope,dependency_context='v2',files=dict(reversed(list(files.items())))))
    def test_invalid_version(self):
        files,path,scope=DependencyContext().fixture()
        for version in ('bad',1,None):
            with self.assertRaisesRegex(ValueError,'DEPENDENCY_CONTEXT_VERSION'):
                project_sol.worker_packet(path,files[path],'Check EDITABLE',scope,dependency_context=version,files=files)
    def test_private_declaration_still_rejected(self):
        files,path,scope=DependencyContext().fixture()
        files['pkg/contracts.py']=b'BASE = "api_key = sk-abcdefghijklmnopqrstuvwxyz123456"\n'
        for version in (True,'v2'):
            with self.assertRaisesRegex(ValueError,'CODEX_POTENTIAL_SECRET'):
                project_sol.worker_packet(path,files[path],'Check BASE',scope,dependency_context=version,files=files)

class LeanApproval(unittest.TestCase):
    setUp=DependencyIntegration.setUp
    def test_exact_consent_and_copy(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import digest
        from test_project_sol import ProjectSolTests
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        base,_=ProjectSolTests.transport(self)
        shown=[];sent=[]
        def send(role,packet):
            sent.append((role,packet));return base(role,packet)
        result=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'multiply in calc.py',function='total',confirm=lambda p:shown.extend(p) or 'YES',transport=send,dependency_context='v2')
        self.assertEqual(result['status'],'WAITING_APPROVAL')
        self.assertEqual(result['plan']['dependency_context_version'],'v2')
        self.assertEqual(shown,[sent[0][1]])
        self.assertEqual(digest(shown[0]),result['plan']['codex_sol']['cards'][0]['input_sha256'])
        self.assertEqual([r for r,_ in sent],['worker','review'])
        self.assertEqual(work.run(self.db,result['id'],result['approval'])['status'],'VERIFIED_COPY')
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())

    def test_verification_first_exact_consent_and_trusted_test(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import digest
        from test_project_sol import ProjectSolTests
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        (self.repo/'tests'/'test_calc.py').write_text('import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_mul(self): self.assertEqual(total(2,3),6)\n')
        shown=[]; sent=[]; base,_=ProjectSolTests.transport(self)
        def send(role,packet):
            sent.append((role,packet));return base(role,packet)
        result=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'multiply total',function='total',confirm=lambda p:shown.extend(p) or 'YES',transport=send,dependency_context='v2',verification_first=True)
        self.assertEqual(result['plan']['dependency_context_version'],'v2')
        self.assertEqual(shown,[sent[0][1]])
        self.assertEqual(digest(shown[0]),result['plan']['codex_sol']['cards'][0]['input_sha256'])
        copy=work.run(self.db,result['id'],result['approval'])
        self.assertEqual(copy['verification_state'],'AWAITING_INDEPENDENT_TESTS')
        with self.assertRaises(ValueError):
            work.test_run(self.db,result['id'],copy['test_approval'])
        tested=work.test_run(self.db,result['id'],copy['test_approval'],trusted=True)
        self.assertEqual(tested['status'],'TESTS_PASSED')
        self.assertEqual(tested['verification_state'],'REVIEW_POLICY_PENDING')
        self.assertEqual([r for r,_ in sent],['worker'])
    def test_decline_lean_packet_never_calls_model(self):
        from ownerchef import project_work as work
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        result=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'multiply in calc.py',function='total',confirm=lambda p:'NO',transport=lambda *args:self.fail('unauthorized model call'),dependency_context='v2')
        self.assertEqual(result['status'],'CANCELLED')
