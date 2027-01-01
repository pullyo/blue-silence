"""Real CLI tests for the transport-free operator-mediated delegation lane."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ownerchef.real_document import canonical, digest
from ownerchef.store import connect, locked


class DelegateTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.repo=self.root/'repo'; self.repo.mkdir()
        self.output=self.root/'out'; self.output.mkdir()
        self.state=self.root/'state'
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        (self.repo/'private.py').write_text('UNSELECTED_SENTINEL=42\n')
        (self.repo/'tests').mkdir()
        (self.repo/'tests/test_calc.py').write_text(
            'import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n'
            '    def test_total(self): self.assertEqual(total(2,3),6)\n')
        subprocess.run(['git','-C',str(self.repo),'add','.'],check=True)

    def cli(self,*args,body=None,code=0):
        run=subprocess.run([sys.executable,'-B','-m','ownerchef','--state',str(self.state),
                            'project',*args],input=body,capture_output=True,timeout=30)
        self.assertEqual(run.returncode,code,(run.stdout,run.stderr))
        return json.loads(run.stdout or run.stderr)

    def open(self):
        return self.cli('delegate-open',str(self.repo),'--output-dir',str(self.output),
                        '--file','calc.py','--function','total','--request','multiply a and b')

    def response(self,view,result):
        packet=view['envelope']
        return {'job_id':view['id'],'phase':packet['phase'],'challenge':packet['challenge'],
                'envelope_sha256':view['envelope_sha256'],'result':result}

    def worker(self,view,path='calc.py'):
        return self.response(view,{'calls':[{'tool':'project.replace','arguments':
                             {'path':path,'before':'return a+b','after':'return a*b'}}]})

    def submit(self,view,response,code=0):
        return self.cli('delegate-submit',view['id'],body=canonical(response),code=code)

    def reviewed(self):
        opened=self.open()
        review=self.submit(opened,self.worker(opened))
        approved=self.submit(review,self.response(review,{'candidate_sha256':review['envelope']['candidate_sha256'],
                                                           'verdict':'PASS'}))
        return opened,review,approved

    def test_actual_cli_roundtrip_and_approval(self):
        opened=self.open()
        self.assertEqual(opened['status'],'WAITING_WORKER')
        self.assertEqual(opened['envelope_sha256'],digest(canonical(opened['envelope'])))
        self.assertEqual(opened['response_template']['challenge'],opened['envelope']['challenge'])
        self.assertNotIn('UNSELECTED_SENTINEL',str(opened))
        self.assertFalse(opened['execution_authority'])
        status=self.cli('delegate-status',opened['id'],'--packet')
        self.assertEqual(status['envelope'],opened['envelope'])
        review=self.submit(opened,self.worker(opened))
        self.assertEqual(review['status'],'WAITING_REVIEW')
        self.assertNotEqual(review['envelope']['challenge'],opened['envelope']['challenge'])
        self.assertIn('return a+b',review['envelope']['source'])
        self.assertEqual(review['envelope_sha256'],digest(canonical(review['envelope'])))
        self.assertEqual(list(self.output.iterdir()),[])
        done=self.submit(review,self.response(review,{'candidate_sha256':review['envelope']['candidate_sha256'],
                                                      'verdict':'PASS'}))
        self.assertEqual(done['status'],'WAITING_APPROVAL')
        self.assertFalse(done['plan']['delegation']['independent_model_verified'])
        self.assertFalse(done['plan']['delegation']['provider_invocation_verified'])
        self.assertEqual(list(self.output.iterdir()),[])
        copy_result=self.cli('edit-run',done['id'],'--approval',done['approval'])
        self.assertEqual(copy_result['status'],'VERIFIED_COPY')
        test=self.cli('test-run',done['id'],'--approval',copy_result['test_approval'],'--trust-project-code')
        self.assertEqual(test['status'],'TESTS_PASSED')
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())
        self.assertIn('return a*b',(Path(copy_result['receipt']['artifact'])/'calc.py').read_text())

    def test_bad_binding_and_replay_are_denied(self):
        opened=self.open()
        response=self.worker(opened)
        for key,bad in [('phase','review'),('job_id','wrong'),('challenge','0'*64),('envelope_sha256','0'*64)]:
            modified=response|{key:bad}
            self.submit(opened,modified,code=2)
        self.cli('delegate-submit',opened['id'],body=b'{"job_id":"one","job_id":"two"}',code=2)
        self.cli('delegate-submit',opened['id'],body=b'{"number":1e999}',code=2)
        review=self.submit(opened,response)
        self.submit(opened,response,code=2)
        review_response=self.response(review,{'candidate_sha256':'0'*64,'verdict':'PASS'})
        self.submit(review,review_response,code=2)
        correct=self.response(review,{'candidate_sha256':review['envelope']['candidate_sha256'],'verdict':'PASS'})
        done=self.submit(review,correct)
        self.assertEqual(done['status'],'WAITING_APPROVAL')
        self.submit(review,correct,code=2)
        self.assertEqual(list(self.output.iterdir()),[])

    def test_cross_path_reviewer_reject_and_stale_source_never_create_job(self):
        opened=self.open()
        blocked=self.submit(opened,self.worker(opened,'private.py'),code=2)
        self.assertEqual(blocked['status'],'BLOCKED')
        opened=self.open()
        review=self.submit(opened,self.worker(opened))
        blocked=self.submit(review,self.response(review,{'candidate_sha256':review['envelope']['candidate_sha256'],
                                                         'verdict':'FAIL'}),code=2)
        self.assertEqual(blocked['status'],'BLOCKED')
        opened=self.open()
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a-b\n')
        self.submit(opened,self.worker(opened),code=2)
        with locked(self.state),connect(self.state) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)
        self.assertEqual(list(self.output.iterdir()),[])

    def test_final_durable_receipt_cannot_be_stripped_or_resealed(self):
        _,_,done=self.reviewed()
        plan=copy.deepcopy(done['plan'])
        plan.pop('delegation')
        plan['schema']='project-copy/v1'
        raw=canonical(plan)
        with locked(self.state),connect(self.state) as db,db:
            db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                       (raw.decode(),digest(raw),done['id']))
        self.cli('edit-run',done['id'],'--approval',done['approval'],code=2)
        self.assertEqual(list(self.output.iterdir()),[])

    def test_delegation_marker_survives_deleted_evidence_and_stripped_plan(self):
        _,_,done=self.reviewed()
        plan=copy.deepcopy(done['plan']); plan.pop('delegation'); plan['schema']='project-copy/v1'
        raw=canonical(plan)
        with locked(self.state),connect(self.state) as db,db:
            db.execute('DELETE FROM project_delegate_evidence WHERE job=?',(done['id'],))
            db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                       (raw.decode(),digest(raw),done['id']))
        self.cli('edit-run',done['id'],'--approval',done['approval'],code=2)
        self.assertEqual(list(self.output.iterdir()),[])

    def test_forged_packet_hash_and_consistent_seals_are_blocked(self):
        _,_,done=self.reviewed()
        plan=copy.deepcopy(done['plan']); receipt=plan['delegation']['worker']
        receipt['envelope_sha256']='0'*64
        normalized={'job_id':plan['delegation']['handoff_id'],'phase':'worker','challenge':receipt['challenge'],
                    'envelope_sha256':receipt['envelope_sha256'],'result':self.worker_result()}
        receipt['response_sha256']=digest(canonical(normalized))
        raw=canonical(plan); seal=digest(raw)
        with locked(self.state),connect(self.state) as db,db:
            db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',(raw.decode(),seal,done['id']))
            db.execute('UPDATE project_delegate_evidence SET plan_sha256=?,proof_sha256=? WHERE job=?',
                       (seal,digest(canonical(plan['delegation'])),done['id']))
        result=self.cli('edit-run',done['id'],'--approval',done['approval'],code=2)
        self.assertEqual(result['status'],'BLOCKED')
        self.assertEqual(list(self.output.iterdir()),[])

    def worker_result(self):
        return {'calls':[{'tool':'project.replace','arguments':
                          {'path':'calc.py','before':'return a+b','after':'return a*b'}}]}

    def test_final_review_storage_failure_rolls_back_job_and_phase(self):
        opened=self.open()
        review=self.submit(opened,self.worker(opened))
        response=self.response(review,{'candidate_sha256':review['envelope']['candidate_sha256'],'verdict':'PASS'})
        with locked(self.state),connect(self.state) as db,db:
            db.execute("CREATE TRIGGER fail_delegate BEFORE INSERT ON project_delegate_evidence BEGIN SELECT RAISE(ABORT,'fixture'); END;")
        self.submit(review,response,code=2)
        with locked(self.state),connect(self.state) as db,db:
            self.assertEqual(db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT stage FROM project_delegations WHERE id=?',(opened['id'],)).fetchone()[0],
                             'WAITING_REVIEW')
            db.execute('DROP TRIGGER fail_delegate')
        self.assertEqual(self.submit(review,response)['status'],'WAITING_APPROVAL')

    def test_oversized_review_packet_fails_closed_and_clarify_never_approves(self):
        padding='x'*3000
        (self.repo/'calc.py').write_text('def total(a,b):\n    # '+padding+'\n    return a+b\n')
        opened=self.open()
        response=self.response(opened,{'calls':[{'tool':'project.replace','arguments':
                               {'path':'calc.py','before':padding,'after':'y'*3000}}]})
        self.assertEqual(self.submit(opened,response,code=2)['status'],'BLOCKED')
        opened=self.open()
        result=self.submit(opened,self.response(opened,{'clarify':'Please narrow goal.'}),code=2)
        self.assertEqual(result['reason'],'DELEGATION_CLARIFICATION_REQUIRED')
        self.assertEqual(result['question_trust'],'untrusted_proposal')
        with locked(self.state),connect(self.state) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)

    def test_expiration_during_snapshot_recheck_cannot_commit_final_job(self):
        from unittest.mock import patch
        from ownerchef import project_delegate as delegate
        opened=self.open()
        review=self.submit(opened,self.worker(opened))
        response=self.response(review,{'candidate_sha256':review['envelope']['candidate_sha256'],'verdict':'PASS'})
        clock=[review['expires_at']-1]
        current=delegate._current
        def later(basis):
            result=current(basis)
            clock[0]=review['expires_at']+1
            return result
        with locked(self.state),connect(self.state) as db:
            with patch.object(delegate.time,'time',side_effect=lambda:clock[0]),patch.object(delegate,'_current',side_effect=later):
                with self.assertRaisesRegex(ValueError,'DELEGATION_PHASE_CHANGED'):
                    delegate.submit(db,review['id'],canonical(response))
            self.assertEqual(db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT stage FROM project_delegations WHERE id=?',(review['id'],)).fetchone()[0],
                             'WAITING_REVIEW')

    def test_credential_shaped_filename_is_never_exported(self):
        # A deliberately fake credential-shaped path exercises the heuristic.
        path='sk-'+'x'*24+'.py'
        (self.repo/path).write_text('def total(a,b):\n    return a+b\n')
        subprocess.run(['git','-C',str(self.repo),'add',path],check=True)
        result=self.cli('delegate-open',str(self.repo),'--output-dir',str(self.output),
                        '--file',path,'--function','total','--request','multiply a and b',code=2)
        self.assertNotIn(path,str(result))
        self.assertIn('POTENTIAL_SECRET',result['error'])

    def test_expired_handoff_and_oversized_input(self):
        opened=self.open()
        self.cli('delegate-submit',opened['id'],body=b'x'*12001,code=2)
        with locked(self.state),connect(self.state) as db,db:
            db.execute('UPDATE project_delegations SET expires=0 WHERE id=?',(opened['id'],))
        self.submit(opened,self.worker(opened),code=2)
        self.assertEqual(list(self.output.iterdir()),[])
