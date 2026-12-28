import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ownerchef import console
from ownerchef.store import connect, locked, state_root


class TestBoard:
    def __init__(self, commands, answers):
        self.commands=iter(commands)
        self.answers=iter(answers)
        self.lines=[]
        self.prompts=[]
        self.paused_job=None

    def welcome(self):
        pass

    def close_saku(self):
        # Explicit project sessions never start the conversation model.
        pass

    def get_saku(self,state):
        raise AssertionError("project session must not load Saku")

    def line(self,text=''):
        self.lines.append(text)

    def read_command(self,first):
        return next(self.commands,None)

    def _read_prompt(self,prompt):
        self.prompts.append(prompt)
        return next(self.answers,None)


class ProjectSessionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.repo=self.base/'repo'; self.repo.mkdir()
        self.out=self.base/'out'; self.out.mkdir()
        self.state=self.base/'state'
        self.goal='Fix calc.py and label.py'
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        (self.repo/'label.py').write_text('LABEL = "old"\n')
        (self.repo/'tests').mkdir()
        (self.repo/'tests/test_calc.py').write_text(
            'import unittest\nfrom calc import total\nfrom label import LABEL\n'
            'class T(unittest.TestCase):\n'
            '    def test_total(self):\n        self.assertEqual(total(2,3),6)\n'
            '    def test_label(self):\n        self.assertEqual(LABEL,"new")\n')
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        subprocess.run(['git','-C',str(self.repo),'add','.'],check=True)
        self.edits=[]

    def planner(self,raw):
        p=json.loads(raw)
        self.assertEqual(p['request'],self.goal)
        return json.dumps({r['candidate_id']:'Review '+r['path'] for r in p['project_plan_candidates']})

    def editor(self,raw):
        p=json.loads(raw)
        self.edits.append(p)
        if 'prior_test_failure' in p:
            self.assertEqual([s['path'] for s in p['project_edit_scope']],['calc.py'])
            self.assertEqual(p['request'],self.goal)
            self.assertEqual(p['prior_test_failure']['trust'],'untrusted_test_output')
            self.assertNotEqual(p['prior_test_failure']['returncode'],0)
            return json.dumps({'calls':[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a-b','after':'return a*b'}}]})
        return json.dumps({'calls':[
            {'tool':'project.replace','arguments':{'path':'calc.py','before':'return a+b','after':'return a-b'}},
            {'tool':'project.replace','arguments':{'path':'label.py','before':'"old"','after':'"new"'}}]})

    def go(self,answers):
        board=TestBoard([self.goal,'/exit'],answers)
        with patch.object(console,'ConsoleBoard',return_value=board), \
            patch('ownerchef.project_doma.infer_local',side_effect=self.planner), \
            patch('ownerchef.agent_runtime.infer_local',side_effect=self.editor), \
            patch.object(console,'agent_request',side_effect=AssertionError('wrong text-only routing')):
            self.assertEqual(console.main(self.state,project=(self.repo,self.out)),0)
        return board

    def jobs(self):
        with locked(state_root(self.state,create=False)),connect(self.state) as db:
            return [dict(r) for r in db.execute('SELECT * FROM project_jobs ORDER BY rowid')]

    def test_plain_natural_language_goal_can_repair_and_reverify_in_same_flow(self):
        board=self.go(['YES','YES','YES','1','YES','YES'])
        jobs=self.jobs()
        self.assertEqual([r['status'] for r in jobs],['TESTS_FAILED','TESTS_PASSED'])
        self.assertEqual(len(self.edits),2)
        self.assertEqual(len(list(self.out.iterdir())),2)
        self.assertEqual(json.loads(jobs[1]['plan'])['write_scope'],['calc.py'])
        artifact=Path(json.loads(jobs[1]['receipt'])['artifact'])
        self.assertIn('"new"',(artifact/'label.py').read_text())
        self.assertIn('a+b',(self.repo/'calc.py').read_text())
        self.assertIn('"old"',(self.repo/'label.py').read_text())
        self.assertTrue(any('TESTS_PASSED' in line for line in board.lines))
        self.assertEqual(len(board.prompts),6)

    def test_repair_clarification_keeps_same_failed_evidence_and_scope(self):
        original=self.editor
        def editor(raw):
            packet=json.loads(raw)
            if 'prior_test_failure' not in packet:
                return original(raw)
            self.edits.append(packet)
            if packet['request']==self.goal:
                return json.dumps({'clarify':'How should nonstandard inputs be handled?'})
            self.assertIn(self.goal,packet['request'])
            self.assertIn('use multiplication',packet['request'])
            self.assertEqual([x['path'] for x in packet['project_edit_scope']],['calc.py'])
            return json.dumps({'calls':[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a-b','after':'return a*b'}}]})
        with patch.object(self,'editor',side_effect=editor):
            self.go(['YES','YES','YES','1','use multiplication','YES','YES'])
        self.assertEqual([r['status'] for r in self.jobs()],['TESTS_FAILED','TESTS_PASSED'])
        self.assertEqual(len(self.edits),3)
        self.assertEqual(self.edits[-1]['prior_test_failure'],self.edits[-2]['prior_test_failure'])

    def test_declining_repair_clarification_does_not_create_child(self):
        original=self.editor
        def editor(raw):
            packet=json.loads(raw)
            if 'prior_test_failure' in packet:
                return json.dumps({'clarify':'Which condition should be fixed?'})
            return original(raw)
        with patch.object(self,'editor',side_effect=editor):
            self.go(['YES','YES','YES','1',''])
        self.assertEqual([r['status'] for r in self.jobs()],['TESTS_FAILED'])
        self.assertEqual(len(list(self.out.iterdir())),1)

    def test_scope_decline_keeps_project_read_only(self):
        self.go(['NO'])
        self.assertFalse(self.state.exists())
        self.assertFalse(self.edits)
        self.assertEqual(list(self.out.iterdir()),[])

    def test_failure_skip_keeps_failed_copy_and_does_not_spawn_repair(self):
        self.go(['YES','YES','YES',''])
        self.assertEqual([r['status'] for r in self.jobs()],['TESTS_FAILED'])
        self.assertEqual(len(self.edits),1)
        self.assertEqual(len(list(self.out.iterdir())),1)

    def test_repair_selection_cannot_expand_to_test_file(self):
        self.go(['YES','YES','YES','tests/test_calc.py'])
        self.assertEqual([r['status'] for r in self.jobs()],['TESTS_FAILED'])
        self.assertEqual(len(self.edits),1)

    def test_repair_still_requires_exact_edit_approval(self):
        self.go(['YES','YES','YES','1','NO'])
        self.assertEqual([r['status'] for r in self.jobs()],['TESTS_FAILED','CANCELLED'])
        self.assertEqual(len(list(self.out.iterdir())),1)

    def test_selected_project_cli_exits_without_model_or_state(self):
        cli=Path(__file__).resolve().parents[1]/'blusil'
        r=subprocess.run([str(cli),'--state',str(self.state),'project','session',
                          str(self.repo),'--output-dir',str(self.out)],
                         input='/exit\n',capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn(str(self.repo),r.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.out.iterdir()),[])

    def test_invalid_output_inside_source_fails_before_planning(self):
        with self.assertRaises(ValueError):
            console.main(self.state,project=(self.repo,self.repo))
        self.assertFalse(self.state.exists())
