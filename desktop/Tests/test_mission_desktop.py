import json, tempfile, unittest, uuid
from pathlib import Path
from ownerchef import next_mission as m
from ownerchef.real_document import canonical,digest
import mission_desktop as d

class MissionBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        base=Path(self.tmp.name).resolve();self.root=base/'project';self.root.mkdir()
        self.work=base/'job';self.work.mkdir()
        (self.root/'src').mkdir();(self.root/'src/a.ts').write_text('export const value = 0;\n')
        self.plan=dict(goal='Set value',requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'])],tasks=[dict(id='a',requirement='r',path='src/a.ts',goal='Set value to one',anchor='value = 0',context=[],depends_on=[])])
        self.cfg=dict(root=str(self.root),request='Set value',jobs=2,budget=6,missionInput=canonical(self.plan).decode(),missionReviewRepair=False)
        self.events=[];self.gates=[];self.calls=[];self.deny=None
    def approve(self,stage,payload):
        self.gates.append((stage,payload));return stage!=self.deny
    def model(self,role,packet):
        p=json.loads(packet);self.calls.append(role)
        if role=='mission_edit':v=dict(before='value = 0',after='value = 1')
        elif role=='mission_review':v=dict(verdict='PASS',candidate_sha256=p['candidate_sha256'],quote='value = 1',reason='The intended value is one.')
        else:v=dict(tasks=[dict(path=x['path'],goal='Set value',anchor=None,depends_on=[],context=[]) for x in p['files']])
        a=canonical(v).decode();return a,dict(thread_id=str(uuid.UUID(int=len(self.calls))),model=m.codex_sol.MODEL,input_sha256=digest(packet),output_sha256=digest(a.encode()),stdout_sha256=digest(a.encode()),started_ns=1,ended_ns=2,usage=dict(input_tokens=10,cached_input_tokens=0,output_tokens=5))
    def preflight(self,root,required_tests,node=None):
        h=m.next_check.project_fingerprint(root)
        return dict(status='READY',node='v24.1.0',executable='/usr/bin/node',source_sha256=h,project_sha256=h,inventory=['tests/a.test.ts'],dependency_sha256='d'*64,toolchain_sha256='e'*64)
    def verify(self,root,candidate,plan):
        return dict(status='PASSED',preflight=self.preflight(root,{test for r in plan['requirements'] for test in r['tests']}),changes={'src/a.ts':digest((candidate/'src/a.ts').read_bytes())},checks={'types':{'ok':True},'build':{'ok':True},'tests':{'ok':True,'complete':True,'tests':1,'passed':1,'passed_files':['tests/a.test.ts']}})
    def run_bridge(self,action):
        return d.execute(self.work,action,self.cfg,self.approve,self.events.append,model=self.model,verify=self.verify,preflight=self.preflight)
    def test_prepare_preview_then_run_and_status(self):
        r=self.run_bridge('mission-prepare');self.assertEqual(r['status'],'MISSION_PLANNED');self.assertFalse(self.calls)
        r=self.run_bridge('mission-start');self.assertEqual(r['status'],'PASSED')
        self.assertEqual(self.calls,['mission_edit','mission_review'])
        self.assertEqual([s for s,p in self.gates],['mission_plan','mission_send','mission_send','mission_test'])
        self.assertTrue(any(x.get('event')=='mission_progress' for x in self.events))
        self.assertIn('value = 0',(self.root/'src/a.ts').read_text())
        self.assertEqual(self.run_bridge('mission-status')['status'],'PASSED')
        self.assertEqual(len(self.calls),2)
    def test_denial_never_sends_and_resume(self):
        self.run_bridge('mission-prepare');self.deny='mission_send'
        self.assertEqual(self.run_bridge('mission-start')['status'],'PAUSED')
        self.assertFalse(self.calls)
        self.deny=None;self.assertEqual(self.run_bridge('mission-resume')['status'],'PASSED')
    def test_changed_manifest_blocks(self):
        self.run_bridge('mission-prepare')
        self.cfg['missionInput']=canonical(dict(self.plan,goal='changed')).decode()
        with self.assertRaises(ValueError):self.run_bridge('mission-start')
        self.assertFalse(self.calls)
    def test_scope_plan_requires_exact_approval_and_budget(self):
        spec=dict(goal='Set value',requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts'],depends_on=[])])
        self.cfg['missionInput']=canonical(spec).decode()
        self.assertEqual(self.run_bridge('mission-prepare')['status'],'MISSION_SCOPE_REVIEW')
        self.deny='mission_scope'
        self.assertEqual(self.run_bridge('mission-draft')['status'],'MISSION_SCOPE_REVIEW')
        self.assertFalse(self.calls)
        self.deny=None;self.assertEqual(self.run_bridge('mission-draft')['status'],'MISSION_PLANNED')
        self.assertEqual(self.calls,['mission_planner'])
        self.assertEqual(self.run_bridge('mission-start')['status'],'PASSED')
        self.assertEqual(len(self.calls),3)

    def test_scope_selection_never_expands_suggested_paths(self):
        spec=dict(goal='Set value',requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts'],depends_on=[])])
        self.cfg['missionInput']=canonical(spec).decode()
        self.run_bridge('mission-prepare')
        self.cfg['missionSelection']={'r':['src/unapproved.ts']}
        with self.assertRaises(ValueError):self.run_bridge('mission-draft')
        self.assertFalse(self.calls)
    def test_changed_source_after_plan_blocks_before_model(self):
        self.run_bridge('mission-prepare')
        (self.root/'src/a.ts').write_text('different source')
        with self.assertRaises(ValueError):self.run_bridge('mission-start')
        self.assertFalse(self.calls)

    def test_status_with_tampered_candidate_never_claims_passed(self):
        self.run_bridge('mission-prepare')
        self.assertEqual(self.run_bridge('mission-start')['status'],'PASSED')
        (self.work/'mission/candidate/src/a.ts').write_text('modified after verification')
        result=self.run_bridge('mission-status')
        self.assertEqual(result['status'],'COPY_CHANGED')
        self.assertNotIn('artifact',result)

    def test_broad_budget_narrows_before_calls(self):
        (self.root/'src/b.ts').write_text('export const b=0;\n')
        self.cfg.update(budget=3,missionInput=canonical(dict(goal='Set value',requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts','src/b.ts'],depends_on=[])])).decode())
        r=self.run_bridge('mission-prepare')
        self.assertEqual(r['status'],'MISSION_SCOPE_REVIEW');self.assertEqual(r['scope']['minimum_total_calls'],5)
        self.cfg['missionSelection']={'r':['src/a.ts']}
        r=self.run_bridge('mission-draft')
        self.assertEqual(r['status'],'MISSION_PLANNED');self.assertEqual(r['planning_calls'],1)
    def test_source_changes_during_scope_approval(self):
        self.cfg['missionInput']=canonical(dict(goal='Set value',requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts'],depends_on=[])])).decode()
        self.run_bridge('mission-prepare')
        def mutate(stage,payload):
            if stage=='mission_scope':(self.root/'src/a.ts').write_text('different')
            return True
        with self.assertRaisesRegex(ValueError,'STALE_PLAN_OR_SOURCE'):
            d.execute(self.work,'mission-draft',self.cfg,mutate,self.events.append,model=self.model,verify=self.verify,preflight=self.preflight)
        self.assertEqual(self.calls,[])
    def test_interrupted_initialization_is_safe_to_retry(self):
        self.run_bridge('mission-prepare')
        out=self.work/'mission';out.mkdir();(out/'blobs').mkdir()
        self.assertEqual(self.run_bridge('mission-status')['status'],'MISSION_PLANNED')
        self.assertEqual(self.run_bridge('mission-start')['status'],'PASSED')
        self.assertEqual(len(self.calls),2)
    def test_denied_planner_zero_calls_can_reset(self):
        self.cfg['missionInput']=canonical(dict(goal='Set value',requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts'],depends_on=[])])).decode()
        self.run_bridge('mission-prepare');self.deny='mission_send'
        self.assertTrue(self.run_bridge('mission-draft')['can_reset'])
        self.assertEqual(self.run_bridge('mission-reset')['status'],'MISSION_RESET')
        self.assertFalse((self.work/'mission-config.json').exists())
        self.assertTrue((self.work/'mission-desktop.lock').exists())
    def test_lock_excludes_status(self):
        import fcntl
        self.run_bridge('mission-prepare')
        with (self.work/'mission-desktop.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertEqual(self.run_bridge('mission-status')['status'],'MISSION_ACTIVE_ELSEWHERE')
        self.assertEqual(self.run_bridge('mission-status')['status'],'MISSION_PLANNED')

    def test_narrowed_scope_resumes_after_restart(self):
        for name in ('b','c'):
            (self.root/'src'/f'{name}.ts').write_text(f'export const {name}=0;\n')
        self.cfg['missionInput']=canonical(dict(goal='Set value',requirements=[
            dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts','src/b.ts'],depends_on=[]),
            dict(id='s',acceptance='Other value',tests=['tests/a.test.ts'],paths=['src/c.ts'],depends_on=['r'])])).decode()
        self.run_bridge('mission-prepare')
        self.cfg['missionSelection']={'r':['src/a.ts'],'s':['src/c.ts']}
        self.cfg['budget']=6 # locked setup already had the same value
        def approve_first(stage,payload):
            return not(stage=='mission_send' and len(self.calls)>=1)
        paused=d.execute(self.work,'mission-draft',self.cfg,approve_first,self.events.append,model=self.model,verify=self.verify,preflight=self.preflight)
        self.assertEqual(paused['status'],'MISSION_SCOPE_REVIEW');self.assertEqual(paused['planning_calls'],1)
        self.cfg.pop('missionSelection')
        restored=self.run_bridge('mission-status')
        self.assertTrue(restored['selection_locked'])
        self.assertEqual(restored['scope']['spec']['requirements'][0]['paths'],['src/a.ts'])
        result=self.run_bridge('mission-draft')
        self.assertEqual(result['status'],'MISSION_PLANNED');self.assertEqual(result['planning_calls'],2)
        self.assertEqual(len(self.calls),2)

    def test_goal_only_objective_becomes_reviewable_scope_without_execution(self):
        (self.root/'tests').mkdir()
        (self.root/'tests/a.test.ts').write_text('synthetic fixture only')
        self.cfg['missionInput']=canonical({'goal':'Set value','objective':True}).decode()
        original_model=self.model
        def objective_model(role,packet):
            if role!='mission_objective':return original_model(role,packet)
            self.calls.append(role)
            answer=canonical(dict(requirements=[dict(id='r',acceptance='Value is one',tests=['tests/a.test.ts'],paths=['src/a.ts'],depends_on=[])],unresolved=[])).decode()
            return answer,dict(thread_id=str(uuid.UUID(int=len(self.calls))),model=m.codex_sol.MODEL,input_sha256=digest(packet),output_sha256=digest(answer.encode()),stdout_sha256=digest(answer.encode()),started_ns=1,ended_ns=2,usage=dict(input_tokens=10,cached_input_tokens=0,output_tokens=5))
        self.model=objective_model
        self.assertEqual(self.run_bridge('mission-prepare')['status'],'MISSION_OBJECTIVE_REVIEW')
        self.assertFalse(self.calls)
        self.deny='mission_send'
        self.assertEqual(self.run_bridge('mission-objective')['status'],'MISSION_OBJECTIVE_REVIEW')
        self.assertFalse(self.calls)
        self.deny=None
        result=self.run_bridge('mission-objective')
        self.assertEqual(result['status'],'MISSION_SCOPE_REVIEW')
        self.assertEqual(result['planning_calls'],1)
        self.assertEqual(self.calls,['mission_objective'])
        self.assertEqual(self.run_bridge('mission-status')['status'],'MISSION_SCOPE_REVIEW')
        self.assertEqual(self.calls,['mission_objective'])
