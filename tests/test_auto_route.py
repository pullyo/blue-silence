import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from ownerchef import console, setup_wizard


class NaturalRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state=Path(self.tmp.name)/'state'
        self.board=Mock()
        self.session=Mock()
        self.board.get_saku.return_value=self.session
        self.cfg={'language':'ko','models':{'chat':{'backend':'local'}}}
        guard=patch('ownerchef.setup_wizard.load_settings',return_value=self.cfg)
        guard.start();self.addCleanup(guard.stop)

    def test_chat_uses_same_session_and_guarded_chat(self):
        with patch('ownerchef.intent_router.classify',return_value='chat') as classify, \
             patch('ownerchef.setup_wizard.chat',return_value={'text':'안녕'}) as chat:
            console.automatic_request(self.board,self.state,'안녕')
            classify.assert_called_once_with('안녕',self.session.complete)
            chat.assert_called_once_with(self.state,'안녕',session=self.session)
            self.board.close_saku.assert_not_called()
            self.board.line.assert_any_call('  안녕')

    def test_multiline_chat_flows_through_actual_router_and_chat_validation(self):
        request = "안녕 👩\u200d💻\r\n\t어떻게 지냈어?"
        cfg = self.cfg
        self.session.complete.side_effect = ["1", "안녕!"]
        with patch("ownerchef.setup_wizard.load_settings", return_value=cfg), \
             patch("ownerchef.setup_wizard._local_profile", return_value={}):
            console.automatic_request(self.board, self.state, request)
        self.assertEqual(self.session.complete.call_count, 2)
        for call in self.session.complete.call_args_list:
            self.assertEqual(call.args[0][1], {"role": "user", "content": request})
        self.board.close_saku.assert_not_called()
        self.board.line.assert_any_call("  안녕!")

    def test_multiline_specialist_flows_through_real_router_and_validation(self):
        import json
        request = "코드 설명:\n\tprint(1)"
        self.session.complete.return_value = "2"
        def infer(packet):
            self.assertEqual(json.loads(packet)["specialist_request"], request)
            return "설명"
        with patch("ownerchef.setup_wizard.load_settings", return_value=self.cfg), \
             patch("ownerchef.setup_wizard.infer_for", return_value=infer):
            console.automatic_request(self.board, self.state, request)
        self.assertEqual(self.session.complete.call_args.args[0][1]["content"], request)
        self.board.close_saku.assert_called_once()
        self.board.line.assert_any_call("  설명")

    def test_unsafe_input_never_reaches_model_or_dispatch(self):
        for request in ("a\x1b[31m", "a\u202eb", "a\u200db", "a\rmalicious"):
            with self.subTest(request=request), self.assertRaises(ValueError):
                console.automatic_request(self.board, self.state, request)
        self.board.get_saku.assert_not_called()
        self.session.complete.assert_not_called()

    def test_readonly_specialist_answers_route_and_release_model(self):
        for role in ('code','document','reasoning'):
            with self.subTest(role=role),patch('ownerchef.intent_router.classify',return_value=role+'_answer'),\
                 patch('ownerchef.setup_wizard.specialist_answer',return_value={'text':'result'}) as answer,\
                 patch('ownerchef.console.agent_request') as tool,patch('ownerchef.console.project_goal') as work:
                self.board.reset_mock()
                console.automatic_request(self.board,self.state,'설명해줘')
                self.board.close_saku.assert_called_once()
                answer.assert_called_once_with(self.state,role,'설명해줘')
                tool.assert_not_called();work.assert_not_called()

    def test_code_work_uses_only_configured_workspace(self):
        with patch('ownerchef.intent_router.classify',return_value='code_work'),\
             patch('ownerchef.setup_wizard.workspace_for',return_value=(Path('/tmp/user-repo'),Path('/tmp/user-output'))),\
             patch('ownerchef.console.project_goal') as work:
            console.automatic_request(self.board,self.state,'설정 코드를 고쳐줘')
            work.assert_called_once_with(self.board,self.state,Path('/tmp/user-repo'),Path('/tmp/user-output'),'설정 코드를 고쳐줘')
            self.board.close_saku.assert_called_once()

    def test_missing_workspace_needs_explicit_input_and_no_work_on_cancel(self):
        self.board._read_prompt.return_value=''
        with patch('ownerchef.intent_router.classify',return_value='code_work'),\
             patch('ownerchef.setup_wizard.workspace_for',return_value=None),patch('ownerchef.console.project_goal') as work:
            console.automatic_request(self.board,self.state,'저장 로직을 수정해줘')
            work.assert_not_called()
            self.board._read_prompt.assert_called_once()

    def test_document_tool_and_clarification_are_separate(self):
        source=Path(self.tmp.name)/'sample.hwpx';source.touch()
        out=Path(self.tmp.name)/'output';out.mkdir()
        self.board._read_prompt.side_effect=[str(source),str(out)]
        with patch('ownerchef.intent_router.classify',return_value='document_work'),patch('ownerchef.console.agent_request') as tool:
            console.automatic_request(self.board,self.state,'보고서의 제목을 바꿔줘')
            tool.assert_called_once_with(self.board,self.state,'보고서의 제목을 바꿔줘',source=source.resolve(),output=out.resolve(),role='document')
        with patch('ownerchef.intent_router.classify',return_value='tool_work'),patch('ownerchef.console.agent_request') as tool:
            console.automatic_request(self.board,self.state,'글자 수를 세줘')
            tool.assert_called_once_with(self.board,self.state,'글자 수를 세줘',role='reasoning')
        with patch('ownerchef.intent_router.classify',return_value='clarify'),patch('ownerchef.console.agent_request') as tool,patch('ownerchef.console.project_goal') as work:
            console.automatic_request(self.board,self.state,'그거 해줘')
            tool.assert_not_called();work.assert_not_called()

    def test_document_output_cancellation_never_dispatches_read_plan(self):
        source=Path(self.tmp.name)/'sample.hwpx';source.touch()
        self.board._read_prompt.side_effect=[str(source),'취소']
        with patch('ownerchef.intent_router.classify',return_value='document_work'),patch('ownerchef.console.agent_request') as tool:
            console.automatic_request(self.board,self.state,'문서 수정')
            tool.assert_not_called()

    def test_explicit_hanja_request_in_korean_cannot_bypass_via_any_specialist(self):
        with patch('ownerchef.intent_router.classify') as classify,patch('ownerchef.setup_wizard.specialist_answer') as answer:
            console.automatic_request(self.board,self.state,'학교를 한자로 써 줘.')
            classify.assert_not_called();answer.assert_not_called()
            self.board.get_saku.assert_not_called()
            self.assertTrue(any('출력하지 않아요' in str(call) for call in self.board.line.call_args_list))

    def test_invalid_router_output_does_not_dispatch(self):
        with patch('ownerchef.intent_router.classify',side_effect=ValueError('malformed result')),patch('ownerchef.console.agent_request') as tool,patch('ownerchef.console.project_goal') as work:
            with self.assertRaises(ValueError):
                console.automatic_request(self.board,self.state,'그거 해줘')
            tool.assert_not_called();work.assert_not_called()

    def test_specialist_answer_has_no_execution_authority(self):
        with patch('ownerchef.setup_wizard.load_settings',return_value={'language':'ko'}),patch('ownerchef.setup_wizard.infer_for',return_value=lambda packet:'설명입니다.') as infer:
            result=setup_wizard.specialist_answer(self.state,'code','코드 예시')
            self.assertFalse(result['execution_authority'])
            self.assertEqual(result['role'],'code')
            infer.assert_called_once_with(self.state,'code')
