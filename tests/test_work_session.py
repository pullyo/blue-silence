"""Explicit main-shell work mode; no real model/provider calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from ownerchef import console, setup_wizard as setup
from ownerchef.store import connect, locked, state_root


class Board:
    def __init__(self, commands, answers):
        self.commands=iter(commands)
        self.answers=iter(answers)
        self.lines=[]
        self.prompts=[]
        self.paused_job=None

    def welcome(self):
        return False

    def close_saku(self):
        pass

    def get_saku(self,state):
        raise AssertionError("work must never launch conversation model")

    def line(self,text=''):
        self.lines.append(text)

    def read_command(self,first):
        return next(self.commands,None)

    def _read_prompt(self,prompt):
        self.prompts.append(prompt)
        answer=next(self.answers,None)
        return answer() if callable(answer) else answer


class WorkSessionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.repo=self.root/'repo'
        self.out=self.root/'out'
        self.repo.mkdir();self.out.mkdir()
        (self.repo/'calc.py').write_text('def total(a, b):\n    return a + b\n')
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        subprocess.run(['git','-C',str(self.repo),'add','calc.py'],check=True)
        self.bin=self.root/'bin';self.bin.mkdir()
        self.marker=self.root/'called'
        self.exe=self.bin/'codex'
        self.exe.write_text(f'#!/bin/sh\nprintf called > "{self.marker}"\nexit 99\n')
        self.exe.chmod(0o700)
        self.state=self.root/'state'
        self.goal='Fix function total in calc.py to return the larger of a and b.'
        self.cfg={'schema':setup.SCHEMA,'language':'en',
                  'models':{r:{'backend':'disabled'} for r in setup.ROLES},
                  'workspace':{'root':str(self.repo),'output':str(self.out)},
                  'project_policy':'approved-copy','network_enabled':False,'automatic_api_fallback':False}
        self.cfg['models']['code']={'backend':'codex-sol','executable':str(self.exe)}
        env=patch.dict(os.environ,{'PATH':str(self.bin)+os.pathsep+os.environ['PATH']})
        env.start();self.addCleanup(env.stop)

    def save(self, cfg=None):
        setup.save_settings(self.state,self.cfg if cfg is None else cfg)

    def run_board(self,commands,answers):
        board=Board(commands,answers)
        with patch.object(console,'ConsoleBoard',return_value=board), \
             patch('ownerchef.agent_runtime.infer_local',side_effect=AssertionError('unapproved local inference')):
            self.assertEqual(console.main(self.state),0)
        self.assertFalse(self.marker.exists(),'Codex executable launched before consent')
        return board

    def test_empty_setup_has_no_prompt_or_dispatch(self):
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work',self.goal,'/exit'],[])
        dispatch.assert_not_called()
        self.assertFalse(board.prompts)
        self.assertFalse(self.state.exists())
        self.assertIn('/setup',' '.join(board.lines))
        self.assertIn('/work',' '.join(board.lines))

    def test_disabled_code_profile_never_enters_work(self):
        self.cfg['models']['code']={'backend':'disabled'}
        self.save()
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work','/exit'],[])
        dispatch.assert_not_called()
        self.assertFalse(board.prompts)
        self.assertIn('No active supported code profile',' '.join(board.lines))

    def test_pending_profile_is_not_active_work_authority(self):
        self.cfg['models']['code']={'backend':'disabled'}
        self.cfg['pending_connections']={'code':{'backend':'local-endpoint','port':8000,
                                                 'model':'fixture','status':'pending-adapter'}}
        self.save()
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work','/exit'],[])
        dispatch.assert_not_called()
        self.assertFalse(board.prompts)

    def test_plain_text_offers_route_but_never_dispatches(self):
        self.save()
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board([self.goal,'/exit'],[])
        dispatch.assert_not_called()
        self.assertFalse(board.prompts)
        self.assertIn('Use /work to select',' '.join(board.lines))

    def test_decline_session_and_decline_goal_no_calls(self):
        self.save()
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work',self.goal,'/work',self.goal,'/back',self.goal,'/exit'],
                                 ['NO','YES','NO'])
        dispatch.assert_not_called()
        self.assertEqual(len(board.prompts),3)
        self.assertIn('Goal cancelled',' '.join(board.lines))
        self.assertIn('Returned to the main console',' '.join(board.lines))
        self.assertFalse(board.work_mode)

    def test_real_codex_scope_preview_decline_no_executable_or_copy(self):
        self.save()
        before=(self.repo/'calc.py').read_bytes()
        board=self.run_board(['/work',self.goal,'/back','/exit'],['YES','YES','NO'])
        text='\n'.join(board.lines)
        self.assertEqual(len(board.prompts),3,board.prompts)
        self.assertIn('OpenAI',board.prompts[-1])
        self.assertIn('calc.py',text)
        self.assertIn('Transfer cancelled',text)
        self.assertEqual((self.repo/'calc.py').read_bytes(),before)
        self.assertFalse(list(self.out.iterdir()))
        with locked(state_root(self.state)),connect(self.state) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM project_jobs').fetchone()[0],0)

    def test_approved_exact_transfer_uses_mocked_worker_and_review_but_not_copy(self):
        from ownerchef import codex_sol
        from ownerchef.real_document import digest
        self.save()
        seen=[]
        def mock_send(role,packet):
            started=time.monotonic_ns()
            data=json.loads(packet)
            seen.append(role)
            if role=='worker':
                self.assertEqual(data['path'],'calc.py')
                self.assertIn('def total',data['source'])
                self.assertEqual(data['goal'],self.goal)
                answer=json.dumps({'calls':[{'tool':'project.replace','arguments':{
                    'path':'calc.py','before':'return a + b','after':'return max(a, b)'}}]})
            else:
                self.assertEqual(role,'review')
                self.assertEqual([c['path'] for c in data['changes']],['calc.py'])
                answer=json.dumps({'verdict':'PASS','candidate_sha256':data['candidate_sha256']})
            return answer,dict(thread_id=str(uuid4()),model=codex_sol.MODEL,
                               started_ns=started,ended_ns=time.monotonic_ns(),
                               input_sha256=digest(packet),output_sha256=digest(answer.encode()),
                               stdout_sha256=digest(answer.encode()),
                               usage={'input_tokens':7,'cached_input_tokens':0,'output_tokens':3})
        with patch('ownerchef.codex_sol.CodexTransport') as transport:
            transport.return_value.side_effect=mock_send
            board=self.run_board(['/work',self.goal,'/back','/exit'],['YES','YES','YES','NO'])
        transport.assert_called_once_with(str(self.exe),source=self.repo)
        transport.return_value.authenticate.assert_called_once()
        self.assertEqual(seen,['worker','review'])
        self.assertEqual(len(board.prompts),4)
        self.assertFalse(list(self.out.iterdir()))
        self.assertEqual((self.repo/'calc.py').read_text(),'def total(a, b):\n    return a + b\n')
        with locked(state_root(self.state)),connect(self.state) as db:
            row=db.execute('SELECT status,plan FROM project_jobs').fetchone()
            self.assertEqual(row['status'],'CANCELLED')
            plan=json.loads(row['plan'])
            self.assertEqual(plan['write_scope'],['calc.py'])
            self.assertEqual(plan['codex_sol']['review']['verdict'],'PASS')

    def test_workspace_changed_before_goal_blocks(self):
        self.save()
        def change():
            self.out.rename(self.root/'renamed')
            self.out.symlink_to(self.repo,target_is_directory=True)
            return 'YES'
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work',self.goal,'/exit'],['YES',change])
        dispatch.assert_not_called()
        self.assertIn('STALE_WORKSPACE',' '.join(board.lines))

    def test_profile_change_before_goal_blocks(self):
        self.save()
        def change():
            cfg=setup.load_settings(self.state)
            cfg['models']['code']={'backend':'disabled'}
            self.save(cfg)
            return 'YES'
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work',self.goal,'/exit'],['YES',change])
        dispatch.assert_not_called()
        self.assertIn('STALE_WORK_PROFILE',' '.join(board.lines))

    def test_profile_change_while_exact_transfer_consent_blocks(self):
        self.save()
        def change():
            # Deliberate external settings replacement, bypassing the normal
            # state lock to exercise the fail-closed guard in this fixture.
            cfg=setup.load_settings(self.state)
            cfg['models']['code']={'backend':'disabled'}
            path=self.state/setup.FILE
            path.write_text(json.dumps(cfg))
            return 'YES'
        board=self.run_board(['/work',self.goal,'/exit'],['YES','YES',change])
        self.assertIn('STALE_WORK_PROFILE',' '.join(board.lines))
        self.assertFalse(list(self.out.iterdir()))
        with locked(state_root(self.state)),connect(self.state) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM project_jobs').fetchone()[0],0)

    def test_legacy_parallel_preview_profile_switch_blocks_before_plan(self):
        second=self.repo/'label.py'
        second.write_text('def name():\n    return "old"\n')
        subprocess.run(['git','-C',str(self.repo),'add','label.py'],check=True)
        self.save()
        def change():
            cfg=setup.load_settings(self.state)
            cfg['models']['code']={'backend':'disabled'}
            self.save(cfg)
            return 'YES'
        board=Board([], [change])
        board.language='en'
        goal='Fix function total in calc.py and function name in label.py'
        with patch('ownerchef.project_work.parallel_plan') as plan:
            console.project_goal(board,self.state,self.repo,self.out,goal)
        plan.assert_not_called()
        self.assertEqual(len(board.prompts),1)
        self.assertIn('STALE_CODEX_PROFILE',' '.join(board.lines))
        self.assertFalse(self.marker.exists())

    def test_legacy_exact_transfer_profile_switch_blocks_before_transport(self):
        self.save()
        def change():
            cfg=setup.load_settings(self.state)
            cfg['models']['code']={'backend':'disabled'}
            (self.state/setup.FILE).write_text(json.dumps(cfg))
            return 'YES'
        board=Board([], [change])
        board.language='en'
        with patch('ownerchef.codex_sol.CodexTransport') as transport:
            console.project_goal(board,self.state,self.repo,self.out,self.goal)
        transport.assert_not_called()
        self.assertEqual(len(board.prompts),1)
        self.assertIn('STALE_CODEX_PROFILE',' '.join(board.lines))
        with locked(state_root(self.state)),connect(self.state) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM project_jobs').fetchone()[0],0)

    def test_legacy_explicit_codex_without_profile_has_no_fallback(self):
        board=Board([], [])
        board.language='en'
        with patch('ownerchef.project_doma.propose_sol') as propose:
            console.project_goal(board,self.state,self.repo,self.out,self.goal,sol=True)
        propose.assert_not_called()
        self.assertIn('CODEX_PROFILE_REQUIRED',' '.join(board.lines))

    def test_repair_stale_profile_never_falls_back(self):
        self.save()
        original=setup.load_settings(self.state)
        cfg=setup.load_settings(self.state)
        cfg['models']['code']={'backend':'disabled'}
        self.save(cfg)
        board=Board([], [])
        with patch('ownerchef.project_work.repair_plan') as repair, self.assertRaisesRegex(ValueError,'STALE_WORK_PROFILE'):
            console._project_repair_plan(None,self.state,board,'fixture-job',['calc.py'],self.goal,expected_cfg=original)
        repair.assert_not_called()

    def test_unavailable_codex_path_never_dispatches(self):
        self.save()
        self.exe.unlink()
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work','/exit'],[])
        dispatch.assert_not_called()
        self.assertFalse(board.prompts)
        self.assertIn('not found on PATH',' '.join(board.lines))

    def test_invalid_workspace_path_never_dispatches(self):
        self.save()
        self.out.rmdir()
        with patch.object(console,'project_goal') as dispatch:
            board=self.run_board(['/work','/exit'],[])
        dispatch.assert_not_called()
        self.assertFalse(board.prompts)
        self.assertIn('!', ' '.join(board.lines))

    def test_local_goal_explicitly_uses_only_bound_profile(self):
        model=self.root/'LocalFixture';model.mkdir()
        (model/'config.json').write_text('{}')
        (model/'tokenizer_config.json').write_text('{}')
        (model/'weights.safetensors').write_bytes(b'fixture')
        self.cfg['models']['code']={'backend':'local','model':str(model),'python':sys.executable}
        self.save()
        board=Board(['/work',self.goal,'/back','/exit'],['YES','YES','NO'])
        def planner(payload,*,config):
            self.assertEqual(config['model'],str(model))
            data=json.loads(payload)
            self.assertEqual(data['request'],self.goal)
            return json.dumps({c['candidate_id']:'fix' for c in data['project_plan_candidates']})
        with patch.object(console,'ConsoleBoard',return_value=board), \
             patch('ownerchef.agent_runtime.infer_local',side_effect=planner) as infer:
            self.assertEqual(console.main(self.state),0)
        self.assertEqual(infer.call_count,1)
        self.assertIn('this local model',board.prompts[1])
        self.assertFalse(list(self.out.iterdir()))

    def test_explicit_legacy_chat_route_not_changed(self):
        self.cfg['models']['chat']={'backend':'local','model':str(self.root/'Saku-legacy'),'python':sys.executable}
        self.save()
        with patch.object(console,'automatic_request') as chat:
            self.run_board(['hello','/exit'],[])
        chat.assert_called_once()
        self.assertEqual(chat.call_args.args[2],'hello')
