"""Offline scheduler stress fixtures using synthetic receipts and exact-byte checks.

No real provider, Node, network or private project is exercised by these tests.
The verifier is an independent synthetic oracle, not a real integration test.
"""
import collections
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from ownerchef import next_mission as mission, codex_sol
from ownerchef.real_document import canonical, digest


class ScaleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / 'project'
        self.root.mkdir()
        (self.root / 'src').mkdir()
        (self.root / 'tests').mkdir()
        self.out = self.root.parent / 'mission'
        self.calls = []
        self.lock = threading.Lock()
        self.active = self.peak = 0
        self.verifications = 0

    def make_plan(self, size):
        # Independent eight-deep chains, each with its own acceptance test.
        tasks, requirements = [], []
        for i in range(size):
            key = f't{i:03d}'
            path = f'src/{key}.ts'
            acceptance_test = f'tests/{key}.test.ts'
            (self.root / path).write_text(f'// {key}\nexport const value = 0;\n')
            (self.root / acceptance_test).write_text(f'// synthetic contract {key}\n')
            requirements.append(dict(id=key, acceptance='Value equals one', tests=[acceptance_test]))
            tasks.append(dict(id=key, requirement=key, path=path, goal='Set value to one',
                              anchor='value = 0', depends_on=[f't{i-1:03d}'] if i % 8 else [], context=[]))
        return dict(goal='Finish every independent chain', requirements=requirements, tasks=tasks)

    def preflight(self, root, required_tests, node=None):
        # Explicit injected synthetic preflight, never production authorization.
        return dict(status='READY', node='fixture', executable='fixture',
                    inventory=sorted(required_tests), project_sha256='fixture',
                    source_sha256='fixture', dependency_sha256='fixture', toolchain_sha256='fixture')

    def receipt(self, packet, answer, started):
        return dict(thread_id=str(uuid.uuid4()), model=codex_sol.MODEL,
                    started_ns=started, ended_ns=max(started+1,time.time_ns()),
                    input_sha256=digest(packet), output_sha256=digest(answer.encode()),
                    stdout_sha256=digest(answer.encode()),
                    usage=dict(input_tokens=100,cached_input_tokens=20,output_tokens=15))

    def model(self, role, packet, *, interrupt=None, fail=None, reject=None):
        p = json.loads(packet)
        k = p['task_id']
        with self.lock:
            self.calls.append((role,k))
            self.active += 1
            self.peak = max(self.peak, self.active)
        started = time.time_ns()
        try:
            time.sleep(.003)
            if role == 'mission_edit':
                if k == interrupt:
                    raise KeyboardInterrupt()
                if k == fail:
                    raise codex_sol.Failure('CODEX_EXIT_FAILURE')
                result = dict(before='value = 0', after='value = 1')
            else:
                result = dict(verdict='FAIL' if k == reject else 'PASS',
                              candidate_sha256=p['candidate_sha256'],
                              quote='value = 1',
                              reason='Synthetic review of the exact constant replacement.')
            answer = canonical(result).decode()
            return answer,self.receipt(packet,answer,started)
        finally:
            with self.lock:
                self.active -= 1

    def verify(self, root, candidate, plan):
        self.verifications += 1
        changes = {}
        for task in plan['tasks']:
            path = task['path']
            original = (root / path).read_bytes()
            self.assertIn(b'value = 0', original)
            updated = (candidate / path).read_bytes()
            self.assertEqual(updated,original.replace(b'value = 0',b'value = 1'))
            changes[path] = digest(updated)
        self.assertEqual({p.relative_to(candidate).as_posix() for p in candidate.rglob('*') if p.is_file()},set(changes))
        tests = {p for r in plan['requirements'] for p in r['tests']}
        return dict(status='PASSED', changes=changes, preflight=self.preflight(root,tests),
                    checks={'types':{'ok':True},'build':{'ok':True},
                            'tests':{'ok':True,'complete':True,'tests':len(tests),'passed':len(tests),
                                     'passed_files':sorted(tests),'failed_files':[], 'assertion_failed_files':[]}})

    def run_m(self, plan, *, model=None, approve=None, jobs=8, budget=512, **kw):
        return mission.run(self.root,self.out,plan,model or self.model,approve or (lambda *_:True),
                           self.verify,jobs=jobs,budget=budget,preflight=self.preflight,**kw)

    def test_128_tasks_exact_completion_and_adaptive_window(self):
        plan=self.make_plan(128)
        row=self.run_m(plan,budget=256)
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual(len(row['completed']),128)
        self.assertEqual(len(row['calls']),256)
        self.assertEqual(len(set(self.calls)),256)
        self.assertEqual(len({c['receipt']['thread_id'] for c in row['calls']}),256)
        self.assertEqual(set(row['requirements'].values()),{'REVIEWED_AND_SUITE_PASSED'})
        self.assertEqual(row['window'],8)
        self.assertGreaterEqual(self.peak,2)
        self.assertLessEqual(self.peak,8)
        self.assertEqual(self.verifications,1)
        self.assertEqual(mission.inspect_status(self.out)['status'],'PASSED')

    def test_64_tasks_independent_failures_only_block_descendants(self):
        plan=self.make_plan(64)
        row=self.run_m(plan,model=lambda r,p:self.model(r,p,fail='t002',reject='t018'))
        self.assertEqual(row['status'],'UNCERTAIN')
        # 2 initial successes in each failing chain; all six other chains finish.
        self.assertEqual(len(row['completed']),52)
        self.assertEqual(row['task_status']['t002'],'UNCERTAIN')
        self.assertEqual(row['task_status']['t018'],'REVIEW_HELD')
        self.assertEqual({k for k,v in row['task_status'].items() if v=='WAITING_DEPENDENCY'},
                         {f't{i:03d}' for i in (*range(3,8),*range(19,24))})
        self.assertEqual(self.verifications,0)
        self.assertEqual(len(set(self.calls)),len(self.calls))
        before=list(self.calls)
        self.assertEqual(self.run_m(plan,resume=True)['status'],'UNCERTAIN')
        self.assertEqual(before,self.calls)

    def test_64_tasks_interrupted_call_fenced_until_explicit_retry(self):
        plan=self.make_plan(64)
        with self.assertRaises(KeyboardInterrupt):
            self.run_m(plan,model=lambda r,p:self.model(r,p,interrupt='t003'),jobs=1)
        prior=list(self.calls)
        row=self.run_m(plan,resume=True,jobs=1)
        self.assertEqual(row['status'],'UNCERTAIN')
        self.assertEqual(row['task_status']['t003'],'UNCERTAIN')
        self.assertEqual(len(row['completed']),59)
        self.assertEqual(self.calls.count(('mission_edit','t003')),1)
        self.assertTrue(set(prior)<=set(self.calls))
        self.assertEqual(self.verifications,0)
        row=self.run_m(plan,resume=True,retry_uncertain='t003',jobs=1)
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual(len(row['completed']),64)
        self.assertEqual(len(row['calls']),129)
        counts=collections.Counter(self.calls)
        self.assertEqual(counts.pop(('mission_edit','t003')),2)
        self.assertEqual(set(counts.values()),{1})
        self.assertEqual(self.verifications,1)

    def test_128_tasks_insufficient_budget_no_dispatch(self):
        plan=self.make_plan(128)
        row=self.run_m(plan,budget=255)
        self.assertEqual(row['status'],'BLOCKED')
        self.assertFalse(row['completed'])
        self.assertFalse(self.calls)
        self.assertEqual(self.verifications,0)

if __name__ == '__main__':
    unittest.main()
