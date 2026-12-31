"""End-to-end function selection in tracked Python sources."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

import test_project_sol
import test_project_work
from ownerchef import project_cake, project_doma, project_work as work


class FunctionEdits(unittest.TestCase):
    setUp = test_project_work.ProjectWorkTests.setUp
    transport = test_project_sol.ProjectSolTests.transport

    def fixture(self, size=8000):
        self.file = self.repo/'calc.py'
        self.original = (('# 다른 함수는 보존\n' * (size//10)) +
                         'class Other:\n    def total(self,a,b):\n        return a+b\n\n'
                         'class Bill:\n    async def total(self,a,b):\n        return a+b\n'
                         'def unrelated():\n    return 33\n').replace('\n','\r\n').encode()
        self.file.write_bytes(self.original)

    def create(self, before='return a+b', after='return a*b', **kwargs):
        def infer(raw):
            self.packet = json.loads(raw)
            return json.dumps({'calls':[{'tool':'project.replace','arguments':{
                'path':'calc.py','before':before,'after':after}}]})
        return work.create(self.db,self.repo,self.out,['calc.py'],'fix calc.py Bill.total',
                           infer=infer,**kwargs)

    def copy(self, job):
        result=work.run(self.db,job['id'],job['approval'])
        self.assertEqual(result['status'],'VERIFIED_COPY',result.get('reason'))
        return Path(result['receipt']['artifact'])/'calc.py'

    def test_local_only_selected_method_and_exact_bytes(self):
        self.fixture(140000)
        job=self.create()
        self.assertNotIn('Other',str(self.packet))
        self.assertNotIn('unrelated',str(self.packet))
        self.assertIn('return a+b',str(self.packet))
        self.assertLessEqual(job['plan']['model_input_bytes'],8000)
        self.assertEqual(job['plan']['changes'][0]['scope']['name'],'Bill.total')
        self.assertEqual(self.copy(job).read_bytes(),self.original.replace(
            b'async def total(self,a,b):\r\n        return a+b',
            b'async def total(self,a,b):\r\n        return a*b'))
        self.assertEqual(self.file.read_bytes(),self.original)
        self.assertEqual(work.status(self.db,job['id'])['status'],'VERIFIED_COPY')

    def test_sol_worker_review_and_replay_are_bound_to_method(self):
        self.fixture()
        send,_=self.transport()
        observed=[]
        def transport(role,packet):
            observed.append((role,json.loads(packet)))
            return send(role,packet)
        job=work.parallel_plan(self.db,self.repo,self.out,['calc.py'],'calc.py Bill.total 수정',
                               confirm=lambda _: 'YES',transport=transport)
        self.assertEqual(job['status'],'WAITING_APPROVAL')
        self.assertEqual([r for r,_ in observed],['worker','review'])
        self.assertNotIn('Other',observed[0][1]['source'])
        self.assertIn('async def total',observed[0][1]['source'])
        self.assertEqual(observed[1][1]['changes'][0]['scope']['name'],'Bill.total')
        self.assertEqual(self.copy(job).read_bytes().count(b'return a*b'),1)

    def test_sol_planner_resolves_or_clarifies_before_consent(self):
        self.fixture()
        for request in ('calc.py total 수정','calc.py 수정','calc.py Missing.total 수정'):
            with self.subTest(request=request):
                result=project_doma.propose_sol(self.repo,request)
                self.assertEqual(result['status'],'CLARIFY')
                self.assertFalse(result['execution_authority'])
        result=project_doma.propose_sol(self.repo,'calc.py Bill.total 수정')
        self.assertEqual(result['cards'][0]['scope']['name'],'Bill.total')

    def test_no_outside_or_dedented_code_even_if_syntax_valid(self):
        self.fixture()
        with self.assertRaises(ValueError):
            self.create('return 33','return 34')
        with self.assertRaises(ValueError):
            self.create(after='return a*b\n\nGLOBAL = 1')

    def test_stale_change_outside_function_still_blocks(self):
        self.fixture()
        job=self.create()
        self.file.write_bytes(self.original+b'# changed\n')
        self.assertEqual(work.run(self.db,job['id'],job['approval'])['status'],'BLOCKED')
        self.assertEqual(list(self.out.iterdir()),[])

    def test_long_function_requires_anchor_and_limits_replacement(self):
        self.fixture()
        self.file.write_text('def total(a,b):\n    hidden = 72\n'+'    # padding\n'*600+'    return a+b\n')
        with self.assertRaisesRegex(ValueError,'@'):
            self.create(function='total')
        with self.assertRaises(ValueError):
            self.create('hidden = 72','hidden = 11',function='total@603')
        job=self.create(function='total@603')
        self.assertNotIn('hidden',str(self.packet))
        self.assertIn('return a*b',self.copy(job).read_text())
        with self.assertRaises(ValueError):
            self.create(function='total@900')

    def test_duplicate_within_function_and_unknown_names_do_not_fallback(self):
        self.fixture()
        self.file.write_text('def calc(a,b):\n    if a: return a+b\n    return a+b\n')
        with self.assertRaises(ValueError):
            self.create(function='calc')
        with self.assertRaises(ValueError):
            self.create('if a:', 'if b:',function='missing')

    def test_function_is_retained_during_repair(self):
        self.fixture()
        job=self.create(after='return a-b')
        result=work.run(self.db,job['id'],job['approval'])
        failed=work.test_run(self.db,job['id'],result['test_approval'],trusted=True)
        self.assertEqual(failed['status'],'TESTS_FAILED')
        def infer(raw):
            return json.dumps({'calls':[{'tool':'project.replace','arguments':{
                'path':'calc.py','before':'return 33','after':'return 8'}}]})
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,job['id'],['calc.py'],'change unrelated',infer=infer)

    def test_offline_cli_end_to_end_and_no_approval_on_ambiguous_input(self):
        self.fixture()
        cmd=[sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'blusil'),
             '--state',str(self.root/'second'),'project']
        args=['edit-plan',str(self.repo),'--output-dir',str(self.out),'--file','calc.py',
              '--request','fix calculation','--before','return a+b','--after','return a*b','--function']
        def invoke(*args,code=0):
            r=subprocess.run(cmd+list(args),text=True,capture_output=True,timeout=15)
            self.assertEqual(r.returncode,code,r.stderr)
            return json.loads(r.stdout) if not code else r.stderr
        self.assertIn('AMBIGUOUS',invoke(*args,'total',code=2))
        plan=invoke(*args,'Bill.total')
        self.assertEqual(plan['status'],'WAITING_APPROVAL')
        self.assertFalse(list(self.out.iterdir()))
        copied=invoke('edit-run',plan['id'],'--approval',plan['approval'])
        self.assertEqual(copied['status'],'VERIFIED_COPY')
        self.assertEqual(self.file.read_bytes(),self.original)

    def test_python_file_size_bound_remains_enforced(self):
        self.fixture()
        self.file.write_bytes(b'#'+b'x'*(1024*1024))
        self.assertNotIn('calc.py',project_cake.load_project(self.repo).files)

    def test_korean_request_attached_particle_selects_method(self):
        self.fixture()
        result=project_doma.propose_sol(self.repo,'calc.py에서 Bill.total을 수정해 줘')
        self.assertEqual(result['status'],'PROPOSED')
        self.assertEqual(result['cards'][0]['scope']['name'],'Bill.total')

    def test_scoped_method_when_file_fits_and_header_is_decorated(self):
        self.fixture(0)
        self.file.write_bytes(self.original.replace(b'    async def',b'    @staticmethod\r\n    async def'))
        original=self.file.read_bytes()
        job=self.create(function='Bill.total')
        self.assertNotIn('@staticmethod',str(self.packet))
        self.assertEqual(self.copy(job).read_bytes(),original.replace(
            b'async def total(self,a,b):\r\n        return a+b',
            b'async def total(self,a,b):\r\n        return a*b'))

    def test_rejected_scope_before_model_for_ambiguous_local_large_file(self):
        self.fixture()
        with self.assertRaisesRegex(ValueError,'FUNCTION_AMBIGUOUS'):
            work.create(self.db,self.repo,self.out,['calc.py'],'total 수정',
                        infer=lambda _: self.fail('model called for ambiguous request'))


    def pair_fixture(self):
        """Both files name both functions: goal-only inference is ambiguous."""
        padding = '# outside-window\n' * 300
        (self.repo/'calc.py').write_text(padding + 'def total(a,b):\n    return a+b\n\ndef label_text():\n    return "calc-unselected"\n')
        (self.repo/'label.py').write_text(padding + 'def total(a,b):\n    return "label-unselected"\n\ndef label_text():\n    return "old"\n')
        return {name:(self.repo/name).read_bytes() for name in ('calc.py','label.py')}

    def test_sol_cli_two_exact_functions_consent_preview_cancel(self):
        self.pair_fixture()
        cli = Path(__file__).resolve().parents[1]/'blusil'
        from ownerchef import setup_wizard as setup
        import os
        exe=self.root/'codex';exe.write_text('#!/bin/sh\nexit 99\n');exe.chmod(0o700)
        setup.save_settings(self.root/'cli',dict(schema=setup.SCHEMA,models={r:{'backend':'disabled'} for r in setup.ROLES}|{'code':{'backend':'codex-sol','executable':str(exe),'model':'gpt-6.2-sol'}},workspace=None,project_policy='approved-copy',network_enabled=False,automatic_api_fallback=False))
        proc = subprocess.run([sys.executable, '-B', str(cli), '--state', str(self.root/'cli'),
            'project', 'parallel-plan', str(self.repo), '--output-dir', str(self.out),
            '--file', 'calc.py', '--file', 'label.py', '--request', 'change total and label_text',
            '--file-function', 'calc.py=total', '--file-function', 'label.py=label_text'],
            input='NO\n', text=True, capture_output=True, timeout=15,env=os.environ|{'PATH':str(self.root)+os.pathsep+os.environ['PATH']})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)['status'], 'CANCELLED')
        self.assertIn('return a+b', proc.stderr)
        self.assertIn(r'return \"old\"', proc.stderr)
        self.assertNotIn('outside-window', proc.stderr)
        self.assertNotIn('calc-unselected', proc.stderr)
        self.assertNotIn('label-unselected', proc.stderr)
        self.assertFalse(list(self.out.iterdir()))

    def test_sol_two_exact_function_scopes_have_independent_review_and_copy(self):
        original = self.pair_fixture()
        send, _ = self.transport()
        observed = []
        consented = []
        def transport(role, packet):
            observed.append(packet)
            return send(role, packet)
        def consent(packets):
            consented.extend(packets)
            return 'YES'
        paths = ['calc.py', 'label.py']
        request = 'change total and label_text'
        with self.assertRaisesRegex(ValueError, 'FUNCTION_AMBIGUOUS'):
            work.parallel_plan(self.db, self.repo, self.out, paths, request,
                               confirm=lambda _: self.fail('ambiguous consent'), transport=transport)
        job = work.parallel_plan(self.db, self.repo, self.out, paths, request,
                                 confirm=consent, transport=transport,
                                 file_functions=['label.py=label_text', 'calc.py=total'])
        self.assertEqual(job['status'], 'WAITING_APPROVAL')
        self.assertEqual(consented, observed[:2])
        self.assertEqual([json.loads(x)['scope']['name'] for x in consented], ['total', 'label_text'])
        self.assertNotIn(b'outside-window', b''.join(observed))
        self.assertNotIn(b'calc-unselected', b''.join(observed))
        self.assertNotIn(b'label-unselected', b''.join(observed))
        self.assertEqual([c['scope']['name'] for c in json.loads(observed[-1])['changes']], ['total','label_text'])
        self.assertFalse(list(self.out.iterdir()))
        self.assertFalse(job['execution_authority'])
        copied = self.copy(job)
        self.assertEqual(copied.read_bytes(), original['calc.py'].replace(b'return a+b', b'return a*b'))
        self.assertEqual((copied.parent/'label.py').read_bytes(), original['label.py'].replace(b'"old"', b'"new"'))
        self.assertEqual({p:(self.repo/p).read_bytes() for p in paths}, original)

    def test_sol_invalid_explicit_file_functions_block_before_consent(self):
        self.pair_fixture()
        paths = ['calc.py', 'label.py']
        for options in (
            {'file_functions':['calc.py=total']},
            {'file_functions':['calc.py=total','calc.py=label_text']},
            {'file_functions':['calc.py=total','other.py=label_text']},
            {'file_functions':['calc.py','label.py=label_text']},
            {'file_functions':['calc.py=','label.py=label_text']},
            {'file_functions':['calc.py=missing','label.py=label_text']},
            {'file_functions':['calc.py=total','label.py=label_text'], 'function':'total'},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                work.parallel_plan(self.db, self.repo, self.out, paths, 'change functions',
                    confirm=lambda _: self.fail('invalid consent'),
                    transport=lambda *_: self.fail('invalid transport'), **options)
        self.assertFalse(list(self.out.iterdir()))

    def test_sol_explicit_scopes_do_not_allow_dependency_or_unauthorized_transfer(self):
        self.pair_fixture()
        options = dict(file_functions=['calc.py=total','label.py=label_text'],
                       transport=lambda *_: self.fail('unexpected transport'))
        paths = ['calc.py', 'label.py']
        cancelled = work.parallel_plan(self.db, self.repo, self.out, paths, 'change functions',
                                       confirm=lambda _: 'NO', **options)
        self.assertEqual(cancelled['status'], 'CANCELLED')
        label = self.repo/'label.py'
        label.write_bytes(b'import calc\n'+label.read_bytes())
        with self.assertRaisesRegex(ValueError, 'CODEX_DEPENDENCY_DEFERRED'):
            work.parallel_plan(self.db, self.repo, self.out, paths, 'change functions',
                              confirm=lambda _: self.fail('dependency consent'), **options)
        self.assertFalse(list(self.out.iterdir()))


    def test_sol_explicit_function_scope_denies_worker_edit_outside_window(self):
        from ownerchef.real_document import digest
        original = self.pair_fixture()
        send, counts = self.transport()
        def transport(role, packet):
            answer, receipt = send(role, packet)
            if role == 'worker' and json.loads(packet)['path'] == 'calc.py':
                parsed = json.loads(answer)
                parsed['calls'][0]['arguments']['before'] = 'return "calc-unselected"'
                parsed['calls'][0]['arguments']['after'] = 'return "changed"'
                answer = json.dumps(parsed)
                receipt['output_sha256'] = digest(answer.encode())
            return answer, receipt
        job = work.parallel_plan(self.db,self.repo,self.out,['calc.py','label.py'], 'change functions',
            confirm=lambda _: 'YES', transport=transport,
            file_functions=['calc.py=total','label.py=label_text'])
        self.assertEqual(job['status'], 'BLOCKED')
        self.assertEqual(job['reason'], 'CODEX_INVALID_REPLACEMENT')
        self.assertIsNone(job['approval'])
        self.assertNotIn('review', counts)
        self.assertFalse(list(self.out.iterdir()))
        self.assertEqual({p:(self.repo/p).read_bytes() for p in original}, original)
