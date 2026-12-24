import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
class MCPBridgeTests(unittest.TestCase):
    def test_real_stdio_discovery_exact_once_and_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            base=[sys.executable,'-B',str(ROOT/'blusil'),'--state',str(Path(folder)/'state'),'mcp']
            def call(*args,ok=True):
                p=subprocess.run(base+list(args),capture_output=True,text=True,timeout=15)
                self.assertEqual(p.returncode==0,ok,p.stderr+p.stdout)
                return json.loads(p.stdout) if ok else None
            tools=call('list')
            self.assertIn('text.stats',[x['name'] for x in tools['tools']])
            plan=call('plan','text.stats','--args','{"text":"한글 test"}')
            self.assertEqual(plan['status'],'WAITING_APPROVAL')
            call('run',plan['id'],'--approval','wrong',ok=False)
            done=call('run',plan['id'],'--approval',plan['approval'])
            self.assertEqual(done['status'],'COMPLETED_UNVERIFIED')
            self.assertEqual(done['receipt']['result']['structuredContent']['utf8_bytes'],11)
            self.assertEqual(done['receipt']['result_trust'],'untrusted_mcp_output')
            call('run',plan['id'],'--approval',plan['approval'],ok=False)
            self.assertTrue(call('status',plan['id'])['consumed'])
            call('plan','text.stats','--args','{"text":"test","command":"no"}',ok=False)
            call('plan','unknown','--args','{}',ok=False)

    def test_explicit_local_server_legacy_protocol_and_stale_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); cfg=root/'mcp.json'
            data={'name':'trusted-test','command':sys.executable,'args':['-I','-B',str(ROOT/'ownerchef/mcp_server.py')],'protocol':'2025-11-25','allow_tools':['text.sha256']}
            cfg.write_text(json.dumps(data))
            base=[sys.executable,'-B',str(ROOT/'blusil'),'--state',str(root/'state'),'mcp']
            def call(*args,ok=True):
                p=subprocess.run(base+list(args),capture_output=True,text=True,timeout=15)
                self.assertEqual(p.returncode==0,ok,p.stderr+p.stdout)
                return json.loads(p.stdout) if ok else None
            call('list','--config',str(cfg),ok=False)
            out=call('list','--config',str(cfg),'--trust-local-server')
            self.assertEqual([t['name'] for t in out['tools']],['text.sha256'])
            plan=call('plan','text.sha256','--args','{"text":"abc"}','--config',str(cfg),'--trust-local-server')
            done=call('run',plan['id'],'--approval',plan['approval'],'--trust-local-server')
            self.assertEqual(done['receipt']['result']['structuredContent']['sha256'],'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
            plan=call('plan','text.sha256','--args','{"text":"abc"}','--config',str(cfg),'--trust-local-server')
            cfg.write_text(json.dumps(data,indent=2))
            call('run',plan['id'],'--approval',plan['approval'],'--trust-local-server',ok=False)

    def test_external_shell_and_inline_interpreter_rejected(self):
        from ownerchef.mcp_bridge import config
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'mcp.json'
            for command,args in [('/bin/sh',['-c','true']),(sys.executable,['-c','print(1)'])]:
                p.write_text(json.dumps({'name':'test','command':command,'args':args,'protocol':'2025-11-25','allow_tools':['text.stats']}))
                with self.assertRaises(ValueError): config(p,trusted=True)
