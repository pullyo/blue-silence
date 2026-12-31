"""Offline provider-first setup fixtures. Fake executable is never run."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

from ownerchef import quick_setup,setup_wizard as S

class QuickSetupTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve();self.state=self.root/'state'
        self.repo=self.root/'project';self.repo.mkdir();(self.repo/'sub').mkdir()
        subprocess.run(['git','init','-q',str(self.repo)],check=True,capture_output=True)
        (self.repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        subprocess.run(['git','-C',str(self.repo),'add','calc.py'],check=True)
        self.out=self.root/'output';self.out.mkdir()
        self.fake=self.root/'codex';self.marker=self.root/'ran'
        self.fake.write_text('#!/bin/sh\ntouch '+str(self.marker)+'\nexit 99\n');self.fake.chmod(0o700)
        self.link=self.root/'codex-link';self.link.symlink_to(self.fake)
        self.text=[];self.which=Mock(return_value=str(self.link))
        env=patch.dict(os.environ,{'PATH':str(self.root)+os.pathsep+os.environ['PATH']});env.start();self.addCleanup(env.stop)
    def wizard(self,entries,state=None,**kw):
        it=iter(entries)
        def ask(label):self.text.append(label);return next(it,None)
        return quick_setup.run(state or self.state,ask=ask,say=self.text.append,
            which=self.which,cwd=self.repo/'sub',interactive=False,**kw)
    def codex(self,consent='YES'):
        return ['2','1','1',consent]
    def workspace(self,entries):
        it=iter(entries)
        return quick_setup.configure_workspace(self.state,ask=lambda label:(self.text.append(label),next(it,None))[1],say=self.text.append,cwd=self.repo/'sub')
    def test_codex_canonical_path_deferred_workspace(self):
        with patch.object(S,'discover_models',side_effect=AssertionError('model scan')),patch('ownerchef.codex_sol.CodexTransport.authenticate',side_effect=AssertionError('auth')):
            cfg=self.wizard(self.codex())['settings']
        self.assertEqual(cfg['models']['code'],{'backend':'codex-sol','executable':str(self.fake),'model':'gpt-6.2-sol'})
        self.assertIsNone(cfg['workspace'])
        self.assertEqual(cfg['project_policy'],'plan-only');self.assertFalse(cfg['network_enabled']);self.assertFalse(cfg['automatic_api_fallback'])
        self.assertTrue(all(cfg['models'][r]=={'backend':'disabled'} for r in ('chat','document','reasoning')))
        self.assertEqual(cfg,S.load_settings(self.state));self.assertFalse(self.marker.exists());joined='\n'.join(self.text)
        self.assertNotIn('MLX Python',joined);self.assertNotIn('사쿠',joined);self.assertIn('medium',joined);self.assertIn('미확인',joined)
        cfg=self.workspace(['',str(self.out),'1','YES'])
        self.assertEqual(cfg['workspace'],{'root':str(self.repo),'output':str(self.out)})
    def test_demo_neither_executable_nor_model(self):
        self.which.side_effect=AssertionError('executable lookup')
        with patch.object(S,'discover_models',side_effect=AssertionError('model scan')):
            cfg=self.wizard(['1','2','YES'])['settings']
        self.assertEqual(cfg['models'],{role:{'backend':'disabled'} for role in S.ROLES});self.assertIsNone(cfg['workspace']);self.assertEqual(cfg['project_policy'],'plan-only')
        self.assertIn('/demo','\n'.join(self.text))
    def test_decline_existing_config_and_new_cancel(self):
        self.assertEqual(self.wizard(self.codex(consent='NO'))['status'],'CANCELLED');self.assertFalse(self.state.exists())
        old=self.wizard(self.codex())['settings'];before=(self.state/'settings.json').read_bytes()
        self.assertEqual(self.wizard(['1','2','NO'])['status'],'CANCELLED');self.assertEqual((self.state/'settings.json').read_bytes(),before)
        cfg=self.wizard(['1','2','YES'])['settings'];self.assertEqual(cfg,old|{'language':'en'})
    def test_workspace_invalid_root_and_output_reprompt_then_decline(self):
        self.wizard(self.codex());before=(self.state/'settings.json').read_bytes()
        self.assertIsNone(self.workspace([str(self.repo/'sub'),str(self.repo),str(self.repo/'sub'),str(self.out),'1','NO']))
        self.assertEqual((self.state/'settings.json').read_bytes(),before)
        self.assertIn('루트를 선택', '\n'.join(self.text));self.assertIn('프로젝트 밖', '\n'.join(self.text))
        self.assertFalse(self.marker.exists())
    def test_workspace_invalid_cwd_no_guess_and_explicit_root(self):
        self.wizard(self.codex());it=iter([str(self.repo),str(self.out),'2','YES'])
        prompts=[]
        cfg=quick_setup.configure_workspace(self.state,ask=lambda s:(prompts.append(s),next(it,None))[1],say=lambda _:None,cwd=self.root)
        self.assertEqual(cfg['workspace']['root'],str(self.repo))
        self.assertNotIn(' [',prompts[0]);self.assertFalse(self.marker.exists())
    def test_invalid_missing_or_nonexec_codex_never_runs(self):
        for candidate in (None,str(self.root/'missing')):
            self.which.return_value=candidate
            self.assertEqual(self.wizard(['2','1','2','quit'])['status'],'CANCELLED')
        self.assertFalse(self.state.exists());self.assertFalse(self.marker.exists())
    def test_path_changed_during_model_choice_rejected_before_preview(self):
        other=self.root/'other';other.write_text('#!/bin/sh\nexit 99\n');other.chmod(0o700)
        it=iter(['2','1','1','quit'])
        def ask(label):
            value=next(it)
            if label.startswith('지원 모델 선택'):self.which.return_value=str(other)
            return value
        result=quick_setup.run(self.state,ask=ask,say=self.text.append,which=self.which,interactive=False)
        self.assertEqual(result['status'],'CANCELLED');self.assertFalse(self.state.exists())
        self.assertNotIn('아직 적용하지 않았습니다.', '\n'.join(self.text))
    def test_path_changed_during_preview_rejected_before_save(self):
        other=self.root/'other';other.write_text('#!/bin/sh\nexit 99\n');other.chmod(0o700)
        old=self.wizard(self.codex())['settings'];before=(self.state/'settings.json').read_bytes();it=iter(self.codex()+['quit'])
        def ask(label):
            value=next(it)
            if value=='YES':self.link.unlink();self.link.symlink_to(other)
            return value
        result=quick_setup.run(self.state,ask=ask,say=lambda _:None,which=self.which,cwd=self.repo/'sub',interactive=False)
        self.assertEqual(result['status'],'CANCELLED')
        self.assertEqual((self.state/'settings.json').read_bytes(),before);self.assertEqual(S.load_settings(self.state),old);self.assertFalse(self.marker.exists())
    def test_workspace_stale_after_preview_rejected_before_save(self):
        self.wizard(self.codex());before=(self.state/'settings.json').read_bytes()
        it=iter([str(self.repo),str(self.out),'1','YES'])
        def ask(label):
            value=next(it)
            if value=='YES':self.out.rename(self.root/'moved');self.out.symlink_to(self.repo,target_is_directory=True)
            return value
        with self.assertRaises(ValueError):quick_setup.configure_workspace(self.state,ask=ask,say=lambda _:None)
        self.assertEqual((self.state/'settings.json').read_bytes(),before)
    def test_existing_legacy_and_pending_preserved(self):
        old=self.wizard(self.codex())['settings'];old['models']['chat']={'backend':'local','python':str(self.fake),'model':str(self.root/'Saku-fixture')}
        old['pending_connections']={'document':{'backend':'local-endpoint','port':8123,'model':'fixture','status':'pending-adapter'}}
        old['project_policy']='strong-isolation-pending';old['workspace']={'root':str(self.repo),'output':str(self.out)};S.save_settings(self.state,old)
        cfg=self.wizard(self.codex())['settings']
        self.assertEqual(cfg,old);self.assertFalse(self.marker.exists())
    def test_stale_state_cannot_override(self):
        old=self.wizard(self.codex())['settings'];it=iter(['1','2','YES'])
        def ask(label):
            x=next(it)
            if x=='YES':S.save_settings(self.state,old|{'project_policy':'strong-isolation-pending'})
            return x
        self.assertRaises(ValueError,quick_setup.run,self.state,ask=ask,say=lambda _:None)
        self.assertEqual(S.load_settings(self.state)['project_policy'],'strong-isolation-pending')
    def test_advanced_route_uses_selected_language_no_new_legacy(self):
        entries=['2','3','','','','','','','','','YES']
        cfg=self.wizard(entries)['settings'];self.assertEqual(cfg['models']['chat'],{'backend':'disabled'})
        text='\n'.join(self.text);self.assertNotIn('사쿠',text);self.assertIn('models connect-local chat',text);self.assertNotIn('Codex CLI · 연결 준비',text)
    def test_actual_cli_setup_and_show(self):
        cli=Path(__file__).resolve().parents[1]/'blusil';env=dict(os.environ,TERM='dumb')
        result=subprocess.run([sys.executable,'-B',str(cli),'--state',str(self.state),'setup'],input='2\n2\nYES\n',text=True,capture_output=True,env=env,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr);self.assertIn('모델 없이 모의 실행',result.stdout);self.assertNotIn('MLX Python',result.stdout)
        before=(self.state/'settings.json').read_bytes()
        result=subprocess.run([sys.executable,'-B',str(cli),'--state',str(self.state),'setup','--show'],text=True,capture_output=True,env=env,timeout=10)
        self.assertEqual(result.returncode,0);self.assertIn('CONFIGURED',result.stdout);self.assertEqual(before,(self.state/'settings.json').read_bytes())
