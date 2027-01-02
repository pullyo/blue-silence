import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from ownerchef import next_mission as m
from ownerchef.real_document import canonical, digest

class MissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()/'project'
        self.root.mkdir()
        self.out=self.root.parent/'mission'
        self.calls=[]
        self.allow=True
    def put(self,path,data):
        p=self.root/path
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(data)
    def plan(self,n=10):
        tasks=[]
        for i in range(n):
            path=f'src/f{i}.ts'
            self.put(path,'export const value = 0;\n')
            tasks.append(dict(id=f't{i}',requirement=f'r{i}',path=path,goal='Return one',anchor='value = 0',depends_on=[f't{i-1}'] if i else [],context=[]))
        return dict(goal='Complete every requirement',requirements=[dict(id=f'r{i}',acceptance='Value equals one',tests=['tests/acceptance.test.ts']) for i in range(n)],tasks=tasks)
    def preflight(self,root,required_tests,node=None):
        return dict(status='READY',inventory=sorted(required_tests),source_sha256='fixture')
    def receipt(self,packet,answer,thread=None):
        return dict(thread_id=str(uuid.uuid4()),model=m.codex_sol.MODEL,input_sha256=digest(packet),output_sha256=digest(answer.encode()),stdout_sha256=digest(answer.encode()),started_ns=1,ended_ns=2,usage=dict(input_tokens=1,output_tokens=1,cached_input_tokens=0))
    def model(self,role,packet):
        p=json.loads(packet)
        self.calls.append((role,p['task_id']))
        if role=='mission_edit':
            result=dict(before='value = 0',after='value = 1')
        else:
            result=dict(verdict='PASS',candidate_sha256=p['candidate_sha256'],quote=p['edit']['after'],reason='The requested constant changes to one without other edits.')
        answer=canonical(result).decode()
        return answer,self.receipt(packet,answer)
    def approve(self,role,packet):
        return self.allow
    def verify(self,root,candidate,plan):
        files={str(p.relative_to(candidate)):digest(p.read_bytes()) for p in candidate.rglob('*') if p.is_file()}
        return dict(status='PASSED',changes=files,preflight=self.preflight(root,{p for r in plan['requirements'] for p in r['tests']}),checks={'types':{'ok':True},'tests':{'ok':True,'complete':True,'tests':10,'passed':10,'passed_files':['tests/acceptance.test.ts']},'build':{'ok':True}})
    def run_m(self,plan,resume=False,verify=None,model=None):
        return m.run(self.root,self.out,plan,model or self.model,self.approve,verify or self.verify,budget=40,jobs=3,resume=resume,preflight=self.preflight)
    def test_all_requirements_and_more_than_eight_files(self):
        plan=self.plan()
        self.allow=False
        row=self.run_m(plan)
        self.assertEqual(row['status'],'PAUSED')
        self.assertEqual(len(self.calls),0)
        self.allow=True
        row=self.run_m(plan,True)
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual(len(row['completed']),10)
        self.assertEqual(len(self.calls),20)
        self.assertIn('value = 0',(self.root/'src/f9.ts').read_text())
        self.assertIn('value = 1',(self.out/'candidate/src/f9.ts').read_text())
    def test_missing_requirement_cycle_and_duplicate_path_rejected(self):
        plan=self.plan(2)
        plan['tasks'].pop()
        with self.assertRaises(ValueError): m.validate(plan)
        plan=self.plan(2)
        plan['tasks'][0]['depends_on']=['t1']
        with self.assertRaises(ValueError): m.validate(plan)
        plan=self.plan(2)
        plan['tasks'][1]['path']=plan['tasks'][0]['path']
        plan['tasks'][1]['depends_on']=[]
        with self.assertRaises(ValueError): m.validate(plan)
    def test_large_file_anchor_preserves_unseen_content(self):
        plan=self.plan(1)
        before='// unrelated\n'*1400+'export const value = 0;\n'+'// tail\n'*1400
        self.put('src/f0.ts',before)
        row=self.run_m(plan)
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual((self.out/'candidate/src/f0.ts').read_text(),before.replace('value = 0','value = 1'))
    def test_uncertain_dispatch_preserves_prior_tasks_without_retry(self):
        plan=self.plan(2)
        def fail(role,packet):
            if json.loads(packet)['task_id']=='t1': raise m.codex_sol.Failure('CODEX_EXIT_FAILURE')
            return self.model(role,packet)
        row=self.run_m(plan,model=fail)
        self.assertEqual(row['status'],'UNCERTAIN')
        self.assertEqual(list(row['completed']),['t0'])
        count=len(self.calls)
        row=self.run_m(plan,True)
        self.assertEqual(row['status'],'UNCERTAIN')
        self.assertEqual(len(self.calls),count)
    def test_verification_failure_never_completed(self):
        plan=self.plan(1)
        row=self.run_m(plan,verify=lambda *a:dict(status='BLOCKED',checks={}))
        self.assertEqual(row['status'],'BLOCKED')
        self.assertEqual(len(row['completed']),1)
    def test_stale_source_blocks_resume(self):
        plan=self.plan(1)
        self.allow=False
        self.assertEqual(self.run_m(plan)['status'],'PAUSED')
        self.put('src/f0.ts','export const value = 9;\n')
        self.allow=True
        with self.assertRaises(ValueError): self.run_m(plan,True)
        self.assertFalse(self.calls)
    def test_resume_rejects_candidate_tamper_after_pass(self):
        plan=self.plan(1)
        self.assertEqual(self.run_m(plan)['status'],'PASSED')
        (self.out/'candidate/src/f0.ts').write_text('tampered')
        self.assertEqual(self.run_m(plan,True)['status'],'BLOCKED')
        self.assertEqual(len(self.calls),2)
    def test_resume_after_review_denial_does_not_repeat_worker(self):
        plan=self.plan(1)
        self.approve=lambda role,p: role!='mission_review'
        self.assertEqual(self.run_m(plan)['status'],'PAUSED')
        self.assertEqual(len(self.calls),1)
        self.approve=lambda role,p: True
        self.assertEqual(self.run_m(plan,True)['status'],'PASSED')
        self.assertEqual(len(self.calls),2)
    def test_uncovered_acceptance_test_blocks_final_success(self):
        plan=self.plan(1)
        plan['requirements'][0]['tests']=['tests/other.test.ts']
        self.assertEqual(self.run_m(plan)['status'],'BLOCKED')
    def test_missing_receipt_on_interruption_never_replays(self):
        plan=self.plan(1)
        def crash(role,packet):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt): self.run_m(plan,model=crash)
        self.assertEqual(self.run_m(plan,True)['status'],'UNCERTAIN')
        self.assertEqual(len(self.calls),0)
    def test_planner_creates_cross_module_dependencies_and_full_coverage(self):
        self.put('src/auth.ts','export const auth = 0;\n')
        self.put('src/page.tsx','export const page = 0;\n')
        spec=dict(goal='Authentication and page',requirements=[
            dict(id='auth',acceptance='Auth works',tests=['tests/auth.test.ts'],paths=['src/auth.ts'],depends_on=[]),
            dict(id='page',acceptance='Page uses auth',tests=['tests/page.test.ts'],paths=['src/page.tsx'],depends_on=['auth'])])
        def planner(role,packet):
            x=json.loads(packet); path=x['files'][0]['path']
            result=dict(tasks=[dict(path=path,goal='Implement requirement',anchor=None,depends_on=[],context=[])])
            answer=canonical(result).decode()
            return answer,self.receipt(packet,answer)
        plan=m.draft(self.root,spec,planner,lambda *args:True,preflight=self.preflight)
        tasks,_,waves=m.validate(plan)
        self.assertEqual(len(waves),2)
        self.assertEqual(tasks[waves[1][0]]['depends_on'],waves[0])
        self.assertEqual(len(tasks),2)
        def omission(role,packet):
            answer='{"tasks":[]}'
            return answer,self.receipt(packet,answer)
        with self.assertRaises(ValueError): m.draft(self.root,spec,omission,lambda *args:True,preflight=self.preflight)
    def test_selective_retry_keeps_unaffected_requirement(self):
        plan=self.plan(2)
        plan['tasks'][1]['depends_on']=[]
        plan['requirements'][0]['tests']=['tests/fail.test.ts']
        def fail(root,candidate,plan):
            row=self.verify(root,candidate,plan)
            row['status']='BLOCKED'
            row['checks']['tests'].update(ok=False,passed=9,failed_files=['tests/fail.test.ts'],assertion_failed_files=['tests/fail.test.ts'])
            return row
        first=self.run_m(plan,verify=fail)
        self.assertEqual(first['status'],'BLOCKED')
        self.assertEqual(len(first['completed']),2)
        def success(root,candidate,plan):
            row=self.verify(root,candidate,plan)
            row['checks']['tests']['passed_files'].append('tests/fail.test.ts')
            return row
        def repaired(role,packet):
            data=json.loads(packet)
            if role=='mission_edit':
                self.calls.append((role,data['task_id']))
                answer=canonical(dict(before='value = 0',after='value = 1 /* corrected */')).decode()
                return answer,self.receipt(packet,answer)
            return self.model(role,packet)
        row=m.run(self.root,self.out,plan,repaired,self.approve,success,budget=40,jobs=3,resume=True,repair=True,preflight=self.preflight)
        self.assertEqual(row['status'],'PASSED')
        self.assertEqual(sum(k=='t1' for _,k in self.calls),2)
        self.assertEqual(sum(k=='t0' for _,k in self.calls),4)
    def test_environment_failure_not_retried(self):
        plan=self.plan(1)
        def fail(root,candidate,plan):
            row=self.verify(root,candidate,plan);row['status']='BLOCKED'
            row['checks']['tests'].update(ok=False,passed=9,failed_files=['tests/acceptance.test.ts'],assertion_failed_files=[])
            return row
        self.run_m(plan,verify=fail)
        with self.assertRaises(ValueError):
            m.run(self.root,self.out,plan,self.model,self.approve,self.verify,budget=40,jobs=3,resume=True,repair=True,preflight=self.preflight)
        self.assertEqual(len(self.calls),2)
    def test_sql_and_tsx_allowlisted(self):
        from ownerchef import next_check as nc
        candidate=self.root.parent/'overlay'
        for path in ('src/View.tsx','database/v2/002.sql','supabase/migrations/003.sql'):
            p=candidate/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('value')
        self.assertEqual(len(nc.overlay(candidate,self.root.parent/'stage',mission=True)),3)
        with self.assertRaises(ValueError): nc.overlay(candidate,self.root.parent/'oldstage')
