import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from ownerchef import real_document as doc
from ownerchef.store import state_root,locked,connect


class AgentRuntimeTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.source=self.root/'source.hwpx'
        with ZipFile(self.source,'w') as z:
            z.writestr('mimetype','application/hwp+zip')
            z.writestr('Contents/section0.xml','<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:p><hp:run><hp:t>Old title</hp:t></hp:run></hp:p></hs:sec>')
        self.state=state_root(self.root/'state')
        self.lock=locked(self.state); self.lock.__enter__()
        self.addCleanup(self.lock.__exit__,None,None,None)
        self.con=connect(self.state); self.db=self.con.__enter__()
        self.addCleanup(self.con.__exit__,None,None,None)

    def ctl(self):
        from ownerchef.agent_runtime import AgentController
        return AgentController(self.db,self.state)

    def create(self,calls,**kwargs):
        return self.ctl().create('perform approved task',infer=lambda payload:json.dumps({'calls':calls}),**kwargs)

    def duplicate_title_plan(self):
        with ZipFile(self.source) as package:
            xml=package.read('Contents/section0.xml').decode()
        para=xml[xml.index('<hp:p>'):xml.index('</hp:p>')+7]
        with ZipFile(self.source,'w') as package:
            package.writestr('mimetype','application/hwp+zip')
            package.writestr('Contents/section0.xml',xml.replace(para,para*2))
        action={'tool':'document.replace','arguments':{'before':'Old title','after':'New title'}}
        return self.ctl().create('첫 제목만 바꾸기',source=self.source,output=self.root,
                                 infer=lambda _:json.dumps({'calls':[action]}))

    def test_gate_duplicate_document_preview_shows_exact_count(self):
        from ownerchef.console import agent_result
        p=self.duplicate_title_plan()
        lines=[]
        class Board:
            line=staticmethod(lines.append)
        agent_result(Board(),p,preview=True)
        self.assertTrue(any('2곳' in line for line in lines),lines)
        self.assertEqual(p['document_matches'],2)
        self.assertEqual(p['steps'][0]['matches'],2)

    def test_gate_duplicate_document_requires_exact_bulk_consent(self):
        p=self.duplicate_title_plan()
        original=self.source.read_bytes()
        ctl=self.ctl()
        with self.assertRaises(ValueError):
            ctl.run(p['id'],p['approval'])
        with self.assertRaises(ValueError):
            ctl.run(p['id'],p['approval'],all_matches=1)
        self.assertFalse(ctl.status(p['id'])['consumed'])
        result=ctl.run(p['id'],p['approval'],all_matches=2)
        self.assertEqual(result['verification']['verified_matches'],2)
        self.assertEqual(self.source.read_bytes(),original)

    def test_select_and_execute_two_real_mcp_tools_once(self):
        c=self.ctl()
        p=self.create([{'tool':'mcp.builtin.text.stats','arguments':{'text':'한글 test'}},
                       {'tool':'mcp.builtin.text.sha256','arguments':{'text':'한글 test'}}])
        self.assertEqual(p['status'],'WAITING_APPROVAL')
        self.assertEqual(len(p['steps']),2)
        with self.assertRaises(ValueError):
            c.run(p['id'],'wrong')
        r=c.run(p['id'],p['approval'])
        self.assertEqual(r['status'],'VERIFIED')
        self.assertTrue(r['consumed'])
        self.assertTrue(all(s['status']=='VERIFIED' for s in r['steps']))
        with self.assertRaises(ValueError):
            c.run(p['id'],p['approval'])

    def test_mixed_real_tools_then_document_verified_preserves_original(self):
        original=self.source.read_bytes()
        p=self.create([{'tool':'document.inspect','arguments':{'limit':8}},
                       {'tool':'mcp.builtin.text.stats','arguments':{'text':'hello'}},
                       {'tool':'document.replace','arguments':{'before':'Old title','after':'New title'}}],
                       source=self.source,output=self.root)
        result=self.ctl().run(p['id'],p['approval'])
        self.assertEqual(result['status'],'VERIFIED_STRUCTURE')
        self.assertEqual(self.source.read_bytes(),original)
        self.assertEqual(result['verification']['verified_matches'],1)
        Path(result['verification']['document']).write_bytes(b'invalid')
        self.assertEqual(self.ctl().status(p['id'])['status'],'BLOCKED')

    def test_multiline_request_preserved_and_still_requires_exact_approval(self):
        request = "텍스트 길이:\n\t👩\u200d💻"
        def infer(payload):
            self.assertEqual(json.loads(payload)["request"], request)
            return json.dumps({"calls": [{"tool": "mcp.builtin.text.stats",
                                          "arguments": {"text": "abc"}}]})
        c = self.ctl()
        plan = c.create(request, infer=infer)
        self.assertEqual(plan["status"], "WAITING_APPROVAL")
        self.assertEqual(plan["request"], request)
        self.assertFalse(plan["execution_authority"])
        with self.assertRaises(ValueError):
            c.run(plan["id"], "wrong")
        self.assertEqual(c.run(plan["id"], plan["approval"])["status"], "VERIFIED")

    def test_unsafe_user_request_rejected_before_model(self):
        c = self.ctl()
        for request in ("a\x00b", "a\x1b[31m", "a\u202eb", "a\u200db"):
            with self.subTest(request=request), self.assertRaises(ValueError):
                c.create(request, infer=lambda _: self.fail("unsafe request reached model"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM agent_jobs").fetchone()[0], 0)

    def test_unknown_tool_extra_arguments_and_duplicate_are_rejected(self):
        for calls in (
            [{'tool':'shell.exec','arguments':{'cmd':'touch x'}}],
            [{'tool':'mcp.builtin.text.stats','arguments':{'text':'a','path':'/tmp/x'}}],
            [{'tool':'document.replace','arguments':{'before':'Old title','after':'New title'}}],
            [{'tool':'mcp.builtin.text.stats','arguments':{'text':'a'}}]*2,
        ):
            with self.subTest(calls=calls),self.assertRaises(ValueError):
                self.create(calls)
        self.assertEqual(self.db.execute('select count(*) from agent_jobs').fetchone()[0],0)

    def test_source_staleness_blocks_before_any_call(self):
        p=self.create([{'tool':'document.inspect','arguments':{'limit':8}}],
                      source=self.source)
        self.source.write_bytes(self.source.read_bytes()+b'changed')
        r=self.ctl().run(p['id'],p['approval'])
        self.assertEqual(r['status'],'BLOCKED')
        self.assertEqual(r['reason'],'STALE_OBSERVATION')
        self.assertTrue(all(s['status']=='QUEUED' for s in r['steps']))

    def test_unreceipted_run_is_not_replayed(self):
        p=self.create([{'tool':'mcp.builtin.text.stats','arguments':{'text':'a'}}])
        with self.db:
            self.db.execute("update agent_jobs set status='RUNNING' where id=?",(p['id'],))
        self.assertEqual(self.ctl().status(p['id'])['reason'],'UNRECEIPTED_EXECUTION')
        with self.assertRaises(ValueError):
            self.ctl().run(p['id'],p['approval'])

    def test_clarify_and_duplicate_json_fail_closed(self):
        c=self.ctl()
        r=c.create('unclear',infer=lambda _: '{"clarify":"어떤 텍스트인가요?"}')
        self.assertEqual(r['status'],'CLARIFY')
        with self.assertRaises(ValueError):
            c.create('bad',infer=lambda _: '{"calls":[],"calls":[]}')

    def test_receipt_missing_fails_closed(self):
        p=self.create([{'tool':'mcp.builtin.text.stats','arguments':{'text':'a'}}])
        c=self.ctl(); self.assertEqual(c.run(p['id'],p['approval'])['status'],'VERIFIED')
        with self.db:
            self.db.execute('delete from agent_steps where job=?',(p['id'],))
        self.assertEqual(c.status(p['id'])['reason'],'RECEIPT_MISMATCH')

    def test_first_party_result_requires_actual_independent_match(self):
        from unittest.mock import patch
        p=self.create([{'tool':'mcp.builtin.text.stats','arguments':{'text':'a'}}])
        with patch('ownerchef.agent_runtime.mcp.run_call',return_value={'status':'COMPLETED_UNVERIFIED',
            'receipt':{'result':{'structuredContent':{'characters':True,'words':1,'utf8_bytes':1}}}}):
            self.assertEqual(self.ctl().run(p['id'],p['approval'])['reason'],'INDEPENDENT_VERIFICATION_FAILED')

    def test_external_explicit_config_not_misrepresented_as_verified(self):
        import sys
        from ownerchef import mcp_server
        cfg=self.root/'test-mcp.json'
        cfg.write_text(json.dumps({'name':'test-local','command':sys.executable,
                'args':['-I','-B',mcp_server.__file__],'protocol':mcp_server.LEGACY,'allow_tools':['text.stats']}))
        calls=[{'tool':'mcp.test-local.text.stats','arguments':{'text':'a'}}]
        with self.assertRaises(ValueError): self.create(calls,config_path=cfg)
        p=self.create(calls,config_path=cfg,trusted=True)
        r=self.ctl().run(p['id'],p['approval'],trusted=True)
        self.assertEqual(r['status'],'COMPLETED_UNVERIFIED')
        self.assertFalse(r['steps'][0]['receipt']['independent_verification'])

    def test_console_natural_request_handler(self):
        from ownerchef.console import COMMANDS,agent_request
        self.assertIn('/agent',COMMANDS)
        self.assertIn('/agent-status',COMMANDS)
        self.assertTrue(callable(agent_request))

    def test_followup_uses_verified_prior_result_with_new_approval(self):
        p=self.create([{'tool':'mcp.builtin.text.stats','arguments':{'text':'abc'}}])
        c=self.ctl()
        self.assertEqual(c.run(p['id'],p['approval'])['status'],'VERIFIED')
        def infer(payload):
            packet=json.loads(payload)
            self.assertEqual(packet['prior_results']['steps'][0]['data']['utf8_bytes'],3)
            self.assertEqual(packet['prior_results']['trust'],'untrusted_tool_results')
            return '{"calls":[{"tool":"mcp.builtin.text.sha256","arguments":{"text":"3"}}]}'
        next_job=c.create_next(p['id'],'Hash the previous byte count',infer=infer)
        self.assertEqual(next_job['status'],'WAITING_APPROVAL')
        self.assertNotEqual(next_job['approval'],p['approval'])
        self.assertEqual(c.run(next_job['id'],next_job['approval'])['status'],'VERIFIED')
        with self.assertRaises(ValueError):
            c.create_next(next_job['id'],'repeat',infer=lambda _: '{"calls":[{"tool":"mcp.builtin.text.stats","arguments":{"text":"abc"}}]}')

    def test_followup_rejects_changed_prior_receipt(self):
        c=self.ctl()
        p=self.create([{'tool':'mcp.builtin.text.stats','arguments':{'text':'abc'}}])
        c.run(p['id'],p['approval'])
        q=c.create_next(p['id'],'Hash count',infer=lambda _: '{"calls":[{"tool":"mcp.builtin.text.sha256","arguments":{"text":"3"}}]}')
        with self.db:
            self.db.execute("update agent_steps set receipt='{}' where job=?",(p['id'],))
        self.assertEqual(c.run(q['id'],q['approval'])['reason'],'PRIOR_CHANGED')
