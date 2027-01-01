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

    def checked_job(self, body):
        from ownerchef import project_work as work
        (self.repo/'tests/test_calc.py').write_text(
            'import unittest\nclass T(unittest.TestCase):\n    def test_calc(self):\n        '+body+'\n')
        p=self.plan()
        copy=work.run(self.db,p['id'],p['approval'])
        return work.test_run(self.db,p['id'],copy['test_approval'],trusted=True)

    def test_gate_skipped_or_empty_is_unverified_and_cannot_trigger_repair(self):
        from ownerchef import project_work as work
        for body in ['self.skipTest("no fixture")', 'pass\n    test_calc = None',
                     'with self.subTest(n=1): self.skipTest("no fixture")']:
            with self.subTest(body=body):
                job=self.checked_job(body)
                self.assertEqual(job['status'],'TESTS_UNVERIFIED')
                self.assertEqual(work.status(self.db,job['id'])['status'],'TESTS_UNVERIFIED')
                with self.assertRaises(ValueError):
                    work.repair_options(self.db,job['id'])

    def test_gate_standard_output_cannot_override_real_result(self):
        job=self.checked_job('self.assertEqual(2+2,4); print("Ran 0 tests in last batch")')
        self.assertEqual(job['status'],'TESTS_PASSED')
        self.assertEqual(job['test_receipt']['reported_tests'],1)
        self.assertIn('Ran 0 tests in last batch',job['test_receipt']['output_tail'])

    def test_gate_mixed_skips_count_actual_successes(self):
        job=self.checked_job('self.skipTest("no fixture")\n    def test_ok(self): self.assertTrue(True)')
        self.assertEqual(job['status'],'TESTS_PASSED')
        proof=job['test_receipt']
        self.assertEqual((proof.get('passed'),proof.get('skipped')),(1,1))

    def test_gate_early_exit_without_runner_result_is_blocked(self):
        job=self.checked_job('import os; print("Ran 1 test in 0.1s",flush=True); os._exit(0)')
        self.assertEqual(job['status'],'BLOCKED')

    def test_gate_damaged_receipt_revokes_success(self):
        from ownerchef import project_work as work
        for replacement in (None, 'broken', '{}', 'changed log'):
            with self.subTest(replacement=replacement):
                job=self.checked_job('self.assertTrue(True)')
                self.assertEqual(job['status'],'TESTS_PASSED')
                if replacement=='changed log':
                    replacement=json.dumps(job['test_receipt'] | {'output_tail':'changed'})
                with self.db:
                    self.db.execute('UPDATE project_jobs SET test_receipt=? WHERE id=?',(replacement,job['id']))
                state=work.status(self.db,job['id'])
                self.assertEqual(state['status'],'BLOCKED')
                self.assertIsNone(state['test_receipt'])

    def test_gate_changed_failure_log_cannot_be_used_for_repair(self):
        from ownerchef import project_work as work
        job=self.checked_job('self.fail("initial")')
        self.assertEqual(job['status'],'TESTS_FAILED')
        with self.db:
            self.db.execute('UPDATE project_jobs SET test_receipt=? WHERE id=?',
                            (json.dumps(job['test_receipt'] | {'output_tail':'unrelated'}),job['id']))
        with self.assertRaises(ValueError):
            work.repair_options(self.db,job['id'])

    def test_gate_ctrl_c_stops_test_group_and_records_interruption(self):
        self._interrupt_test_group(inherited_ignored=False)

    def test_gate_explicit_interrupt_works_even_if_launcher_ignores_sigint(self):
        self._interrupt_test_group(inherited_ignored=True)

    def _interrupt_test_group(self, *, inherited_ignored):
        import os
        import signal
        import sys
        import time
        from ownerchef import project_work as work
        marker=self.root/'started'
        child_ready=self.root/'child-ready'
        release=self.root/'release'
        late=self.root/'late'
        # The descendant must be live before interrupt; neither process exits
        # normally until the parent releases this fixture (or its safety timeout).
        child=(f"import os,time,pathlib\nready=pathlib.Path({str(child_ready)!r})\n"
               f"release=pathlib.Path({str(release)!r})\nlate=pathlib.Path({str(late)!r})\n"
               "tmp=ready.with_suffix('.tmp'); tmp.write_text(str(os.getpid())); tmp.replace(ready)\n"
               "deadline=time.monotonic()+20\n"
               "while not release.exists() and time.monotonic()<deadline: time.sleep(.01)\n"
               "if release.exists(): late.touch()\n")
        (self.repo/'tests/test_calc.py').write_text(
            'import unittest,subprocess,sys,pathlib,time,os\nclass T(unittest.TestCase):\n'
            '    def test_wait(self):\n'
            f'        child=subprocess.Popen([sys.executable,"-c",{child!r}])\n'
            f'        ready=pathlib.Path({str(child_ready)!r})\n'
            '        deadline=time.monotonic()+12\n'
            '        while not ready.exists() and time.monotonic()<deadline: time.sleep(.01)\n'
            '        self.assertTrue(ready.exists())\n'
            f'        marker=pathlib.Path({str(marker)!r})\n'
            "        tmp=marker.with_suffix('.tmp'); tmp.write_text(str(os.getpid())); tmp.replace(marker)\n"
            f'        release=pathlib.Path({str(release)!r})\n'
            '        deadline=time.monotonic()+15\n'
            '        while not release.exists() and time.monotonic()<deadline: time.sleep(.01)\n'
            '        self.assertTrue(release.exists())\n'
            '        self.assertEqual(child.wait(timeout=3),0)\n')
        state=state_root(self.root/'interrupt')
        with locked(state),connect(state) as db:
            changes={'calls':[{'tool':'project.replace','arguments':{
                'path':'calc.py','before':'return a+b','after':'return a*b'}}]}
            p=work.create(db,self.repo,self.out,['calc.py'],'fix',infer=lambda _:json.dumps(changes))
            copy=work.run(db,p['id'],p['approval'])
        # exec preserves SIG_IGN (e.g. a non-interactive shell's background job).
        # Explicit SIG_DFL gives the foreground control case regardless of the test launcher.
        disposition='SIG_IGN' if inherited_ignored else 'SIG_DFL'
        launch=(f'import os,signal,sys; signal.signal(signal.SIGINT,signal.{disposition}); '
                'os.execv(sys.executable,[sys.executable,*sys.argv[1:]])')
        cmd=[sys.executable,'-B','-c',launch,'-B',str(Path(__file__).resolve().parents[1]/'blusil'),
             '--state',str(state),'project','test-run',p['id'],'--approval',copy['test_approval'],
             '--trust-project-code']
        with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
            try:
                deadline=time.monotonic()+8
                while not marker.exists() and proc.poll() is None and time.monotonic()<deadline:
                    time.sleep(.01)
                self.assertTrue(marker.exists(),'test runner never reached the ready gate')
                self.assertTrue(child_ready.exists(),'descendant never reached the ready gate')
                self.assertFalse(release.exists())
                self.assertIsNone(proc.poll())
                runner_pid=int(marker.read_text()); child_pid=int(child_ready.read_text())
                self.assertEqual(os.getpgid(child_pid),runner_pid)
                self.assertNotEqual(os.getpgid(proc.pid),runner_pid)
                os.kill(proc.pid,signal.SIGINT)
                try:
                    out,err=proc.communicate(timeout=4)
                except subprocess.TimeoutExpired:
                    # Release only after observing failed delivery/handling; this
                    # terminates a broken fixture without leaving its child behind.
                    release.touch()
                    out,err=proc.communicate(timeout=6)
                self.assertEqual(proc.returncode,130,(out,err))
                self.assertNotIn(b'TESTS_PASSED',out)
            finally:
                release.touch()
        # A surviving child would observe the release and write late. Poll the
        # actual child PID as well; a zombie, if not yet reaped by init, is dead.
        deadline=time.monotonic()+2
        while True:
            try:
                live=subprocess.run(['ps','-p',str(child_pid),'-o','stat='],capture_output=True,text=True).stdout.strip()
            except (FileNotFoundError, PermissionError):
                # Some hosts prohibit launching ps. Require the exact child PID
                # to disappear there, retaining the late-write and receipt checks.
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    live=''
                else:
                    live='present'
            if not live or live.startswith('Z') or time.monotonic()>=deadline:
                break
            time.sleep(.02)
        self.assertTrue(not live or live.startswith('Z'),f'test descendant still alive: {live}')
        self.assertFalse(late.exists())
        with locked(state),connect(state) as db:
            job=work.status(db,p['id'])
            self.assertEqual((job['status'],job['reason']),('BLOCKED','TEST_INTERRUPTED'))
            self.assertIsNone(job['test_receipt'])
            self.assertIsNone(db.execute('SELECT 1 FROM project_test_evidence WHERE job=?',(p['id'],)).fetchone())
            with self.assertRaises(ValueError):
                work.test_run(db,p['id'],copy['test_approval'],trusted=True)

    def test_cli_interrupt_handler_is_restored_and_custom_handler_unchanged(self):
        import signal
        from types import SimpleNamespace
        from unittest.mock import patch
        from ownerchef import project_work as work
        state=state_root(self.root/'signal-scope')
        args=SimpleNamespace(project_action='test-run',state=state,id='fixture',approval='unused',trust_project_code=True)
        initial=signal.getsignal(signal.SIGINT)
        def custom(*_):
            pass
        try:
            for previous,expected in ((signal.SIG_IGN,signal.default_int_handler),(custom,custom)):
                with self.subTest(previous=previous):
                    signal.signal(signal.SIGINT,previous)
                    def interrupt(*_,**__):
                        self.assertIs(signal.getsignal(signal.SIGINT),expected)
                        raise KeyboardInterrupt
                    with patch.object(work,'test_run',side_effect=interrupt),self.assertRaises(KeyboardInterrupt):
                        work.cli(args)
                    self.assertIs(signal.getsignal(signal.SIGINT),previous)
            signal.signal(signal.SIGINT,signal.SIG_IGN)
            args.project_action='edit-status'
            def status(*_):
                self.assertIs(signal.getsignal(signal.SIGINT),signal.SIG_IGN)
                return {'status':'FIXTURE'}
            with patch.object(work,'status',side_effect=status):
                self.assertEqual(work.cli(args),{'status':'FIXTURE'})
        finally:
            signal.signal(signal.SIGINT,initial)

    def _large_local_fixture(self):
        # Complete, unique, independently editable functions whose combined
        # JSON packet, including scope metadata, exceeds the existing 8k cap.
        padding = "".join("    # " + ("x" * 120) + "\n" for _ in range(29))
        (self.repo/"calc.py").write_text("def total(a,b):\n" + padding + "    return a+b\n" + "#"*600 + "\n")
        (self.repo/"label.py").write_text("def label():\n" + padding + '    return "old"\n' + '#' * 600 + '\n')
        (self.repo/"tests/test_calc.py").write_text(
            'import unittest\nfrom calc import total\nfrom label import label\n'
            'class T(unittest.TestCase):\n    def test_total(self):\n'
            '        self.assertEqual(total(2,3),6)\n'
            '        self.assertEqual(label(),"new")\n')
        return ['calc.py','label.py'], ['calc.py=total','label.py=label']

    def test_independent_large_local_proposals_are_bounded_and_verified(self):
        from ownerchef import project_work as work
        paths, functions = self._large_local_fixture()
        seen = []
        def infer(payload):
            self.assertLessEqual(len(payload),8000)
            packet=json.loads(payload)
            self.assertEqual(len(packet['project_edit_scope']),1)
            entry=packet['project_edit_scope'][0]
            path=entry['path']
            seen.append((path,len(payload)))
            from ownerchef import project_scope
            self.assertEqual(entry['source'].encode(),project_scope.window(
                (self.repo/path).read_bytes(),entry['scope']))
            self.assertIn('x'*120,entry['source'])
            before,after=('return a+b','return a*b') if path=='calc.py' else ('"old"','"new"')
            self.assertIn(before,entry['source'])
            return json.dumps({'calls':[{'tool':'project.replace','arguments':
                              {'path':path,'before':before,'after':after}}]})
        with self.assertRaisesRegex(ValueError,'project edit input budget exceeded'):
            work.create(self.db,self.repo,self.out,paths,'update total and label',
                        infer=infer)
        self.assertEqual(seen,[])
        job=work.create(self.db,self.repo,self.out,paths,'update total and label',
                        infer=infer,independent=True,file_functions=functions)
        self.assertEqual(job['status'],'WAITING_APPROVAL')
        self.assertEqual([path for path,_ in seen],paths)
        self.assertEqual(job['plan']['model_input_bytes'],sum(size for _,size in seen))
        self.assertFalse(job['plan']['local_batch']['independent_model_verified'])
        self.assertEqual(job['plan']['local_batch']['snapshot_sha256'],job['plan']['snapshot_sha256'])
        result=work.run(self.db,job['id'],job['approval'])
        self.assertEqual(result['status'],'VERIFIED_COPY')
        self.assertEqual(work.test_run(self.db,job['id'],result['test_approval'],
                                      trusted=True)['status'],'TESTS_PASSED')
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())

    def test_independent_large_local_proposals_reject_dependency_and_cross_path(self):
        from ownerchef import project_work as work
        paths, functions=self._large_local_fixture()
        calc=self.repo/'calc.py'
        original=calc.read_text()
        calc.write_text('from label import label\n'+original)
        calls=[]
        def infer(payload):
            calls.append(payload)
            return json.dumps({'calls':[{'tool':'project.replace','arguments':
                              {'path':'label.py','before':'"old"','after':'"new"'}}]})
        with self.assertRaisesRegex(ValueError,'LOCAL_BATCH_DEPENDENCY'):
            work.create(self.db,self.repo,self.out,paths,'update total and label',
                        infer=infer,independent=True,file_functions=functions)
        self.assertEqual(calls,[])
        calc.write_text(original)
        with self.assertRaisesRegex(ValueError,'PROJECT_SCOPE_DENIED'):
            work.create(self.db,self.repo,self.out,paths,'update total and label',
                        infer=infer,independent=True,file_functions=functions)
        self.assertEqual(len(calls),1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)

    def test_independent_large_local_proposals_stop_on_clarify_or_stale_snapshot(self):
        from ownerchef import project_work as work
        paths,functions=self._large_local_fixture()
        seen=[]
        def infer(payload):
            entry=json.loads(payload)['project_edit_scope'][0]
            seen.append(entry['path'])
            if entry['path']=='label.py':
                return json.dumps({'clarify':'A separate dependency is required.'})
            return json.dumps({'calls':[{'tool':'project.replace','arguments':
                              {'path':'calc.py','before':'return a+b','after':'return a*b'}}]})
        result=work.create(self.db,self.repo,self.out,paths,'update total and label',
                           infer=infer,independent=True,file_functions=functions)
        self.assertEqual(result['status'],'CLARIFY')
        self.assertEqual(seen,paths)
        self.assertEqual(self.db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)
        seen.clear()
        def stale(payload):
            result=infer(payload)
            file=self.repo/'label.py'
            file.write_text(file.read_text()+'# modified\n')
            return result
        with self.assertRaisesRegex(ValueError,'STALE_PROJECT_SNAPSHOT'):
            work.create(self.db,self.repo,self.out,paths,'update total and label',
                        infer=stale,independent=True,file_functions=functions)
        self.assertEqual(seen,['calc.py'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM project_jobs').fetchone()[0],0)

    def test_independent_large_local_proposal_evidence_cannot_be_stripped_or_resealed(self):
        from ownerchef import project_work as work
        paths,functions=self._large_local_fixture()
        def infer(payload):
            path=json.loads(payload)['project_edit_scope'][0]['path']
            before,after=('return a+b','return a*b') if path=='calc.py' else ('"old"','"new"')
            return json.dumps({'calls':[{'tool':'project.replace','arguments':
                              {'path':path,'before':before,'after':after}}]})
        for mutation in ('strip','proof_hash','delete_binding','packet_hash'):
            with self.subTest(mutation=mutation):
                job=work.create(self.db,self.repo,self.out,paths,'update total and label',
                                infer=infer,independent=True,file_functions=functions)
                with self.db:
                    if mutation=='strip':
                        plan=job['plan'].copy()
                        del plan['local_batch']
                        raw=work.canonical(plan)
                        self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                                        (raw.decode(),work.digest(raw),job['id']))
                    elif mutation=='proof_hash':
                        self.db.execute("UPDATE project_local_batch_evidence SET proof_sha256=? WHERE job=?",
                                        ('0'*64,job['id']))
                    elif mutation=='delete_binding':
                        self.db.execute("DELETE FROM project_local_batch_evidence WHERE job=?",(job['id'],))
                    else:
                        # Even a consistent seal and separate binding cannot
                        # make a fabricated packet fingerprint valid.
                        plan=job['plan']
                        plan['local_batch']['packets'][0]['packet_sha256']='0'*64
                        raw=work.canonical(plan)
                        seal=work.digest(raw)
                        self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                                        (raw.decode(),seal,job['id']))
                        self.db.execute('UPDATE project_local_batch_evidence SET plan_sha256=?,proof_sha256=? WHERE job=?',
                                        (seal,work.digest(work.canonical(plan['local_batch'])),job['id']))
                if mutation=='packet_hash':
                    self.assertEqual(work.run(self.db,job['id'],job['approval'])['status'],'BLOCKED')
                else:
                    with self.assertRaisesRegex(ValueError,'LOCAL_BATCH_EVIDENCE_MISMATCH'):
                        work.run(self.db,job['id'],job['approval'])
        self.assertEqual(list(self.out.iterdir()),[])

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
