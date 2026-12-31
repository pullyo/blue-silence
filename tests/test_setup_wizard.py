import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ownerchef import setup_wizard as setup


class SetupWizardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.models=self.root/'models';self.models.mkdir()
        self.saku=self.models/'Saku-27B-4bit';self.saku.mkdir()
        self.gemma=self.models/'Gemma-26B';self.gemma.mkdir()
        for p in (self.saku,self.gemma):
            (p/'config.json').write_text('{}')
            (p/'tokenizer_config.json').write_text('{}')
            (p/'model.safetensors').write_bytes(b'test-fixture')
        self.state=self.root/'state'
        self.legacy={'python':str(Path(sys.executable).resolve()),'model':str(self.gemma)}
        self.messages=[]

    def wizard(self,answers,state=None):
        values=iter(answers)
        return setup.run_wizard(state or self.state,ask=lambda _:next(values,None),
             say=self.messages.append,legacy=self.legacy,which=lambda _:None)

    def test_gate_disabled_project_cannot_use_console_fallback(self):
        from unittest.mock import Mock
        from ownerchef import console
        self.wizard(['','','0','0','0','0','','1','YES'])
        repo=self.root/'repo'
        repo.mkdir()
        (repo/'calc.py').write_text('def total_price(): return 5\n')
        subprocess.run(['git','init','-q',str(repo)],check=True)
        subprocess.run(['git','-C',str(repo),'add','.'],check=True)
        board=Mock()
        board.read_command.side_effect=[f'/project "{repo}"','/exit']
        board._read_prompt.return_value='total_price'
        with patch('ownerchef.agent_runtime.infer_local',return_value='{"clarify":"fallback"}') as infer:
            console._main(self.state,board)
        infer.assert_not_called()
        self.assertTrue(any('모델' in str(line) for line in board.line.call_args_list))

    def test_gate_disabled_document_cannot_use_legacy_config(self):
        from types import SimpleNamespace
        from zipfile import ZipFile
        from ownerchef import real_document,document_advisor
        self.wizard(['','','0','0','0','0','','1','YES'])
        source=self.root/'demo.hwpx'
        with ZipFile(source,'w') as package:
            package.writestr('mimetype','application/hwp+zip')
            package.writestr('Contents/section0.xml',
                '<root xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:p><hp:run>'
                '<hp:t>Old</hp:t></hp:run></hp:p></root>')
        legacy=self.root/'legacy.json'
        legacy.write_text(json.dumps(self.legacy))
        args=SimpleNamespace(source=source,output_dir=self.root,state=self.state,
                             request='제목 변경',replace=None,approve=None,list=False)
        with patch.object(document_advisor,'CONFIG',legacy), \
                patch.object(document_advisor.subprocess,'run',return_value=subprocess.CompletedProcess([],1)) as run:
            with self.assertRaises(ValueError):
                real_document.run(args)
            run.assert_not_called()

    def test_each_setting_has_its_own_page_in_interactive_mode(self):
        values=iter(['','','','','','','','1','NO'])
        result=setup.run_wizard(self.state,ask=lambda _:next(values,None),
             say=self.messages.append,legacy=self.legacy,which=lambda _:None,interactive=True)
        self.assertEqual(result['status'],'CANCELLED')
        transcript='\n'.join(self.messages)
        pages=transcript.split('\x1b[2J\x1b[H')[1:]
        self.assertEqual(len(pages),9)
        for page,label in zip(pages,('모델 폴더','MLX Python','기본 대화 (선택 사항)',
                '코딩·프로젝트','문서','추론·도구 계획','프로젝트 작업 공간',
                '프로젝트 실행 권한','저장 전 확인')):
            self.assertIn(label,page)
        for page in pages[2:6]:
            self.assertIn('Saku-27B-4bit',page)
        self.assertLess(transcript.index('\x1b[?1049h'),transcript.index('\x1b[2J\x1b[H'))
        self.assertLess(transcript.index('\x1b[?1049l'),transcript.index('기존 설정 유지'))
        self.assertFalse(self.state.exists())

    def test_noninteractive_setup_and_cancel_do_not_clear_screen(self):
        self.wizard(['','','','','','','','1','NO'])
        transcript='\n'.join(self.messages)
        self.assertNotIn('\x1b[2J',transcript)
        self.assertNotIn('\x1b[?1049',transcript)
        self.assertIn('01 / 09',transcript)
        self.assertIn('09 / 09',transcript)

    def test_interactive_exception_restores_terminal(self):
        self.assertRaises(ValueError,setup.run_wizard,self.state,
             ask=lambda _: '/nonexistent-path',say=self.messages.append,
             legacy=self.legacy,interactive=True)
        self.assertIn('\x1b[?1049l','\n'.join(self.messages))
        self.assertFalse(self.state.exists())

    def test_defaults_chat_disabled_and_explicit_legacy_specialist(self):
        result=self.wizard(['','','','','','','','1','YES'])
        self.assertEqual(result['status'],'SAVED')
        cfg=setup.load_settings(self.state)
        self.assertEqual(cfg['models']['chat'],{'backend':'disabled'})
        for role in ('code','document','reasoning'):
            self.assertEqual(cfg['models'][role]['model'],str(self.gemma))
        f=self.state/'settings.json'
        self.assertEqual(f.stat().st_mode & 0o777,0o600)
        self.assertIsNone(cfg['workspace'])
        self.assertFalse(cfg['network_enabled'])
        self.assertFalse(cfg['automatic_api_fallback'])

    def test_saku_versions_only_and_specialists_independent(self):
        future=self.models/'Saku-35B-4bit';future.mkdir()
        auxiliary=self.models/'saku-discord-vision-helper';auxiliary.mkdir()
        for p in (future,auxiliary):
            for name in ('config.json','tokenizer_config.json','weights.safetensors'):
                (p/name).write_text('{}')
        result=self.wizard(['','','2','','','','','1','YES'])
        cfg=result['settings']
        self.assertEqual(cfg['models']['chat']['model'],str(future))
        self.assertEqual(cfg['models']['code']['model'],str(self.gemma))
        pages='\n'.join(self.messages).split('03 / 09')[1].split('04 / 09')[0]
        self.assertNotIn('Gemma-26B',pages)
        self.assertNotIn('discord-vision',pages)
        self.assertNotIn('Codex CLI',pages)

    def test_non_saku_chat_choices_and_paths_refused(self):
        for choice in ('2','c','l','a'):
            with self.subTest(choice=choice):
                self.assertRaises(ValueError,self.wizard,['','',choice])
                self.assertFalse(self.state.exists())
        self.assertRaises(ValueError,self.wizard,['','','m',str(self.gemma)])
        self.assertFalse(self.state.exists())

    def test_no_saku_disables_chat_without_falling_back_to_gemma(self):
        import shutil
        shutil.rmtree(self.saku)
        result=self.wizard(['','','','','','','','1','YES'])
        cfg=result['settings']
        self.assertEqual(cfg['models']['chat'],{'backend':'disabled'})
        self.assertEqual(cfg['models']['code']['model'],str(self.gemma))
        with self.assertRaises(ValueError):
            setup.chat(self.state,'안녕')

    def test_configuration_cannot_force_non_saku_chat(self):
        cfg=self.wizard(['','','1','','','','','1','YES'])['settings']
        cfg['models']['chat']['model']=str(self.gemma)
        with self.assertRaises(ValueError):
            setup.save_settings(self.state,cfg)
        # An older or manually altered file can be displayed, but must not
        # execute another model under the fixed Saku conversation role.
        (self.state/'settings.json').write_text(json.dumps(cfg))
        with patch('ownerchef.agent_runtime.infer_local') as infer:
            with self.assertRaises(ValueError):
                setup.chat(self.state,'안녕')
            infer.assert_not_called()

    def test_legacy_model_symlink_preserves_specialist_default(self):
        alias=self.models/'legacy-gemma'
        alias.symlink_to(self.gemma,target_is_directory=True)
        self.legacy['model']=str(alias)
        self.wizard(['','','','','','','','1','YES'])
        cfg=setup.load_settings(self.state)
        self.assertEqual(cfg['models']['chat'],{'backend':'disabled'})
        self.assertEqual(cfg['models']['code']['model'],str(self.gemma))

    def test_provider_choices_pending_and_no_secret_collection(self):
        # roots, python, chat default, code Codex, document Claude, reasoning API,
        # provider/env name, workspace blank, plan-only, confirm.
        result=self.wizard(['','','','c','l','a','OpenAI','OPENAI_API_KEY','','2','YES'])
        self.assertEqual(result['status'],'SAVED')
        cfg=setup.load_settings(self.state)
        self.assertEqual(cfg['models']['code']['backend'],'codex-cli')
        self.assertEqual(cfg['models']['document']['backend'],'claude-cli')
        self.assertEqual(cfg['models']['reasoning']['backend'],'api')
        self.assertEqual(cfg['models']['reasoning']['env_key'],'OPENAI_API_KEY')
        self.assertFalse(cfg['network_enabled'])
        for role in ('code','document','reasoning'):
            with self.assertRaisesRegex(ValueError,'연결'):
                setup.infer_for(self.state,role)(b'{}')
        with self.assertRaises(ValueError):
            setup.require_project_execution(self.state)
        self.assertIn('준비', ''.join(self.messages))

    def test_cancel_has_no_effect_and_existing_config_unchanged(self):
        self.assertEqual(self.wizard(['','','','','','','','1','NO'])['status'],'CANCELLED')
        self.assertFalse(self.state.exists())
        self.wizard(['','','','','','','','1','YES'])
        before=(self.state/'settings.json').read_bytes()
        self.assertEqual(self.wizard(['','','','','','','','2','NO'])['status'],'CANCELLED')
        self.assertEqual(before,(self.state/'settings.json').read_bytes())

    def test_first_setup_does_not_overwrite_settings_created_during_confirmation(self):
        other = self.wizard(["", "", "", "", "", "", "", "2", "YES"],
                            state=self.root / "other")["settings"]
        answers = iter(["", "", "", "", "", "", "", "", "1", "YES"])
        def ask(_):
            answer = next(answers)
            if answer == "YES":
                setup.save_settings(self.state, other)
            return answer
        with self.assertRaisesRegex(ValueError, "settings changed"):
            setup.run_wizard(self.state, ask=ask, say=self.messages.append,
                             legacy=self.legacy, which=lambda _: None, choose_language=True)
        self.assertEqual(setup.load_settings(self.state), other)

    def test_existing_pending_connections_survive_setup_without_language_page(self):
        original = self.wizard(["", "", "", "", "", "", "", "1", "YES"])["settings"]
        pending = {"code": {"backend": "local-endpoint", "port": 8000,
                            "model": "candidate", "status": "pending-adapter"}}
        setup.save_settings(self.state, original | {"pending_connections": pending})
        self.wizard(["", "", "", "", "", "", "", "2", "YES"])
        self.assertEqual(setup.load_settings(self.state).get("pending_connections"), pending)

    def test_route_uses_configured_local_model_no_legacy_fallback(self):
        self.wizard(['','','','','','','','1','YES'])
        with patch('ownerchef.setup_wizard.chat',return_value={'text':'ok'}) as chat:
            self.assertEqual(setup.infer_for(self.state,'chat')(b'{"chat_request":"hello"}'),'ok')
            chat.assert_called_once_with(self.state,'hello')
        with patch('ownerchef.agent_runtime.infer_local',return_value='ok') as infer:
            self.assertEqual(setup.infer_for(self.state,'code')(b'{}'),'ok')
            self.assertEqual(infer.call_args.kwargs['config']['model'],str(self.gemma))
        fallback=lambda _: 'legacy'
        self.assertIs(setup.infer_for(self.root/'absent','code',fallback=fallback),fallback)
        self.assertFalse((self.root/'absent').exists())

    def test_bad_secret_and_symlink_settings_rejected(self):
        self.assertRaises(ValueError,self.wizard,['','','','c','0','a','provider','sk-this-is-not-an-env-name','','1','YES'])
        self.assertFalse(self.state.exists())
        self.wizard(['','','','','','','','1','YES'])
        f=self.state/'settings.json';target=self.root/'other.json'
        target.write_bytes(f.read_bytes()); f.unlink(); f.symlink_to(target)
        with self.assertRaises(ValueError):
            setup.load_settings(self.state)

    def test_project_plan_only_blocks_even_correct_approval_token(self):
        from ownerchef import project_work as work
        from ownerchef.store import locked,connect,state_root
        self.wizard(['','','','','','','','2','YES'])
        repo=self.root/'repo';repo.mkdir()
        output=self.root/'out';output.mkdir()
        (repo/'calc.py').write_text('VALUE = 1\n')
        subprocess.run(['git','init','-q',str(repo)],check=True)
        subprocess.run(['git','-C',str(repo),'add','.'],check=True)
        with locked(self.state),connect(self.state) as db:
            plan=work.create(db,repo,output,['calc.py'],'fix VALUE',
                             infer=lambda _:json.dumps({'calls':[{'tool':'project.replace','arguments':{'path':'calc.py','before':'VALUE = 1','after':'VALUE = 2'}}]}))
        cli=Path(__file__).resolve().parents[1]/'blusil'
        r=subprocess.run([str(cli),'--state',str(self.state),'project','edit-run',plan['id'],
                          '--approval',plan['approval']],capture_output=True,text=True)
        self.assertEqual(r.returncode,2)
        self.assertIn('실행 금지',r.stderr)
        self.assertEqual(list(output.iterdir()),[])
        with locked(state_root(self.state,create=False)),connect(self.state) as db:
            self.assertEqual(work.status(db,plan['id'])['status'],'WAITING_APPROVAL')

    def test_setup_show_missing_is_read_only(self):
        cli=Path(__file__).resolve().parents[1]/'blusil'
        r=subprocess.run([str(cli),'--state',str(self.state),'setup','--show'],
            capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(r.stdout)['status'],'NOT_CONFIGURED')
        self.assertFalse(self.state.exists())

    def test_project_workspace_validation_and_default(self):
        repo=self.root/'repo';repo.mkdir()
        out=self.root/'output';out.mkdir()
        subprocess.run(['git','init','-q',str(repo)],check=True)
        (repo/'app.py').write_text('VALUE = 1\n')
        subprocess.run(['git','-C',str(repo),'add','.'],check=True)
        self.wizard(['','','','','','',''+str(repo),str(out),'1','YES'])
        self.assertEqual(setup.workspace_for(self.state),(repo,out))
        self.assertRaises(ValueError,self.wizard,['','','','','','',str(repo),str(repo),'1','YES'])
