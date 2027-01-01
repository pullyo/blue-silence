import json
import unittest
from ownerchef import project_sol,project_scope

class DependencyContext(unittest.TestCase):
    def fixture(self):
        files={'pkg/task.py':b'from .contracts import BASE\n\ndef before(x):\n    from .contracts import identifier\n    return identifier(x)\n\ndef target(tree):\n    return tree.keys() == BASE.keys()\n', 'pkg/contracts.py':b'BASE = {"a": 1, "b": 2}\nEDITABLE = frozenset(("a",))\nSECRET_UNRELATED = "not requested"\ndef identifier(s):\n    return s\n', 'pkg/unrelated.py':b'PRIVATE = "unrelated"\n'}
        path='pkg/task.py';scope=project_scope.select(path,files[path],'','target'); return files,path,scope
    def test_legacy_packet_unchanged(self):
        files,path,scope=self.fixture(); packet=json.loads(project_sol.worker_packet(path,files[path],'Check EDITABLE',scope)); self.assertEqual(set(packet),{'path','source','goal','scope'})
    def test_related_export_and_available_import(self):
        files,path,scope=self.fixture(); packet=json.loads(project_sol.worker_packet(path,files[path],'Check EDITABLE',scope,dependency_context=True,files=files)); ctx=packet['dependency_context']; text=json.dumps(ctx,ensure_ascii=False); self.assertIn('from .contracts import BASE',text); self.assertIn('EDITABLE = frozenset',text); self.assertNotIn('SECRET_UNRELATED',text); self.assertNotIn('unrelated.py',text); self.assertNotIn('EDITABLE',ctx['module_bindings']); self.assertEqual(packet['source'],project_scope.window(files[path],scope).decode())
    def test_existing_local_import_example(self):
        files,path,scope=self.fixture(); obj=json.loads(project_sol.worker_packet(path,files[path],'Use contracts.identifier first',scope,dependency_context=True,files=files)); text=json.dumps(obj['dependency_context']); self.assertIn('from .contracts import identifier',text); self.assertIn('def identifier(s)',text); self.assertNotIn('contracts',obj['dependency_context']['module_bindings'])
    def test_context_bounded_and_deterministic(self):
        files,path,scope=self.fixture(); one=project_sol.worker_packet(path,files[path],'Check EDITABLE',scope,dependency_context=True,files=files); two=project_sol.worker_packet(path,files[path],'Check EDITABLE',scope,dependency_context=True,files=dict(reversed(list(files.items())))); self.assertEqual(one,two); self.assertLessEqual(len(one),12000); self.assertLessEqual(len(json.dumps(json.loads(one)['dependency_context'],ensure_ascii=True,separators=(',',':')).encode()),2200)
    def test_partial_scope_is_not_expanded_for_edit(self):
        files,path,scope=self.fixture(); packet=json.loads(project_sol.worker_packet(path,files[path],'Check EDITABLE',scope,dependency_context=True,files=files)); self.assertEqual(packet['scope'],scope); self.assertNotIn('def before',packet['source']); self.assertNotIn('EDITABLE =',packet['source'])

class DependencyIntegration(unittest.TestCase):
    from test_project_work import ProjectWorkTests
    setUp=ProjectWorkTests.setUp

    def test_consent_and_exact_copy_preserve_dependency_version(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import digest
        from test_project_sol import ProjectSolTests
        (self.repo/'calc.py').write_text('from helpers import FACTOR\n\ndef total(a,b):\n    return a+b\n')
        (self.repo/'helpers.py').write_text('FACTOR = 2\n')
        base,counts=ProjectSolTests.transport(self)
        shown=[];sent=[]
        def send(role,packet):
            sent.append((role,packet));return base(role,packet)
        result=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'multiply in calc.py using FACTOR',function='total',confirm=lambda packets:shown.extend(packets) or 'YES',transport=send,dependency_context=True)
        self.assertEqual(result['status'],'WAITING_APPROVAL')
        self.assertEqual(result['plan']['dependency_context_version'],'v1')
        self.assertEqual(shown,[sent[0][1]])
        self.assertEqual(digest(shown[0]),result['plan']['codex_sol']['cards'][0]['input_sha256'])
        self.assertIn('from helpers import FACTOR',json.dumps(json.loads(shown[0])['dependency_context']))
        self.assertEqual(work.run(self.db,result['id'],result['approval'])['status'],'VERIFIED_COPY')
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())

    def test_declining_scope_never_calls_model(self):
        from ownerchef import project_work as work
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        def send(*args):self.fail('unauthorized model call')
        result=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'modify total',function='total',confirm=lambda _: 'NO',transport=send,dependency_context=True)
        self.assertEqual(result['status'],'CANCELLED')
