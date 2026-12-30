"""Bounded explicit inference smoke test; fake loopback only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import pathlib
import tempfile
import threading
import unittest
import subprocess
from ownerchef import setup_wizard as setup, model_connections as m
class GenerationProbeTests(unittest.TestCase):
 def setUp(self):
  t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.state=pathlib.Path(t.name)/"state";self.calls=[]
  self.cfg={"schema":setup.SCHEMA,"language":"ko","models":{role:{"backend":"disabled"} for role in setup.ROLES},"workspace":None,"project_policy":"plan-only","network_enabled":False,"automatic_api_fallback":False}
 def install(self,port):
  setup.save_settings(self.state,self.cfg|{"pending_connections":{"code":{"backend":"local-endpoint","port":port,"model":"synthetic","status":"pending-adapter"}}})
 def server(self,response,*,status=200,length=None,models=True):
  calls=self.calls
  class H(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def send_body(self,body,code,length=None):
    self.send_response(code);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body) if length is None else length))
    if code==302:self.send_header("Location","/wrong")
    self.end_headers();self.wfile.write(body)
   def do_GET(self):
    calls.append((self.command,self.path,self.headers.get("Authorization"),None));self.send_body(b'{"data":[{"id":"synthetic"}]}' if models else b'{"data":[]}',200)
   def do_POST(self):
    body=self.rfile.read(int(self.headers["Content-Length"]));calls.append((self.command,self.path,self.headers.get("Authorization"),json.loads(body)));self.send_body(json.dumps(response).encode(),status,length)
  srv=ThreadingHTTPServer(("127.0.0.1",0),H);th=threading.Thread(target=srv.serve_forever,daemon=True);th.start();self.addCleanup(srv.server_close);self.addCleanup(th.join,2);self.addCleanup(srv.shutdown);return srv.server_port
 def response(self,*,model="synthetic",text="BLUSIL_LOCAL_OK",finish="stop",tool_calls=None):
  msg={"role":"assistant","content":text}
  if tool_calls:msg["tool_calls"]=tool_calls
  return {"model":model,"choices":[{"index":0,"message":msg,"finish_reason":finish}]}
 def test_explicit_fixed_smoke_preserves_settings(self):
  port=self.server(self.response());self.install(port);before=(self.state/setup.FILE).read_bytes()
  report=m.test_local(self.state,"code")
  self.assertEqual(report["status"],"GENERATION_VERIFIED");self.assertTrue(report["generation_verified"]);self.assertFalse(report["execution_authority"])
  self.assertEqual((self.state/setup.FILE).read_bytes(),before)
  self.assertEqual([x[:3] for x in self.calls],[("GET","/v1/models",None),("POST","/v1/chat/completions",None)])
  payload=self.calls[-1][3];self.assertEqual(payload["model"],"synthetic");self.assertFalse(payload["stream"]);self.assertLessEqual(payload["max_tokens"],32);self.assertEqual(len(payload["messages"]),1)
  self.assertNotIn("tools",payload);self.assertNotIn("BLUSIL_LOCAL_OK",json.dumps(report))
 def test_cli_test_local_action(self):
  self.install(self.server(self.response()));root=pathlib.Path(__file__).resolve().parents[1]
  run=subprocess.run([str(root/"blusil"),"--state",str(self.state),"models","test-local","code"],cwd=root,capture_output=True,text=True,timeout=20)
  self.assertEqual(run.returncode,0,run.stderr);self.assertTrue(json.loads(run.stdout)["generation_verified"])
 def test_wrong_identity_content_or_tool_call_not_verified(self):
  for response in (self.response(model="other"),self.response(text="untrusted raw response"),self.response(finish="length"),self.response(tool_calls=[{"id":"x"}])):
   with self.subTest(response=response):
    self.install(self.server(response));r=m.test_local(self.state,"code");self.assertFalse(r["generation_verified"]);self.assertNotIn("untrusted raw",json.dumps(r))
 def test_explicit_only_no_missing_role_or_model_post(self):
  self.install(self.server(self.response(),models=False))
  result=m.test_local(self.state,"code");self.assertFalse(result["generation_verified"]);self.assertEqual(len(self.calls),1)
  with self.assertRaises(ValueError):m.test_local(self.state,"chat")
  with self.assertRaises(ValueError):m.test_local(self.state,"document")
  self.assertEqual(len(self.calls),1)
 def test_redirect_or_truncation_not_verified(self):
  for status,length in ((302,None),(200,9999),(401,None)):
   with self.subTest(status=status,length=length):
    self.install(self.server(self.response(),status=status,length=length));r=m.test_local(self.state,"code");self.assertFalse(r["generation_verified"])
if __name__=="__main__":unittest.main()
