import json, threading, time, unittest, uuid
from pathlib import Path
import test_next_mission as base
from ownerchef import next_mission as m, codex_sol
from ownerchef.real_document import canonical,digest

def synthetic_receipt(packet,answer):
    return dict(thread_id=str(uuid.uuid4()),model=codex_sol.MODEL,started_ns=1,ended_ns=2,input_sha256=digest(packet),output_sha256=digest(answer.encode()),stdout_sha256='0'*64,usage={'input_tokens':1,'cached_input_tokens':0,'output_tokens':1})

class SchedulerTests(unittest.TestCase):
    setUp=base.MissionTests.setUp
    put=base.MissionTests.put
    plan=base.MissionTests.plan
    model=base.MissionTests.model
    approve=base.MissionTests.approve
    verify=base.MissionTests.verify
    preflight=base.MissionTests.preflight
    receipt=base.MissionTests.receipt
    run_m=base.MissionTests.run_m
    def test_uncertain_task_does_not_block_independent_work(self):
        plan=self.plan(3);plan['tasks'][1]['depends_on']=[]
        plan['tasks'][2]['depends_on']=['t1']
        def fail(role,packet):
            if json.loads(packet)['task_id']=='t0':raise codex_sol.Failure('CODEX_EXIT_FAILURE')
            return self.model(role,packet)
        row=self.run_m(plan,model=fail)
        self.assertEqual(row['status'],'UNCERTAIN')
        self.assertEqual(set(row['completed']),{'t1','t2'})
        self.assertEqual(row['task_status']['t0'],'UNCERTAIN')
        count=len(self.calls);row=self.run_m(plan,True)
        self.assertEqual(len(self.calls),count)
    def test_ready_dependency_runs_before_unrelated_slow_worker(self):
        plan=self.plan(3);plan['tasks'][1]['depends_on']=[];plan['tasks'][2]['depends_on']=['t0']
        started=threading.Event();slow_release=threading.Event();slow_returned=threading.Event();tail_started=[]
        def model(role,packet):
            k=json.loads(packet)['task_id']
            if role=='mission_edit' and k=='t1':
                started.set()
                slow_release.wait(2);slow_returned.set()
            if role=='mission_edit' and k=='t2':
                tail_started.append(not slow_returned.is_set());slow_release.set()
            return self.model(role,packet)
        row=self.run_m(plan,model=model)
        self.assertTrue(started.is_set())
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual(tail_started,[True])
    def test_denied_review_resumes_without_repeating_proposal(self):
        plan=self.plan(2);plan['tasks'][1]['depends_on']=[]
        self.approve=lambda role,p: role!='mission_review'
        row=self.run_m(plan);self.assertEqual(row['status'],'PAUSED')
        prior=list(self.calls);self.approve=lambda *a:True
        row=self.run_m(plan,True);self.assertEqual(row['status'],'PASSED')
        for k in ('t0','t1'):
            self.assertEqual(self.calls.count(('mission_edit',k)),1)
    def test_quota_stops_new_dispatches_and_preserves_state(self):
        plan=self.plan(4)
        for t in plan['tasks']:t['depends_on']=[]
        def model(role,packet):
            if json.loads(packet)['task_id']=='t0':
                fail=codex_sol.Failure('CODEX_EXIT_FAILURE')
                fail.failure_kind='PROVIDER_QUOTA'
                raise fail
            return self.model(role,packet)
        row=self.run_m(plan,model=model)
        self.assertEqual(row['status'],'PAUSED')
        self.assertEqual(row['task_status']['t0'],'UNCERTAIN')
        self.assertNotIn(('mission_edit','t3'),self.calls)
        self.assertLessEqual(row['window'],2)
    def test_review_rejection_not_repeated_unchanged(self):
        plan=self.plan(1)
        hashes=[]
        def model(role,packet):
            p=json.loads(packet)
            if role=='mission_review':
                hashes.append(p['candidate_sha256'])
                result=dict(verdict='FAIL',candidate_sha256=p['candidate_sha256'],reason='The replacement does not satisfy the specific contract.',quote=p['edit']['after'])
                answer=canonical(result).decode()
                return answer,synthetic_receipt(packet,answer)
            return self.model(role,packet)
        row=self.run_m(plan,model=model)
        self.assertEqual(row['status'],'BLOCKED')
        self.assertEqual(len(hashes),1)
        row=self.run_m(plan,True,model=model)
        self.assertEqual(len(hashes),1)
    def test_grounded_review_repair_only_once_new_hash(self):
        plan=self.plan(1);count=0;reviewed=[]
        def model(role,packet):
            nonlocal count
            p=json.loads(packet);count+=1
            if role=='mission_edit':
                result=dict(before='value = 0',after='value = 2' if count==1 else 'value = 1')
            elif count==2:
                reviewed.append(p['candidate_sha256'])
                result=dict(verdict='FAIL',candidate_sha256=p['candidate_sha256'],quote='value = 2',reason='The expected value is one, not two.')
            else:
                reviewed.append(p['candidate_sha256'])
                result=dict(verdict='PASS',candidate_sha256=p['candidate_sha256'],quote='value = 1',reason='The expected value is now one.')
            a=canonical(result).decode()
            return a,synthetic_receipt(packet,a)
        row=m.run(self.root,self.out,plan,model,self.approve,self.verify,budget=40,jobs=3,review_repair=True,preflight=self.preflight)
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual(count,4)
        self.assertEqual(len(set(reviewed)),2)
    def test_discovery_recommends_import_dependency_and_never_claims_complete(self):
        self.put('src/components/login.tsx','import {authenticate} from "../lib/auth";\nexport const login = authenticate;')
        self.put('src/lib/auth.ts','export function authenticate(){ return 1 }')
        self.put('src/styles/theme.css','body {color:black}')
        specification=dict(goal='Login',requirements=[dict(id='login',acceptance='login authenticate',tests=['tests/login.test.ts'],depends_on=[])])
        report=m.discover(self.root,specification)
        self.assertEqual(report['status'],'SCOPE_REVIEW_REQUIRED')
        self.assertIn('src/components/login.tsx',report['suggested_spec']['requirements'][0]['paths'])
        self.assertIn('src/lib/auth.ts',report['suggested_spec']['requirements'][0]['paths'])
        self.assertNotIn('src/styles/theme.css',report['suggested_spec']['requirements'][0]['paths'])
    def test_pass_without_quote_is_held(self):
        plan=self.plan(1)
        def model(role,packet):
            if role=='mission_edit': return self.model(role,packet)
            p=json.loads(packet);a=canonical(dict(verdict='PASS',candidate_sha256=p['candidate_sha256'],reason='A confident assertion without code evidence.')).decode()
            return a,synthetic_receipt(packet,a)
        row=self.run_m(plan,model=model);self.assertEqual(row['status'],'BLOCKED')
    def test_initial_budget_shortage_stops_before_calls(self):
        plan=self.plan(3)
        row=m.run(self.root,self.out,plan,self.model,self.approve,self.verify,budget=4,jobs=3,preflight=self.preflight)
        self.assertEqual(row['status'],'BLOCKED')
        self.assertEqual(len(self.calls),0)
    def test_status_reports_held_and_dependent_without_source(self):
        plan=self.plan(2)
        def fail(role,packet):raise codex_sol.Failure('CODEX_EXIT_FAILURE')
        self.run_m(plan,model=fail)
        view=m.inspect_status(self.out)
        self.assertEqual(view['counts']['UNCERTAIN'],1)
        self.assertEqual(view['counts']['WAITING_DEPENDENCY'],1)
        self.assertNotIn('proposals',view)
        self.assertNotIn('base',view)
    def test_uncertain_retry_requires_explicit_task_and_new_approval(self):
        plan=self.plan(1)
        def fail(role,packet):raise codex_sol.Failure('CODEX_EXIT_FAILURE')
        self.assertEqual(self.run_m(plan,model=fail)['status'],'UNCERTAIN')
        self.assertEqual(self.run_m(plan,True)['status'],'UNCERTAIN')
        self.assertFalse(self.calls)
        result=m.run(self.root,self.out,plan,self.model,self.approve,self.verify,budget=40,jobs=3,resume=True,retry_uncertain='t0',preflight=self.preflight)
        self.assertEqual(result['status'],'PASSED')
        self.assertEqual(len(result['calls']),3)
        self.assertEqual(result['calls'][0]['error'],'CODEX_EXIT_FAILURE')
        self.assertEqual(result['uncertain_retries'],['t0'])
    def test_quota_arrives_while_next_approval_is_open(self):
        plan=self.plan(2)
        plan['tasks'][1]['depends_on']=[]
        second_approval=threading.Event();first_returning=threading.Event()
        sent=[]
        def model(role,packet):
            k=json.loads(packet)['task_id'];sent.append(k)
            if k=='t0':
                self.assertTrue(second_approval.wait(2))
                fail=codex_sol.Failure('CODEX_EXIT_FAILURE');fail.failure_kind='PROVIDER_QUOTA'
                first_returning.set()
                raise fail
            return self.model(role,packet)
        def approval(role,packet):
            if json.loads(packet)['task_id']=='t1':
                second_approval.set()
                self.assertTrue(first_returning.wait(2));time.sleep(.05)
            return True
        self.approve=approval
        row=self.run_m(plan,model=model)
        self.assertEqual(row['status'],'PAUSED')
        self.assertEqual(sent,['t0'])
    def test_malformed_provider_receipt_is_never_accepted(self):
        plan=self.plan(1)
        def model(role,packet):
            answer,receipt=self.model(role,packet)
            receipt['usage']={'input_tokens':-1}
            return answer,receipt
        row=self.run_m(plan,model=model)
        self.assertEqual(row['status'],'UNCERTAIN')
        self.assertFalse(row['completed'])
    def test_error_signal_does_not_prove_unsent(self):
        self.assertEqual(codex_sol.failure_kind('CODEX_EXIT_FAILURE',b'You have hit your usage limit'),'PROVIDER_QUOTA')
        self.assertEqual(codex_sol.failure_kind('CODEX_TIMEOUT',b''),'TIMEOUT')
        self.assertEqual(codex_sol.failure_kind('CODEX_EXIT_FAILURE',b'unknown'),'UNKNOWN')
