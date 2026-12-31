import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier, Lock
import time
from textwrap import dedent
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_project_work
from test_native_scheduler import BINARY, requires_native


class ProjectSolTests(unittest.TestCase):
    setUp = test_project_work.ProjectWorkTests.setUp

    def plan(self, transport, *, paths=('calc.py', 'label.py'), independent=True, answer='YES'):
        from ownerchef import project_work
        return project_work.parallel_plan(
            self.db, self.repo, self.out, paths, 'multiply in calc.py and update label.py',
            confirm=lambda _: answer, independent=independent, transport=transport,
        )

    def transport(self, *, parallel=False, retry=False, same_review=False, reject=False):
        from ownerchef import codex_sol
        from ownerchef.real_document import digest
        first = str(uuid4())
        counts = []
        barrier = Barrier(2)
        lock = Lock()

        def send(role, packet):
            start = time.monotonic_ns()
            data = json.loads(packet)
            path = data.get('path', 'review')
            with lock:
                counts.append(path)
                nth = counts.count(path)
            if role == 'worker':
                if parallel and nth == 1:
                    barrier.wait(timeout=2)
                before, after = {
                    'calc.py': ('return a+b', 'return a*b'),
                    'label.py': ('"old"', '"new"'),
                }[path]
                if retry and path == 'calc.py' and nth == 1:
                    answer = '{'
                else:
                    answer = json.dumps({'calls': [{'tool': 'project.replace', 'arguments':
                                                   dict(path=path, before=before, after=after)}]})
            else:
                answer = json.dumps({'verdict': 'FAIL' if reject else 'PASS',
                                     'candidate_sha256': data['candidate_sha256']})
            thread = first if path == 'label.py' or (role == 'review' and same_review) else str(uuid4())
            receipt = dict(thread_id=thread, model=codex_sol.MODEL, started_ns=start,
                           ended_ns=time.monotonic_ns(), input_sha256=digest(packet),
                           output_sha256=digest(answer.encode()), stdout_sha256=digest(answer.encode()), usage=dict(input_tokens=7,
                               cached_input_tokens=0, output_tokens=3))
            return answer, receipt

        return send, counts

    def test_concurrent_selective_retry_review_and_exact_approvals(self):
        with patch('ownerchef.native_scheduler._RELEASE', self.root/'missing-native'):
            self._check_parallel_workflow('python-legacy-parallel')

    @requires_native
    def test_native_parallel_selective_retry_review_and_exact_approvals(self):
        self._check_parallel_workflow('rust-stdio-v1')

    @requires_native
    def test_native_selective_retry_stops_after_earlier_card_fails(self):
        from ownerchef.real_document import digest

        send, counts = self.transport(parallel=True)

        def malformed(role, packet):
            _, receipt = send(role, packet)
            receipt['output_sha256'] = digest(b'{')
            return '{', receipt

        result = self.plan(malformed)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['reason'], 'CODEX_MALFORMED_PROPOSAL')
        self.assertEqual(result['plan']['codex_sol']['scheduler_backend'], 'rust-stdio-v1')
        self.assertCountEqual(counts[:2], ['calc.py', 'label.py'])
        self.assertEqual(counts[2:], ['calc.py'])

    @requires_native
    def test_native_worker_exception_blocks_but_preserves_other_receipt(self):
        from concurrent.futures import ALL_COMPLETED, wait
        from ownerchef import native_scheduler as native
        from ownerchef import project_work as work

        send, counts = self.transport(parallel=True)
        def failed(role, packet):
            result = send(role, packet)
            if json.loads(packet).get('path') == 'calc.py':
                raise RuntimeError('worker failed')
            return result

        def completed(calls, *, timeout, return_when):
            return wait(calls, timeout=timeout, return_when=ALL_COMPLETED)

        with patch.object(native, 'wait', completed):
            result = self.plan(failed)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['reason'], 'CODEX_SCHEDULER_WORKER_ERROR')
        self.assertEqual(result['plan']['changes'], [])
        self.assertIsNone(work.status(self.db, result['id'])['approval'])
        proof = result['plan']['codex_sol']
        self.assertEqual(proof['cards'][0]['attempts'], [
            {'reason': 'CODEX_SCHEDULER_WORKER_ERROR', 'receipt': None}])
        self.assertIsNone(proof['cards'][1]['attempts'][0]['reason'])
        self.assertIsNotNone(proof['cards'][1]['attempts'][0]['receipt'])
        self.assertIsNone(proof['review'])
        self.assertNotIn('review', counts)
        self.assertFalse(list(self.out.iterdir()))
        self.assertIn('return a+b', (self.repo/'calc.py').read_text())

    @requires_native
    def test_native_retry_exception_keeps_both_first_attempts_once(self):
        send, counts = self.transport(parallel=True, retry=True)
        def failed(role, packet):
            result = send(role, packet)
            if json.loads(packet).get('path') == 'calc.py' and counts.count('calc.py') == 2:
                raise RuntimeError('retry failed')
            return result

        result = self.plan(failed)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['reason'], 'CODEX_SCHEDULER_WORKER_ERROR')
        self.assertEqual(result['plan']['changes'], [])
        proof = result['plan']['codex_sol']
        calc, label = [card['attempts'] for card in proof['cards']]
        self.assertEqual(len(calc), 2)
        self.assertEqual(len(label), 1)
        self.assertEqual(calc[0]['reason'], 'CODEX_MALFORMED_PROPOSAL')
        self.assertIsNotNone(calc[0]['receipt'])
        self.assertEqual(calc[1], {'reason': 'CODEX_SCHEDULER_WORKER_ERROR', 'receipt': None})
        self.assertIsNone(label[0]['reason'])
        self.assertIsNotNone(label[0]['receipt'])
        self.assertIsNone(proof['review'])
        self.assertNotIn('review', counts)

    def _check_parallel_workflow(self, backend):
        from ownerchef import project_work as work
        transport, counts = self.transport(parallel=True, retry=True)
        plan = self.plan(transport)
        self.assertEqual(plan['status'], 'WAITING_APPROVAL')
        proof = plan['plan']['codex_sol']
        self.assertEqual(proof['scheduler_backend'], backend)
        from ownerchef.console import _show_sol
        lines = []
        _show_sol(type('Board', (), {'line': staticmethod(lines.append)})(), proof)
        self.assertIn(backend, lines[0])
        self.assertGreater(proof['overlap_ns'], 0)
        self.assertEqual(counts.count('calc.py'), 2)
        self.assertEqual(counts.count('label.py'), 1)
        self.assertEqual(counts[-1], 'review')
        self.assertEqual(proof['review']['verdict'], 'PASS')
        self.assertIsNone(plan['test_receipt'])
        work.pause(self.db, plan['id'])
        current = work.resume(self.db, plan['id'])
        with self.assertRaises(ValueError):
            work.run(self.db, plan['id'], plan['approval'])
        copied = work.run(self.db, plan['id'], current['approval'])
        with self.assertRaises(ValueError):
            work.test_run(self.db, plan['id'], current['approval'], trusted=True)
        tested = work.test_run(self.db, plan['id'], copied['test_approval'], trusted=True)
        self.assertEqual(tested['status'], 'TESTS_PASSED')
        self.assertIn('return a+b', (self.repo/'calc.py').read_text())

    def test_decline_conflict_and_dependency_before_transport(self):
        from ownerchef.store import connect
        transport, counts = self.transport()
        self.assertEqual(self.plan(transport, answer='yes')['status'], 'CANCELLED')
        for paths in (('calc.py', 'calc.py'), ('calc.py', 'unknown.py')):
            with self.assertRaises(ValueError):
                self.plan(transport, paths=paths)
        (self.repo/'calc.py').write_text('import label\ndef total(a,b):\n    return a+b\n')
        with self.assertRaisesRegex(ValueError, 'DEPENDEN'):
            self.plan(transport)
        self.assertFalse(counts)
        with connect(self.state) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM project_jobs').fetchone()[0], 0)

    def test_uncertain_scopes_are_sequential(self):
        transport, counts = self.transport()
        plan = self.plan(transport, independent=False)
        self.assertEqual(counts, ['calc.py', 'label.py', 'review'])
        self.assertEqual(plan['plan']['codex_sol']['overlap_ns'], 0)
        self.assertEqual(plan['plan']['codex_sol']['scheduler_backend'], 'python-sequential')

    def test_present_broken_scheduler_never_dispatches(self):
        broken = self.root/'bad-native'
        broken.write_text('not executable')
        transport, counts = self.transport()
        with patch('ownerchef.native_scheduler._RELEASE', broken):
            result = self.plan(transport)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertIn('CODEX_SCHEDULER', result['reason'])
        self.assertEqual(result['plan']['changes'], [])
        self.assertEqual(counts, [])

    def test_old_sealed_receipt_without_scheduler_backend_still_works(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import canonical, digest

        send, _ = self.transport()
        result = self.plan(send, independent=False)
        plan = result['plan']
        del plan['codex_sol']['scheduler_backend']
        raw = canonical(plan)
        with self.db:
            self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                            (raw.decode(), digest(raw), result['id']))
        self.assertEqual(work.run(self.db, result['id'], result['approval'])['status'], 'VERIFIED_COPY')

    def test_refusal_or_reused_reviewer_has_no_usable_proposal(self):
        from ownerchef import project_work as work
        for params in ({'same_review':True}, {'reject':True}):
            transport, _ = self.transport(**params)
            result = self.plan(transport)
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertEqual(result['plan']['changes'], [])
            self.assertIsNone(work.status(self.db, result['id'])['approval'])
        self.assertFalse(list(self.out.iterdir()))

    def test_fail_review_stores_bounded_reason_but_never_rejected_diff(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import digest
        transport, counts = self.transport(reject=True)

        def send(role, packet):
            answer, receipt = transport(role, packet)
            if role == 'review':
                verdict = json.loads(answer)
                verdict['reason_code'] = 'LOGIC_ERROR'
                answer = json.dumps(verdict)
                receipt['output_sha256'] = digest(answer.encode())
            return answer, receipt

        result = self.plan(send, independent=False)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['reason'], 'CODEX_REVIEW_REJECTED')
        proof = result['plan']['codex_sol']['review']
        self.assertEqual(proof['reason_code'], 'LOGIC_ERROR')
        self.assertEqual(proof['verdict'], 'FAIL')
        self.assertEqual(result['plan']['changes'], [])
        self.assertIsNone(work.status(self.db, result['id'])['approval'])
        self.assertFalse(list(self.out.iterdir()))
        self.assertIn('return a+b', (self.repo/'calc.py').read_text())
        self.assertNotIn('return a*b', json.dumps(result))
        self.assertEqual(counts[-1], 'review')

    def test_review_reason_schema_fails_closed(self):
        from ownerchef.real_document import digest
        for code, verdict in [('LOGIC_ERROR', 'PASS'), ('arbitrary private text', 'FAIL'),
                              (None, 'FAIL'), (['LOGIC_ERROR'], 'FAIL')]:
            transport, _ = self.transport(reject=True)

            def send(role, packet):
                answer, receipt = transport(role, packet)
                if role == 'review':
                    raw = json.loads(answer)
                    raw.update(verdict=verdict, reason_code=code)
                    answer = json.dumps(raw)
                    receipt['output_sha256'] = digest(answer.encode())
                return answer, receipt

            result = self.plan(send, independent=False)
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertEqual(result['reason'], 'CODEX_MALFORMED_REVIEW')
            self.assertEqual(result['plan']['changes'], [])
            self.assertIsNone(result['approval'])
            self.assertNotIn('arbitrary private text', json.dumps(result))
        self.assertFalse(list(self.out.iterdir()))

    def test_reviewer_affected_path_must_be_explicitly_selected(self):
        from ownerchef.real_document import digest
        for path in ('calc.py','tests/test_calc.py'):
            transport, _ = self.transport(reject=True)
            def send(role, packet):
                answer, receipt = transport(role, packet)
                if role == 'review':
                    answer = json.dumps(dict(json.loads(answer), reason_code='LOGIC_ERROR', affected_path=path))
                    receipt['output_sha256'] = digest(answer.encode())
                return answer, receipt
            result = self.plan(send, independent=False)
            self.assertEqual(result['status'],'BLOCKED')
            self.assertEqual(result['plan']['changes'],[])
            self.assertIsNone(result['approval'])
            if path=='calc.py':
                self.assertEqual(result['reason'],'CODEX_REVIEW_REJECTED')
                self.assertEqual(result['plan']['codex_sol']['review']['affected_path'],path)
            else:
                self.assertEqual(result['reason'],'CODEX_MALFORMED_REVIEW')
                self.assertNotIn('affected_path',result['plan']['codex_sol']['review'])
        self.assertFalse(list(self.out.iterdir()))

    def test_stale_source_after_consent_never_reaches_worker(self):
        from ownerchef import project_work as work
        send, counts = self.transport()

        def stale(packets):
            self.assertIn(b'return a+b', packets[0])
            (self.repo/'calc.py').write_text('def total(a,b):\n    return a-b\n')
            return 'YES'

        with self.assertRaisesRegex(ValueError, 'STALE_PROJECT_SNAPSHOT'):
            work.parallel_plan(self.db, self.repo, self.out, ['calc.py'], 'multiply',
                               confirm=stale, transport=send)
        self.assertEqual(counts, [])

    def test_unrepaired_and_out_of_scope_proposals_never_merge(self):
        from ownerchef.real_document import digest
        for invalid, attempts in [('{', 2), (json.dumps({'calls': [
                {'tool':'project.replace','arguments':{'path':'other.py','before':'one','after':'two'}},
                ]}), 1)]:
            send, counts = self.transport(parallel=True)

            def invalid_calc(role, packet):
                response, receipt = send(role, packet)
                if json.loads(packet).get('path') == 'calc.py':
                    response = invalid
                    receipt['output_sha256'] = digest(response.encode())
                return response, receipt

            # Only the first pair waits on each other. Retry happens after that pair exits.
            result = self.plan(invalid_calc)
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertEqual(result['plan']['changes'], [])
            self.assertEqual(counts.count('calc.py'), attempts)
            self.assertEqual(counts.count('label.py'), 1)
            self.assertNotIn('review', counts)

    def test_review_binding_checked_even_if_plan_is_resealed(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import canonical, digest
        send, _ = self.transport()
        result = self.plan(send)
        plan = result['plan']
        plan['changes'][0]['after'] = 'return a / b'
        raw = canonical(plan)
        with self.db:
            self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                            (raw.decode(), digest(raw), result['id']))
        with self.assertRaisesRegex(ValueError, 'CODEX_RECEIPT_MISMATCH'):
            work.run(self.db, result['id'], result['approval'])

    def test_sol_repair_uses_failed_copy_and_fresh_approvals(self):
        from ownerchef import project_work as work
        from ownerchef.real_document import digest
        failed = test_project_work.ProjectWorkTests.failed_plan(self)
        send, _ = self.transport()
        model_packets = []

        def repair_send(role, packet):
            model_packets.append(json.loads(packet))
            answer, receipt = send(role, packet)
            if role == 'worker':
                selection = json.loads(answer)
                selection['calls'][0]['arguments']['before'] = 'return a-b'
                answer = json.dumps(selection)
                receipt['output_sha256'] = digest(answer.encode())
            return answer, receipt

        def consent(packets):
            self.assertIn(b'return a-b', packets[0])
            return 'YES'

        with patch('ownerchef.codex_sol.CodexTransport') as cli, patch('ownerchef.model_connections.shutil.which',return_value=sys.executable):
            cli.return_value.side_effect = repair_send
            repair = work.repair_plan(self.db, failed['id'], ['calc.py'], 'fix calc.py', confirm=consent,executable=sys.executable)
        self.assertEqual([set(x) for x in model_packets],
                         [{'path','source','goal'},{'goal','changes','candidate_sha256'}])
        with self.assertRaises(ValueError):
            work.run(self.db, repair['id'], failed['test_approval'])
        copy = work.run(self.db, repair['id'], repair['approval'])
        self.assertEqual(work.test_run(self.db, repair['id'], copy['test_approval'], trusted=True)['status'],
                         'TESTS_PASSED')
        self.assertEqual(work.status(self.db, failed['id'])['status'], 'TESTS_FAILED')

    def test_cli_decline_and_setup_profile_route(self):
        from ownerchef import setup_wizard as setup
        cli = Path(__file__).resolve().parents[1]/'blusil'
        state = self.root/'cli-state'
        result = subprocess.run([str(cli), '--state', str(state), 'project', 'parallel-plan',
                                 str(self.repo), '--output-dir', str(self.out), '--file', 'calc.py',
                                 '--request', 'multiply in calc.py'],
                                input='NO\n', text=True, capture_output=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('CODEX_PROFILE_REQUIRED', result.stderr)
        cfg = dict(schema=setup.SCHEMA, models={role: {'backend': 'disabled'} for role in setup.ROLES},
                   workspace=None, project_policy='approved-copy', network_enabled=False,
                   automatic_api_fallback=False)
        cfg['models']['code'] = dict(backend='codex-cli', executable='/example/codex', status='pending-adapter')
        setup.save_settings(state, cfg)
        self.assertIsNone(setup.codex_sol_for(state))
        cfg['models']['code'] = dict(backend='codex-sol', executable='/example/codex')
        setup.save_settings(state, cfg)
        self.assertEqual(setup.codex_sol_for(state), '/example/codex')
        wizard_state = self.root/'wizard-state'
        answers = iter(['', '', '0', 's', 'c', 'l', '', '1', 'YES'])
        wizard = setup.run_wizard(wizard_state, ask=lambda _: next(answers), say=lambda _: None,
                                  legacy={}, which=lambda _: '/example/codex', interactive=False)
        self.assertEqual(wizard['status'], 'SAVED')
        self.assertEqual(setup.codex_sol_for(wizard_state), '/example/codex')
        self.assertEqual(wizard['settings']['models']['document']['status'], 'pending-adapter')
        self.assertFalse(wizard['settings']['network_enabled'])
        from ownerchef import console

        class Board:
            def line(self, *_):
                pass

            def _read_prompt(self, _):
                return 'YES'

        with patch('ownerchef.project_work.parallel_plan', return_value={'status': 'CANCELLED'}) as plan:
            console.project_goal(Board(), state, self.repo, self.out, 'multiply in calc.py')
        self.assertEqual(plan.call_args.kwargs['executable'], '/example/codex')
        self.assertEqual(plan.call_args.args[3], ['calc.py'])


class CodexTransportTests(unittest.TestCase):
    def test_auth_requires_chatgpt_not_api_key(self):
        from ownerchef import codex_sol
        with patch('ownerchef.codex_sol._process', return_value=(0, b'', b'Logged in using an API key\n')) as run:
            with self.assertRaisesRegex(ValueError, 'CHATGPT'):
                codex_sol.CodexTransport(Path(sys.executable)).authenticate()
        self.assertEqual(run.call_args.args[0][-2:], ['login', 'status'])
        for key in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'CODEX_HOME', 'NODE_OPTIONS'):
            self.assertNotIn(key, run.call_args.kwargs['env'])

    def test_exact_jsonl_and_reject_tools_and_truncation(self):
        from ownerchef import codex_sol
        events = [
            {'type':'thread.started','thread_id':str(uuid4())},
            {'type':'turn.started'},
            {'type':'item.completed','item':{'id':'item_0','type':'agent_message','text':'{}'}},
            {'type':'turn.completed','usage':{'input_tokens':1,'cached_input_tokens':0,'output_tokens':1}},
        ]
        for rows in (events, events[:-1], [events[0], *events],
                     [*events[:2], {'type':'item.started','item':{'type':'command_execution'}}, *events[2:]],
                     [*events, {'type':'unexpected'}]):
            stream = codex_sol.EventStream()
            if rows is events:
                stream.feed(b''.join(json.dumps(e).encode()+b'\n' for e in rows))
                self.assertEqual(stream.finish(), '{}')
            else:
                with self.assertRaises(ValueError):
                    stream.feed(b''.join(json.dumps(e).encode()+b'\n' for e in rows))
                    stream.finish()
        for bad in (b'{"type"', b'{"type":"turn.started","type":"thread.started"}\n'):
            with self.assertRaises(ValueError):
                stream = codex_sol.EventStream()
                stream.feed(bad)
                stream.finish()

    def test_process_timeout_and_output_cap(self):
        from ownerchef import codex_sol
        for code, reason in [('import time; time.sleep(10)', 'TIMEOUT'),
                             ('print("A"*100000)', 'OUTPUT_LIMIT')]:
            with self.assertRaisesRegex(ValueError, reason):
                codex_sol._process([sys.executable, '-I', '-c', code], cwd='/tmp', env={},
                                   timeout=0.25, limit=1024)


class SolCliWorkflowTests(unittest.TestCase):
    setUp = test_project_work.ProjectWorkTests.setUp

    def test_cli_with_local_jsonl_fixture_through_copy_and_tests(self):
        from ownerchef.codex_sol import DISABLED
        cli = Path(__file__).resolve().parents[1]/'blusil'
        executable = self.root/'codex'
        log = self.root/'invocations'
        executable.write_text(f'#!{sys.executable}\n' + dedent(f"""
            import json
            import os
            from pathlib import Path
            import sys
            import time
            from uuid import uuid4

            args = sys.argv[1:]
            assert not ({{'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'CODEX_HOME', 'NODE_OPTIONS'}} & os.environ.keys())
            assert not list(Path.cwd().iterdir())
            if args[-2:] == ['login', 'status']:
                print('Logged in using ChatGPT', file=sys.stderr)
            elif args[-2:] == ['features', 'list']:
                for flag in {DISABLED!r}:
                    print(flag, 'stable false')
            else:
                assert args[args.index('--model')+1] == 'gpt-6.2-sol'
                assert args[args.index('--sandbox')+1] == 'read-only'
                assert args[args.index('-a')+1] == 'never'
                assert all(flag in args for flag in ('--ephemeral', '--no-subagents', '--ignore-user-config', '--json'))
                data = json.loads(sys.stdin.read().split('\\n\\n', 1)[1])
                with open({str(log)!r}, 'a') as stream:
                    stream.write(str(Path.cwd())+'\\n')
                if 'candidate_sha256' in data:
                    assert set(data) == {{'goal', 'changes', 'candidate_sha256'}}
                    result = {{'verdict':'PASS', 'candidate_sha256':data['candidate_sha256']}}
                else:
                    assert set(data) == {{'goal', 'path', 'source'}}
                    time.sleep(0.1)
                    before, after = {{
                        'calc.py': ('return a+b', 'return a*b'),
                        'label.py': ('"old"', '"new"'),
                    }}[data['path']]
                    assert before in data['source']
                    result = {{'calls':[{{'tool':'project.replace','arguments':
                                         dict(path=data['path'], before=before, after=after)}}]}}
                events = [
                    {{'type':'thread.started','thread_id':str(uuid4())}},
                    {{'type':'turn.started'}},
                    {{'type':'item.completed','item':{{'id':'item_0','type':'agent_message','text':json.dumps(result)}}}},
                    {{'type':'turn.completed','usage':{{'input_tokens':5,'cached_input_tokens':0,'output_tokens':1}}}},
                ]
                for row in events:
                    print(json.dumps(row), flush=True)
            """))
        executable.chmod(0o700)
        env = os.environ | {'PATH': f"{self.root}:{os.environ['PATH']}", 'HOME': str(self.root),
                            'OPENAI_API_KEY': 'must-not-pass', 'OPENAI_BASE_URL': 'must-not-pass',
                            'CODEX_HOME': 'must-not-pass', 'NODE_OPTIONS': 'must-not-pass'}
        state = self.root/'cli-state'
        from ownerchef import setup_wizard as setup
        setup.save_settings(state,dict(schema=setup.SCHEMA,
            models={r:{'backend':'disabled'} for r in setup.ROLES}|{'code':{'backend':'codex-sol','executable':str(executable),'model':'gpt-6.2-sol'}},
            workspace=None,project_policy='approved-copy',network_enabled=False,automatic_api_fallback=False))

        def invoke(*args, answer='', code=0):
            result = subprocess.run([str(cli), '--state', str(state), 'project', *map(str,args)],
                                    input=answer, env=env, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stdout if code == 0 else result.stderr)

        plan = invoke('parallel-plan', self.repo, '--output-dir', self.out, '--file', 'calc.py',
                      '--file', 'label.py', '--request', 'Multiply in calc.py and update label.py',
                      '--independent', answer='YES\n')
        self.assertEqual(plan['status'], 'WAITING_APPROVAL')
        self.assertEqual(plan['plan']['codex_sol']['scheduler_backend'],
                         'rust-stdio-v1' if BINARY.is_file() else 'python-legacy-parallel')
        self.assertGreater(plan['plan']['codex_sol']['accepted_overlap_ns'], 0)
        directories = log.read_text().splitlines()
        self.assertEqual(len(directories), 3)
        self.assertEqual(len(set(directories)), 3)
        self.assertTrue(all(not Path(path).exists() for path in directories))
        invoke('edit-run', plan['id'], '--approval','YES', code=2)
        copy = invoke('edit-run', plan['id'], '--approval', plan['approval'])
        self.assertEqual(copy['status'], 'VERIFIED_COPY')
        self.assertIsNone(copy['test_receipt'])
        tested = invoke('test-run', plan['id'], '--approval', copy['test_approval'], '--trust-project-code')
        self.assertEqual(tested['status'], 'TESTS_PASSED')
        self.assertEqual(tested['test_receipt']['reported_tests'], 1)
        self.assertEqual(invoke('edit-status',plan['id'])['plan']['codex_sol'], plan['plan']['codex_sol'])
        self.assertEqual(log.read_text().splitlines(), directories)
