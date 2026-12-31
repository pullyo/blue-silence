"""Answer-only loopback transport. All endpoints are synthetic local HTTP fixtures."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ownerchef import model_connections as models, setup_wizard as setup


class LocalAnswerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve(); self.state=self.root/'state'
        self.source=self.root/'workspace'; self.source.mkdir()
        self.output=self.root/'output'; self.output.mkdir()
        (self.source/'private.txt').write_text('PRIVATE_WORKSPACE_SENTINEL')
        self.cfg={'schema':setup.SCHEMA,'language':'en',
            'models':{role:{'backend':'disabled'} for role in setup.ROLES},
            'workspace':{'root':str(self.source),'output':str(self.output)},'project_policy':'plan-only',
            'network_enabled':False,'automatic_api_fallback':False}
        self.cfg['models']['code']={'backend':'codex-cli','executable':None,'status':'pending-adapter'}
        self.calls=[]
        self.request='Explain a synthetic function, without executing it.'
        self.text='This is a synthetic answer only.'

    def response(self,*,model='fixture-model',text=None,finish='stop',message=None,usage=True):
        msg={'role':'assistant','content':self.text if text is None else text}
        if message: msg.update(message)
        result={'model':model,'choices':[{'index':0,'message':msg,'finish_reason':finish}]}
        if usage: result['usage']={'prompt_tokens':17,'completion_tokens':8,'total_tokens':25}
        return json.dumps(result).encode()

    def server(self,response=None,*,status=200,models_present=True,headers=None,declared=None,
               on_get=None,on_post=None,delay=0,drip=0,get_headers=None,get_declared=None,
               get_response=None,get_chunked=False,post_chunked=False,post_close=False,get_type='application/json'):
        response=self.response() if response is None else response
        calls=self.calls
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def reply(self,body,code,extra=None,declared_length=None,*,chunked=False,
                      close_delimited=False,content_type='application/json',drip_body=False):
                self.send_response(code)
                if content_type is not None: self.send_header('Content-Type',content_type)
                if chunked: self.send_header('Transfer-Encoding','chunked')
                if declared_length is not None or not (chunked or close_delimited):
                    self.send_header('Content-Length',str(len(body) if declared_length is None else declared_length))
                for key,val in (extra or []): self.send_header(key,val)
                self.end_headers()
                try:
                    if chunked:
                        for offset in range(0,len(body),17):
                            part=body[offset:offset+17]
                            self.wfile.write(f'{len(part):x}\r\n'.encode()+part+b'\r\n')
                        self.wfile.write(b'0\r\n\r\n'); self.wfile.flush()
                    elif drip and drip_body:
                        for byte in body:
                            self.wfile.write(bytes((byte,))); self.wfile.flush(); time.sleep(drip)
                    else:
                        self.wfile.write(body); self.wfile.flush()
                except (BrokenPipeError,ConnectionResetError): pass
            def do_GET(self):
                calls.append({'method':'GET','path':self.path,'auth':self.headers.get('Authorization')})
                if on_get: on_get()
                data=[{'id':'fixture-model'}] if models_present else [{'id':'other'}]
                body=json.dumps({'data':data}).encode() if get_response is None else get_response
                self.reply(body,200,get_headers,get_declared,chunked=get_chunked,content_type=get_type)
            def do_POST(self):
                body=self.rfile.read(int(self.headers['Content-Length']))
                calls.append({'method':'POST','path':self.path,'auth':self.headers.get('Authorization'),
                              'proxy_auth':self.headers.get('Proxy-Authorization'),'body':body})
                if on_post: on_post()
                if delay: time.sleep(delay)
                try: self.reply(response,status,headers,declared,chunked=post_chunked,close_delimited=post_close,drip_body=True)
                except (BrokenPipeError,ConnectionResetError): pass
        httpd=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        worker=threading.Thread(target=httpd.serve_forever,daemon=True); worker.start()
        self.addCleanup(httpd.server_close); self.addCleanup(worker.join,2); self.addCleanup(httpd.shutdown)
        return httpd.server_port

    def install(self,port,role='code'):
        row={'backend':'local-endpoint','port':port,'model':'fixture-model','status':'pending-adapter'}
        setup.save_settings(self.state,self.cfg|{'pending_connections':{role:row}})
        return (self.state/setup.FILE).read_bytes()

    def command(self,*args,consent='YES\n',env=None):
        root=Path(__file__).resolve().parents[1]
        cmd=[sys.executable,'-B',str(root/'blusil'),'--state',str(self.state),'models','answer-local',*args]
        return subprocess.run(cmd,cwd=root,input=consent,text=True,capture_output=True,timeout=15,
                              env=os.environ|(env or {}))

    def answer(self,*,request=None,role='code',confirm=None):
        return models.answer_local(self.state,role,self.request if request is None else request,
                                   confirm=confirm or (lambda _profile,_body:'YES'))

    def assert_rejected(self,result):
        self.assertNotEqual(result['status'],'COMPLETED_ANSWER')
        self.assertFalse(result['execution_authority'])
        self.assertNotIn('text',result)
        self.assertNotIn('receipt',result)
        self.assertFalse(list(self.output.iterdir()))

    def test_cli_yes_sends_only_exact_request_and_returns_metadata_receipt(self):
        raw=self.response(); before=self.install(self.server(raw))
        state_files={str(p.relative_to(self.state)):hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in self.state.rglob('*') if p.is_file()}
        proc=self.command('code','--request',self.request,env={
            'HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1','NO_PROXY':'',
            'OPENAI_API_KEY':'TEST_ENV_SECRET_NOT_SENT'})
        self.assertEqual(proc.returncode,0,proc.stderr)
        result=json.loads(proc.stdout); self.assertEqual(result['status'],'COMPLETED_ANSWER')
        self.assertEqual(result['text'],self.text); self.assertFalse(result['execution_authority'])
        self.assertEqual(result['output_trust'],'untrusted_model_text')
        self.assertEqual(result['adapter'],'ANSWER_ONLY')
        self.assertFalse(result['generation_verified'])
        self.assertTrue(result['active_profile_preserved'])
        self.assertIn(self.request,proc.stderr); self.assertIn('127.0.0.1',proc.stderr)
        self.assertIn('proxy',proc.stderr.lower()); self.assertIn('YES',proc.stderr)
        self.assertEqual([(c['method'],c['path'],c['auth']) for c in self.calls],
                         [('GET','/v1/models',None),('POST','/v1/chat/completions',None)])
        sent=self.calls[-1]; body=sent['body']; packet=json.loads(body)
        self.assertIsNone(sent['proxy_auth'])
        self.assertEqual(set(packet),{'model','messages','temperature','max_tokens','stream'})
        self.assertEqual(packet['model'],'fixture-model'); self.assertFalse(packet['stream'])
        self.assertLessEqual(packet['max_tokens'],768)
        self.assertEqual([m['role'] for m in packet['messages']],['system','user'])
        self.assertEqual(packet['messages'][1]['content'],self.request)
        self.assertNotIn('PRIVATE_WORKSPACE_SENTINEL',body.decode())
        self.assertNotIn(str(self.source),body.decode()); self.assertNotIn('TEST_ENV_SECRET_NOT_SENT',body.decode())
        receipt=result['receipt']
        self.assertEqual(receipt['request_sha256'],hashlib.sha256(body).hexdigest())
        self.assertEqual(receipt['response_sha256'],hashlib.sha256(raw).hexdigest())
        self.assertEqual(receipt['output_sha256'],hashlib.sha256(self.text.encode()).hexdigest())
        self.assertLess(receipt['started_ns'],receipt['ended_ns'])
        self.assertEqual(receipt['usage'],{'prompt_tokens':17,'completion_tokens':8,'total_tokens':25})
        self.assertNotIn(self.request,json.dumps(receipt)); self.assertNotIn(self.text,json.dumps(receipt))
        self.assertNotIn('TEST_ENV_SECRET_NOT_SENT',json.dumps(result)); self.assertNotIn('thread_id',receipt)
        self.assertEqual((self.state/setup.FILE).read_bytes(),before)
        self.assertEqual(state_files,{str(p.relative_to(self.state)):hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in self.state.rglob('*') if p.is_file()})
        self.assertEqual((self.source/'private.txt').read_text(),'PRIVATE_WORKSPACE_SENTINEL')
        self.assertFalse(list(self.output.iterdir()))

    def test_preview_matches_exact_post_bytes(self):
        self.install(self.server()); preview=[]
        def confirm(profile,body):
            preview.append((profile,body)); return 'YES'
        result=self.answer(confirm=confirm)
        self.assertEqual(result['status'],'COMPLETED_ANSWER')
        self.assertEqual(len(preview),1); self.assertEqual(preview[0][1],self.calls[-1]['body'])
        self.assertEqual(preview[0][0].model,'fixture-model')
        self.assertEqual(preview[0][0].role,'code')

    def test_decline_and_lowercase_yes_do_not_even_list_models(self):
        before=self.install(self.server())
        for choice in ('NO\n','yes\n',''):
            with self.subTest(choice=choice):
                proc=self.command('code','--request',self.request,consent=choice)
                self.assertEqual(proc.returncode,0,proc.stderr)
                result=json.loads(proc.stdout); self.assertEqual(result['status'],'CANCELLED')
                self.assert_rejected(result)
        self.assertEqual(self.calls,[]); self.assertEqual((self.state/setup.FILE).read_bytes(),before)

    def test_raw_json_proposal_remains_untrusted_text_never_executes(self):
        proposal='{"calls":[{"tool":"file.replace","arguments":{"before":"PRIVATE_WORKSPACE_SENTINEL","after":"CHANGED"}}]}'
        before=self.install(self.server(self.response(text=proposal,usage=False)))
        result=self.answer()
        self.assertEqual(result['status'],'COMPLETED_ANSWER'); self.assertEqual(result['text'],proposal)
        self.assertIsNone(result['receipt']['usage']); self.assertFalse(result['execution_authority'])
        self.assertEqual((self.source/'private.txt').read_text(),'PRIVATE_WORKSPACE_SENTINEL')
        self.assertEqual((self.state/setup.FILE).read_bytes(),before); self.assertFalse(list(self.output.iterdir()))

    def test_malformed_model_outputs_are_never_returned(self):
        cases=[self.response(model='wrong'),self.response(finish='length'),self.response(text=''),
               self.response(text={'calls':[]}),self.response(text='\u001b[2J'),self.response(text='a'*8193),
               self.response(message={'tool_calls':[{'id':'bad'}]}),self.response(message={'tool_calls':{}}),
               self.response(message={'function_call':{'name':'bad'}}),self.response(message={'role':'tool'}),
               b'{"model":"fixture-model","model":"fixture-model","choices":[]}',b'\xff',
               b'{"model":"fixture-model","choices":[{"index":false,"finish_reason":"stop","message":{"role":"assistant","content":"a"}}]}',
               b'{"model":"fixture-model","choices":[{},{}]}']
        for raw in cases:
            with self.subTest(raw=raw[:100]):
                self.install(self.server(raw)); result=self.answer(); self.assert_rejected(result)
        self.assertEqual(len(self.calls),len(cases)*2)

    def test_tool_activity_outside_message_is_rejected(self):
        for level in ('root','choice'):
            value=json.loads(self.response())
            target=value if level=='root' else value['choices'][0]
            target['tool_calls']=[{'id':'unexpected'}]
            self.install(self.server(json.dumps(value).encode()))
            with self.subTest(level=level): self.assert_rejected(self.answer())

    def test_http_failures_no_redirect_or_retry(self):
        cases=[{'status':302,'headers':[('Location','/redirected')]},{'status':401},{'status':403},{'status':429},
               {'status':500},{'declared':999999},{'declared':9999},{'headers':[('Content-Encoding','gzip')]},
               {'headers':[('Content-Length','1')]},{'response':b'x'*65537}]
        for options in cases:
            with self.subTest(options=list(options)):
                before=len(self.calls); self.install(self.server(**options)); result=self.answer()
                self.assert_rejected(result)
                self.assertEqual([c['path'] for c in self.calls[before:]],['/v1/models','/v1/chat/completions'])

    def test_malformed_model_list_framing_never_authorizes_post(self):
        raw=b'{"data":[{"id":"fixture-model"}]}'
        cases=[{'get_headers':[('Content-Encoding','gzip')]},
               {'get_headers':[('Content-Length',str(len(raw)))] ,'get_response':raw},
               {'get_chunked':True,'get_declared':len(raw),'get_response':raw},
               {'get_chunked':True,'get_headers':[('Transfer-Encoding','chunked')]},
               {'get_type':'text/plain'}, {'get_headers':[('Content-Type','application/json')]},
               {'get_response':raw.decode().encode('utf-16')},
               {'get_response':b'{"data":[{"id":"fixture-model"}],"extra":NaN}'},
               {'get_declared':9999}]
        for options in cases:
            with self.subTest(options=list(options)):
                before=len(self.calls); self.install(self.server(**options)); result=self.answer()
                self.assert_rejected(result)
                self.assertEqual([c['path'] for c in self.calls[before:]],['/v1/models'])

    def test_valid_chunked_get_and_post_and_close_delimited_post(self):
        for options in ({'get_chunked':True,'post_chunked':True},
                        {'get_type':None,'post_close':True}):
            with self.subTest(options=options):
                raw=self.response(); before=len(self.calls)
                self.install(self.server(raw,**options)); result=self.answer()
                self.assertEqual(result['status'],'COMPLETED_ANSWER')
                self.assertEqual(result['receipt']['response_sha256'],hashlib.sha256(raw).hexdigest())
                self.assertEqual([c['path'] for c in self.calls[before:]],['/v1/models','/v1/chat/completions'])

    def test_document_and_reasoning_are_explicit_answer_only_roles(self):
        for role,label in (('document','document writing assistant'),('reasoning','analysis and reasoning assistant')):
            with self.subTest(role=role):
                before=self.install(self.server(),role=role); result=self.answer(role=role)
                self.assertEqual(result['status'],'COMPLETED_ANSWER'); self.assertEqual(result['receipt']['role'],role)
                body=json.loads(self.calls[-1]['body']); self.assertIn(label,body['messages'][0]['content'])
                self.assertEqual((self.state/setup.FILE).read_bytes(),before)
                self.assertFalse(result['execution_authority'])

    def test_missing_model_role_and_obvious_credentials_never_post(self):
        self.install(self.server(models_present=False))
        self.assert_rejected(self.answer()); self.assertEqual(len(self.calls),1)
        for role,request in (('chat',self.request),('document',self.request),('code',''),
                             ('code','a'*1501),('code','bad\u001b[2J'),('code','api_key="fixture-secret"')):
            with self.subTest(role=role,request=request[:30]),self.assertRaises(ValueError):
                self.answer(role=role,request=request,confirm=lambda *_: self.fail('invalid request previewed'))
        self.assertEqual(len(self.calls),1)

    def test_settings_changed_during_consent_never_contacts_endpoint(self):
        self.install(self.server())
        def confirm(*_):
            cfg=setup.load_settings(self.state); setup.save_settings(self.state,cfg|{'language':'ko'})
            return 'YES'
        result=self.answer(confirm=confirm); self.assertEqual(result['status'],'STALE_PROFILE')
        self.assert_rejected(result); self.assertEqual(self.calls,[])

    def test_settings_changed_during_model_preflight_never_posts(self):
        def change():
            cfg=setup.load_settings(self.state); setup.save_settings(self.state,cfg|{'language':'ko'})
        self.install(self.server(on_get=change)); result=self.answer()
        self.assertEqual(result['status'],'STALE_PROFILE'); self.assert_rejected(result)
        self.assertEqual([c['method'] for c in self.calls],['GET'])

    def test_settings_changed_during_post_withholds_result(self):
        def change():
            cfg=setup.load_settings(self.state); setup.save_settings(self.state,cfg|{'language':'ko'})
        self.install(self.server(on_post=change)); result=self.answer()
        self.assertEqual(result['status'],'STALE_PROFILE'); self.assert_rejected(result)
        self.assertEqual([c['method'] for c in self.calls],['GET','POST'])

    def test_timeout_returns_no_answer_or_retry(self):
        from ownerchef import model_transport
        self.install(self.server(delay=.35))
        with patch.object(model_transport,'ANSWER_TIMEOUT',.1):
            start=time.monotonic(); result=self.answer(); elapsed=time.monotonic()-start
        self.assert_rejected(result); self.assertLess(elapsed,1.5)
        self.assertEqual([c['method'] for c in self.calls],['GET','POST'])

    def test_drip_body_is_bounded_by_the_total_deadline(self):
        from ownerchef import model_transport
        self.install(self.server(drip=.03))
        with patch.object(model_transport,'ANSWER_TIMEOUT',.13):
            started=time.monotonic(); result=self.answer(); elapsed=time.monotonic()-started
        self.assert_rejected(result); self.assertLess(elapsed,1.5)
        self.assertEqual([c['method'] for c in self.calls],['GET','POST'])

    def test_pending_answer_does_not_enable_regular_inference_or_chat(self):
        before=self.install(self.server())
        result=self.answer(); self.assertEqual(result['status'],'COMPLETED_ANSWER')
        cfg=setup.load_settings(self.state)
        self.assertEqual(cfg['models']['code'],self.cfg['models']['code'])
        self.assertEqual(cfg['models']['chat'],self.cfg['models']['chat'])
        self.assertEqual(cfg['pending_connections']['code']['status'],'pending-adapter')
        with self.assertRaises(ValueError): setup.infer_for(self.state,'code')(b'{"request":"do work"}')
        self.assertEqual([c['method'] for c in self.calls],['GET','POST'])
        self.assertEqual((self.state/setup.FILE).read_bytes(),before)

    def test_utf8_multiline_preview_is_readable_and_exact(self):
        raw=self.response(text='정상 답변\n두 번째 문장')
        self.install(self.server(raw))
        request='한국어로 설명해줘.\nA\tB 👩\u200d💻'
        proc=self.command('code','--request',request)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertIn('한국어로 설명해줘.',proc.stderr)
        self.assertIn(r'\u200d',proc.stderr)
        self.assertNotIn('\u200d',proc.stderr)
        self.assertEqual(json.loads(self.calls[-1]['body'])['messages'][1]['content'],request)
        self.assertEqual(json.loads(proc.stdout)['text'],'정상 답변\n두 번째 문장')

    def test_typed_profile_does_not_accept_host_or_noninteger_port(self):
        from ownerchef import model_transport
        for port in (True,0,65536,'8000','http://example.invalid',None):
            with self.subTest(port=port),self.assertRaises(ValueError):
                model_transport.LoopbackProfile('code',port,'fixture')
        for model in ('','space name','\n','\x1b'):
            with self.subTest(model=model),self.assertRaises(ValueError):
                model_transport.LoopbackProfile('code',8000,model)
        with self.assertRaises(ValueError): model_transport.LoopbackProfile('invalid',8000,'fixture')
        self.assertEqual(model_transport.LoopbackProfile('document',8000,'fixture').endpoint,'http://127.0.0.1:8000')

    def test_explicit_chat_answer_preserves_disabled_active_chat(self):
        self.install(self.server(),role='chat')
        result=self.answer(role='chat')
        self.assertEqual(result['status'],'COMPLETED_ANSWER')
        self.assertFalse(result['execution_authority'])
        self.assertEqual(result['text'],self.text)
        self.assertEqual(setup.load_settings(self.state)['models']['chat'],{'backend':'disabled'})
        self.assertEqual([c['path'] for c in self.calls],['/v1/models','/v1/chat/completions'])

    def test_partial_or_invalid_usage_is_unknown_not_invented(self):
        for usage in ({'prompt_tokens':4}, {'prompt_tokens':4,'completion_tokens':3,'total_tokens':9},
                      {'prompt_tokens':True,'completion_tokens':3,'total_tokens':4}):
            value=json.loads(self.response()); value['usage']=usage
            self.install(self.server(json.dumps(value).encode()))
            result=self.answer(); self.assertEqual(result['status'],'COMPLETED_ANSWER')
            self.assertIsNone(result['receipt']['usage'])

    def test_cli_failure_is_observable_and_does_not_print_response_body(self):
        self.install(self.server(b'PRIVATE_SERVER_ERROR_SENTINEL',status=500))
        proc=self.command('code','--request',self.request)
        self.assertEqual(proc.returncode,2,proc.stderr)
        self.assert_rejected(json.loads(proc.stdout))
        self.assertNotIn('PRIVATE_SERVER_ERROR_SENTINEL',proc.stdout+proc.stderr)
