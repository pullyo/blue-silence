import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from ownerchef.store import state_root, locked, connect

class ProjectWorkTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.repo=self.root/'repo'; self.repo.mkdir()
        self.out=self.root/'out'; self.out.mkdir()
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        (self.repo/'label.py').write_text('LABEL = "old"\n')
        (self.repo/'tests').mkdir()
        (self.repo/'tests/test_calc.py').write_text('import unittest\nfrom calc import total\nfrom label import LABEL\nclass T(unittest.TestCase):\n    def test_total(self):\n        self.assertEqual(total(2,3),6)\n        self.assertEqual(LABEL,"new")\n')
        subprocess.run(['git','-C',str(self.repo),'add','.'],check=True)
        self.state=state_root(self.root/'state')
        self.lock=locked(self.state); self.lock.__enter__()
        self.addCleanup(self.lock.__exit__,None,None,None)
        self.con=connect(self.state); self.db=self.con.__enter__()
        self.addCleanup(self.con.__exit__,None,None,None)

    def plan(self):
        from ownerchef.project_work import create
        calls=[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a+b','after':'return a*b'}},
               {'tool':'project.replace','arguments':{'path':'label.py','before':'"old"','after':'"new"'}}]
        return create(self.db,self.repo,self.out,['calc.py','label.py'],'fix calculation and label',infer=lambda _:json.dumps({'calls':calls}))

    def test_exact_approval_two_file_copy_and_test(self):
        from ownerchef.project_work import run,status,test_run
        p=self.plan()
        self.assertEqual(p['status'],'WAITING_APPROVAL')
        with self.assertRaises(ValueError):
            run(self.db,p['id'],'wrong')
        r=run(self.db,p['id'],p['approval'])
        self.assertEqual(r['status'],'VERIFIED_COPY')
        artifact=Path(r['receipt']['artifact'])
        self.assertIn('return a*b',(artifact/'calc.py').read_text())
        self.assertIn('"new"',(artifact/'label.py').read_text())
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())
        self.assertFalse(r['receipt']['executed'])
        self.assertEqual(status(self.db,p['id'])['status'],'VERIFIED_COPY')
        with self.assertRaises(ValueError):
            run(self.db,p['id'],p['approval'])
        with self.assertRaises(ValueError):
            test_run(self.db,p['id'],r['test_approval'],trusted=False)
        result=test_run(self.db,p['id'],r['test_approval'],trusted=True)
        self.assertEqual(result['status'],'TESTS_PASSED')
        self.assertEqual(result['test_receipt']['returncode'],0)
        with self.assertRaises(ValueError):
            test_run(self.db,p['id'],r['test_approval'],trusted=True)

    def test_source_changed_or_artifact_tampered(self):
        from ownerchef.project_work import run,status
        p=self.plan()
        (self.repo/'calc.py').write_text('changed')
        self.assertEqual(run(self.db,p['id'],p['approval'])['status'],'BLOCKED')
        self.assertFalse(list(self.out.iterdir()))
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        p=self.plan()
        r=run(self.db,p['id'],p['approval'])
        (Path(r['receipt']['artifact'])/'calc.py').write_text('tampered')
        self.assertEqual(status(self.db,p['id'])['status'],'BLOCKED')

    def test_unapproved_file_and_invalid_syntax(self):
        from ownerchef.project_work import create
        for args in ({'path':'label.py','before':'"old"','after':'"x"'},
                     {'path':'calc.py','before':'return a+b','after':'return )'}):
            with self.assertRaises(ValueError):
                create(self.db,self.repo,self.out,['calc.py'],'fix',infer=lambda _:json.dumps({'calls':[{'tool':'project.replace','arguments':args}]}))

    def test_pause_resume_requires_fresh_approval(self):
        from ownerchef.project_work import pause,resume,run,test_run
        p=self.plan()
        paused=pause(self.db,p['id'])
        self.assertEqual(paused['status'],'PAUSED_BEFORE_EDIT')
        self.assertIsNone(paused['approval'])
        with self.assertRaises(ValueError):
            run(self.db,p['id'],p['approval'])
        fresh=resume(self.db,p['id'])
        self.assertNotEqual(fresh['approval'],p['approval'])
        r=run(self.db,p['id'],fresh['approval'])
        pause(self.db,p['id'])
        q=resume(self.db,p['id'])
        self.assertNotEqual(q['test_approval'],r['test_approval'])
        with self.assertRaises(ValueError):
            test_run(self.db,p['id'],r['test_approval'],trusted=True)
        self.assertEqual(test_run(self.db,p['id'],q['test_approval'],trusted=True)['status'],'TESTS_PASSED')

    def failed_plan(self):
        from ownerchef.project_work import create, run, test_run
        calls=[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a+b','after':'return a-b'}},
               {'tool':'project.replace','arguments':{'path':'label.py','before':'"old"','after':'"new"'}}]
        plan=create(self.db,self.repo,self.out,['calc.py','label.py'],'fix calculation and label',
                    infer=lambda _:json.dumps({'calls':calls}))
        copied=run(self.db,plan['id'],plan['approval'])
        failed=test_run(self.db,plan['id'],copied['test_approval'],trusted=True)
        self.assertEqual(failed['status'],'TESTS_FAILED')
        return failed

    @staticmethod
    def repair_editor(raw):
        packet=json.loads(raw)
        assert len(raw)<=8000
        assert packet['prior_test_failure']['trust']=='untrusted_test_output'
        assert packet['prior_test_failure']['returncode']!=0
        assert [x['path'] for x in packet['project_edit_scope']]==['calc.py']
        assert any('return a-b' in x['text'] for x in packet['project_edit_scope'][0]['preview'])
        return json.dumps({'calls':[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a-b','after':'return a*b'}}]})

    def test_failed_project_repair_preserves_other_edit_and_requires_fresh_approval(self):
        from ownerchef import project_work as work
        parent=self.failed_plan()
        artifact=Path(parent['receipt']['artifact'])
        before=set(self.out.iterdir())
        repair=work.repair_plan(self.db,parent['id'],['calc.py'],'fix calculation',infer=self.repair_editor)
        self.assertEqual(repair['status'],'WAITING_APPROVAL')
        self.assertEqual(set(self.out.iterdir()),before)
        self.assertEqual(repair['plan']['write_scope'],['calc.py'])
        self.assertEqual(repair['plan']['repair']['parent_job'],parent['id'])
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,parent['id'],['calc.py'],'duplicate',infer=self.repair_editor)
        with self.assertRaises(ValueError):
            work.run(self.db,repair['id'],parent['plan_sha256'])
        copied=work.run(self.db,repair['id'],repair['approval'])
        self.assertEqual(copied['status'],'VERIFIED_COPY')
        new=Path(copied['receipt']['artifact'])
        self.assertNotEqual(new,artifact)
        self.assertIn('return a*b',(new/'calc.py').read_text())
        self.assertIn('"new"',(new/'label.py').read_text())
        self.assertIn('return a-b',(artifact/'calc.py').read_text())
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())
        self.assertIn('"old"',(self.repo/'label.py').read_text())
        self.assertEqual(work.test_run(self.db,repair['id'],copied['test_approval'],trusted=True)['status'],'TESTS_PASSED')
        self.assertEqual(work.status(self.db,parent['id'])['status'],'TESTS_FAILED')
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,repair['id'],['calc.py'],'again',infer=self.repair_editor)

    def test_repair_rejects_out_of_scope_and_parent_tampering(self):
        from ownerchef import project_work as work
        parent=self.failed_plan()
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,parent['id'],['tests/test_calc.py'],'rewrite test',infer=self.repair_editor)
        repair=work.repair_plan(self.db,parent['id'],['calc.py'],'fix calculation',infer=self.repair_editor)
        (Path(parent['receipt']['artifact'])/'label.py').write_text('tampered')
        before=set(self.out.iterdir())
        self.assertEqual(work.run(self.db,repair['id'],repair['approval'])['status'],'BLOCKED')
        self.assertEqual(set(self.out.iterdir()),before)

    def test_repair_requires_failed_parent_and_bounds_retry(self):
        from ownerchef import project_work as work
        parent=self.plan()
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,parent['id'],['calc.py'],'repair',infer=self.repair_editor)
        parent=self.failed_plan()
        repair=work.repair_plan(self.db,parent['id'],['calc.py'],'bad repair',
            infer=lambda _:json.dumps({'calls':[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a-b','after':'return a+b'}}]}))
        copied=work.run(self.db,repair['id'],repair['approval'])
        failed=work.test_run(self.db,repair['id'],copied['test_approval'],trusted=True)
        self.assertEqual(failed['status'],'TESTS_FAILED')
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,failed['id'],['calc.py'],'again',infer=self.repair_editor)
