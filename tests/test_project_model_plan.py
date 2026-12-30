"""Explicit project proposal lane; no real model or remote endpoint is used."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from ownerchef import project_work as work, setup_wizard as setup
from ownerchef.store import state_root, locked, connect
from ownerchef.real_document import canonical, digest


class ModelPlanTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve(); self.repo=self.root/'repo'; self.repo.mkdir()
        self.out=self.root/'out'; self.out.mkdir()
        self.state=state_root(self.root/'state')
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        (self.repo/'private.py').write_text('SENTINEL_NOT_SELECTED = 42\n')
        (self.repo/'tests').mkdir()
        (self.repo/'tests/test_calc.py').write_text('import unittest\nfrom calc import total\nclass T(unittest.TestCase):\n    def test_total(self):\n        self.assertEqual(total(2,3),6)\n')
        subprocess.run(['git','-C',str(self.repo),'add','.'],check=True)
        self.cfg={'schema':setup.SCHEMA,'language':'en',
                  'models':{role:{'backend':'disabled'} for role in setup.ROLES},
                  'workspace':None,'project_policy':'approved-copy','network_enabled':False,
                  'automatic_api_fallback':False}
        self.cfg['pending_connections']={'code':{'backend':'local-endpoint','port':self.server(),
                                      'model':'fixture-model','status':'pending-adapter'}}
        setup.save_settings(self.state,self.cfg)
        self.settings=(self.state/setup.FILE).read_bytes()
        self.lock=locked(self.state); self.lock.__enter__(); self.addCleanup(self.lock.__exit__,None,None,None)
        self.conn=connect(self.state); self.db=self.conn.__enter__(); self.addCleanup(self.conn.__exit__,None,None,None)

    def server(self):
        owner=self
        self.calls=[]; self.previews=[]
        self.worker={'calls':[{'tool':'project.replace','arguments':{'path':'calc.py','before':'return a+b','after':'return a*b'}}]}
        self.review='PASS'; self.review_hash=None; self.message_extra={}; self.on_get=None; self.on_post=None; self.on_confirm=None; self.response_model='fixture-model'; self.redirect=False
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def reply(self,value):
                payload=json.dumps(value).encode()
                self.send_response(200); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(payload))); self.end_headers(); self.wfile.write(payload)
            def do_GET(self):
                owner.calls.append(('GET',self.path,None))
                if owner.on_get: owner.on_get()
                self.reply({'data':[{'id':'fixture-model'}]})
            def do_POST(self):
                body=self.rfile.read(int(self.headers['Content-Length']))
                owner.calls.append(('POST',self.path,body))
                if owner.on_post: owner.on_post()
                if owner.redirect:
                    self.send_response(302); self.send_header('Location','http://127.0.0.1:1/rejected')
                    self.send_header('Content-Length','0'); self.end_headers(); return
                packet=json.loads(json.loads(body)['messages'][1]['content'])
                value=owner.worker if 'source' in packet else {'candidate_sha256':owner.review_hash or packet['candidate_sha256'],'verdict':owner.review}
                self.reply({'model':owner.response_model,'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps(value)}|owner.message_extra}]})
        httpd=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        t=threading.Thread(target=httpd.serve_forever,daemon=True); t.start()
        self.addCleanup(httpd.server_close);self.addCleanup(t.join,2);self.addCleanup(httpd.shutdown)
        return httpd.server_port

    def plan(self, choices=('YES','YES')):
        replies=iter(choices)
        def confirm(phase,profile,body):
            self.previews.append((phase,profile,body))
            if self.on_confirm: self.on_confirm(phase)
            return next(replies)
        return work.model_plan(self.db,self.state,self.repo,self.out,['calc.py'],'make total multiply',
                              function='total',confirm=confirm)

    def test_separate_review_then_copy_and_actual_test(self):
        p=self.plan()
        self.assertEqual(p['status'],'WAITING_APPROVAL')
        self.assertFalse(p['execution_authority'])
        self.assertEqual([c[0] for c in self.calls],['GET','POST','GET','POST'])
        self.assertEqual([p[0] for p in self.previews],['worker','review'])
        self.assertEqual([p[2] for p in self.previews],[c[2] for c in self.calls if c[0]=='POST'])
        self.assertTrue(all(b'SENTINEL_NOT_SELECTED' not in p[2] and str(self.repo).encode() not in p[2]
                            for p in self.previews))
        self.assertEqual((self.state/setup.FILE).read_bytes(),self.settings)
        self.assertFalse(list(self.out.iterdir()))
        proof=p['plan']['proposal_backend']
        self.assertEqual(proof['review_kind'],'separate_request_same_profile')
        self.assertFalse(proof['independent_model_verified'])
        self.assertNotIn('codex_sol',p['plan'])
        self.assertNotIn('thread_id',proof['worker'])
        self.assertIsNone(proof['worker']['usage'])
        self.assertNotEqual(proof['worker']['invocation_id'],proof['review']['invocation_id'])
        self.assertEqual(proof['worker']['request_sha256'],digest(self.previews[0][2]))
        self.assertEqual(proof['review']['request_sha256'],digest(self.previews[1][2]))
        with self.assertRaises(ValueError): work.run(self.db,p['id'],'wrong')
        copy=work.run(self.db,p['id'],p['approval'])
        self.assertEqual(copy['status'],'VERIFIED_COPY'); self.assertFalse(copy['receipt']['executed'])
        self.assertIn('return a+b',(self.repo/'calc.py').read_text())
        self.assertIn('return a*b',(Path(copy['receipt']['artifact'])/'calc.py').read_text())
        with self.assertRaises(ValueError): work.test_run(self.db,p['id'],copy['test_approval'])
        tested=work.test_run(self.db,p['id'],copy['test_approval'],trusted=True)
        self.assertEqual(tested['status'],'TESTS_PASSED')
        self.assertEqual(tested['test_receipt']['passed'],1)

    def test_worker_decline_no_network_or_approval(self):
        p=self.plan(('NO',)); self.assertEqual(p['status'],'CANCELLED')
        self.assertFalse(self.calls); self.assertNotIn('approval',p)

    def test_review_decline_cannot_approve_copy(self):
        p=self.plan(('YES','NO')); self.assertEqual(p['status'],'BLOCKED')
        self.assertEqual([c[0] for c in self.calls],['GET','POST'])
        self.assertIsNone(p['approval']); self.assertFalse(p['plan']['changes'])
        self.assertFalse(list(self.out.iterdir()))

    def test_wrong_path_blocks_without_review(self):
        self.worker['calls'][0]['arguments']['path']='private.py'
        p=self.plan(('YES',)); self.assertEqual(p['status'],'BLOCKED')
        self.assertEqual([c[0] for c in self.calls],['GET','POST'])
        self.assertFalse(p['plan']['changes'])

    def test_failed_review_has_no_approval(self):
        self.review='FAIL'; p=self.plan()
        self.assertEqual(p['status'],'BLOCKED'); self.assertIsNone(p['approval'])
        self.assertFalse(p['plan']['changes'])

    def test_receipt_tamper_detected_even_with_updated_plan_seal(self):
        p=self.plan(); plan=p['plan']; plan['proposal_backend']['worker']['request_sha256']='a'*64
        with self.db:
            self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                            (canonical(plan).decode(),digest(canonical(plan)),p['id']))
        with self.assertRaises(ValueError): work.run(self.db,p['id'],p['approval'])
        self.assertFalse(list(self.out.iterdir()))

    def test_wrong_review_hash_rejected(self):
        self.review_hash='a'*64; p=self.plan()
        self.assertEqual(p['status'],'BLOCKED'); self.assertFalse(p['plan']['changes'])

    def test_tool_calls_rejected_even_if_text_valid(self):
        self.message_extra={'tool_calls':[{'id':'injected'}]}
        p=self.plan(('YES',)); self.assertEqual(p['status'],'BLOCKED')
        self.assertEqual([c[0] for c in self.calls],['GET','POST'])

    def test_stale_source_during_preflight_prevents_post(self):
        self.on_get=lambda:(self.repo/'calc.py').write_text('def total(a,b):\n    return a-b\n')
        p=self.plan(('YES',)); self.assertEqual(p['status'],'BLOCKED')
        self.assertEqual([c[0] for c in self.calls],['GET'])
        self.assertFalse(list(self.out.iterdir()))

    def test_missing_proof_cannot_approve(self):
        p=self.plan(); plan=p['plan']; del plan['proposal_backend']
        with self.db:
            self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                            (canonical(plan).decode(),digest(canonical(plan)),p['id']))
        with self.assertRaises(ValueError): work.run(self.db,p['id'],p['approval'])

    def test_declined_second_scope_has_no_job_or_network(self):
        with self.assertRaises(ValueError):
            work.model_plan(self.db,self.state,self.repo,self.out,['calc.py','private.py'],'change',
                            function='total',confirm=lambda *args:'YES')
        self.assertFalse(self.calls)

    def test_double_marker_downgrade_cannot_approve(self):
        p=self.plan(); plan=p['plan']; del plan['proposal_backend']; plan['schema']='project-copy/v1'
        with self.db:
            self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                            (canonical(plan).decode(),digest(canonical(plan)),p['id']))
        with self.assertRaises(ValueError): work.run(self.db,p['id'],p['approval'])
        self.assertFalse(list(self.out.iterdir()))

    def test_model_plan_failed_copy_cannot_cross_into_improvement_or_repair(self):
        from ownerchef import project_improve
        self.worker['calls'][0]['arguments']['after']='return a-b'
        p=self.plan(); copied=work.run(self.db,p['id'],p['approval'])
        tested=work.test_run(self.db,p['id'],copied['test_approval'],trusted=True)
        self.assertEqual(tested['status'],'TESTS_FAILED')
        inferences=[]
        def infer(raw):
            inferences.append(raw); return '{}'
        with self.assertRaises(ValueError):
            work.repair_plan(self.db,p['id'],['calc.py'],'repair',infer=infer)
        with self.assertRaises(ValueError):
            project_improve.improve(self.db,from_job=p['id'],request='repair',infer=infer,
                                    trusted=True,approve=True,auto=True)
        self.assertFalse(inferences)

    def change_settings(self):
        changed=json.loads(self.settings); changed['language']='ko'
        (self.state/setup.FILE).write_text(json.dumps(changed),encoding='utf-8')

    def test_stale_settings_at_all_pre_post_consent_boundaries(self):
        for location,expected in [('worker-consent',[]),('worker-get',['GET']),
                                  ('review-consent',['GET','POST']),('review-get',['GET','POST','GET'])]:
            with self.subTest(location=location):
                (self.state/setup.FILE).write_bytes(self.settings); self.calls.clear(); self.previews.clear()
                self.on_get=None; self.on_confirm=None
                if location.endswith('consent'):
                    phase=location.split('-')[0]
                    self.on_confirm=lambda observed: self.change_settings() if observed==phase else None
                else:
                    count=1 if location=='worker-get' else 3
                    self.on_get=lambda: self.change_settings() if len(self.calls)==count else None
                p=self.plan(); self.assertEqual(p['status'],'BLOCKED')
                self.assertEqual([c[0] for c in self.calls],expected)
                self.assertIsNone(p['approval'])

    def test_stale_source_after_worker_post_prevents_review(self):
        self.on_post=lambda:(self.repo/'calc.py').write_text('def total(a,b):\n    return a-b\n')
        p=self.plan(('YES',)); self.assertEqual(p['status'],'BLOCKED')
        self.assertEqual([c[0] for c in self.calls],['GET','POST'])

    def test_redirect_and_wrong_response_model_do_not_review(self):
        for redirect,model in ((True,'fixture-model'),(False,'other')):
            with self.subTest(redirect=redirect):
                self.calls.clear(); self.redirect=redirect; self.response_model=model
                p=self.plan(('YES',)); self.assertEqual(p['status'],'BLOCKED')
                self.assertEqual([c[0] for c in self.calls],['GET','POST'])

    def test_invalid_worker_metadata_or_count_even_with_resealed_ledger(self):
        p=self.plan(); original=p['plan']
        mutations=[('backend','invalid'),('model','other'),('role','chat'),('endpoint','http://example.invalid'),
                   ('profile_sha256','a'*64),('invocation_id','bad'),('started_ns',False),
                   ('usage',{'prompt_tokens':-1}),('model_input_bytes',True)]
        for key,value in mutations:
            with self.subTest(key=key):
                plan=json.loads(json.dumps(original))
                if key=='model_input_bytes': plan[key]=value
                else: plan['proposal_backend']['worker'][key]=value
                seal=digest(canonical(plan))
                with self.db:
                    self.db.execute('UPDATE project_jobs SET plan=?,seal=? WHERE id=?',
                                    (canonical(plan).decode(),seal,p['id']))
                    self.db.execute('UPDATE project_proposal_evidence SET plan_sha256=?,proof_sha256=? WHERE job=?',
                                    (seal,digest(canonical(plan['proposal_backend'])),p['id']))
                with self.assertRaises(ValueError): work.status(self.db,p['id'])

    def test_credential_shaped_model_identifier_not_sent(self):
        changed=json.loads(self.settings)
        changed['pending_connections']['code']['model']='sk-SYNTHETICFAKE123456789012345'
        (self.state/setup.FILE).write_text(json.dumps(changed),encoding='utf-8')
        with self.assertRaises(ValueError): self.plan(('YES',))
        self.assertFalse(self.calls); self.assertFalse(self.previews)
