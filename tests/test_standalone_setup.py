"""Fresh setup and provider routes must not require local model files."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from ownerchef import console, setup_wizard as setup, model_connections, model_transport


class StandaloneSetupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=self.root/'state'

    def wizard(self, entries, which=None):
        answers=iter(entries)
        return setup.run_wizard(self.state,ask=lambda _:next(answers,None),
                                say=lambda _:None,which=which or Mock(side_effect=AssertionError("unexpected executable lookup")))

    def test_empty_setup_no_legacy_scan_or_model_process(self):
        with patch.object(setup,'legacy_config',side_effect=AssertionError('legacy scan')), \
             patch('ownerchef.saku_locale.SakuSession',side_effect=AssertionError('model load')), \
             patch('ownerchef.agent_runtime.infer_local',side_effect=AssertionError('inference')):
            cfg=self.wizard(['','','','','','','','1','YES'])['settings']
            self.assertEqual(cfg['models'],{role:{'backend':'disabled'} for role in setup.ROLES})
            self.assertEqual(model_connections.status(self.state)['status'],'CONFIGURED')
            board=Mock()
            console.automatic_request(board,self.state,'edit something')
            board.get_saku.assert_not_called()
            self.assertIn('/project-parallel',str(board.line.call_args_list))

    def test_codex_only_and_reopen_preserves_profile_and_policy(self):
        executable=self.root/'codex'
        executable.write_text('not invoked')
        which=Mock(return_value=str(executable))
        cfg=self.wizard(['','','','s','','','','2','YES'],which)['settings']
        self.assertEqual(cfg['models']['chat'],{'backend':'disabled'})
        self.assertEqual(setup.codex_sol_for(self.state),str(executable.resolve()))
        which.assert_called_once_with('codex')
        after=self.wizard(['','','','','','','','','YES'])['settings']
        self.assertEqual(after,cfg)
        board=Mock()
        with patch('ownerchef.project_doma.propose_sol',return_value={'fixture':True}) as propose, \
             patch('ownerchef.console.project_plan_review') as review, \
             patch('ownerchef.project_doma.infer_local',side_effect=AssertionError('local load')):
            console.project_goal(board,self.state,self.root,self.root/'output','test')
        propose.assert_called_once_with(self.root,'test')
        self.assertTrue(review.call_args.kwargs['sol'])
        self.assertEqual(review.call_args.kwargs['executable'],str(executable.resolve()))

    def test_generic_chat_registration_explicit_only_and_declined_answer(self):
        cfg=self.wizard(['','','','','','','','1','YES'])['settings']
        observation={'status':'CONNECTED','endpoint':'http://127.0.0.1:8000','models':['fixture-model']}
        with patch.object(model_connections,'discover_local',return_value=observation) as discover:
            result=model_connections.connect_local(self.state,'chat',8000,'fixture-model')
        self.assertEqual(result['role'],'chat')
        discover.assert_called_once_with(8000)
        self.assertEqual(setup.load_settings(self.state)['models'],cfg['models'])
        board=Mock()
        console.automatic_request(board,self.state,'hello')
        board.get_saku.assert_not_called()
        def decline(profile, body):
            self.assertEqual(profile.role,'chat')
            self.assertIn('conversation assistant',body.decode())
            self.assertEqual(json.loads(body)['messages'][-1]['content'],'hello')
            return 'NO'
        with patch.object(model_connections,'discover_local',side_effect=AssertionError('unapproved network')), \
             patch.object(model_transport,'complete',side_effect=AssertionError('unapproved completion')):
            result=model_connections.answer_local(self.state,'chat','hello',confirm=decline)
        self.assertEqual(result['status'],'CANCELLED')
        self.assertFalse(result['execution_authority'])

    def test_unconfigured_console_does_not_use_legacy_fallback(self):
        board=Mock()
        with patch('ownerchef.agent_runtime.infer_local',side_effect=AssertionError('local load')):
            console.automatic_request(board,self.state,'hello')
        board.get_saku.assert_not_called()
        self.assertFalse(self.state.exists())
