import json
import tempfile
import unittest
from pathlib import Path
from ownerchef.agent_runtime import AgentController
from ownerchef.store import state_root, locked, connect

class FileAgentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.source=self.root/'example.py'
        self.source.write_text('def add(a, b):\n    return a - b\n',encoding='utf-8')
        self.state=state_root(self.root/'state')
        self.lock=locked(self.state); self.lock.__enter__()
        self.addCleanup(self.lock.__exit__,None,None,None)
        self.con=connect(self.state); self.db=self.con.__enter__()
        self.addCleanup(self.con.__exit__,None,None,None)
        self.ctl=AgentController(self.db,self.state)

    def plan(self,tool,args,output=False):
        return self.ctl.create('inspect or revise selected file',source=self.source,
            output=self.root if output else None,
            infer=lambda _:json.dumps({'calls':[{'tool':tool,'arguments':args}]}))

    def test_search_actual_python_file(self):
        p=self.plan('file.search',{'query':'return','limit':3})
        r=self.ctl.run(p['id'],p['approval'])
        self.assertEqual(r['status'],'COMPLETED_READ_ONLY')
        self.assertEqual(r['steps'][0]['receipt']['result']['matches'][0]['line'],2)

    def test_edit_copy_and_verify_syntax_no_execution(self):
        old=self.source.read_bytes()
        p=self.plan('file.replace',{'before':'return a - b','after':'return a + b'},True)
        r=self.ctl.run(p['id'],p['approval'])
        self.assertEqual(r['status'],'VERIFIED')
        proof=r['steps'][0]['receipt']['result']
        path=Path(proof['artifact'])
        self.assertEqual(path.read_bytes(),old.replace(b'a - b',b'a + b'))
        self.assertEqual(self.source.read_bytes(),old)
        self.assertEqual(proof['syntax'],'python-compile-only')
        self.assertFalse(proof['executed'])
        path.write_text('changed')
        self.assertEqual(self.ctl.status(p['id'])['status'],'BLOCKED')

    def test_stale_source_no_output(self):
        p=self.plan('file.replace',{'before':'a - b','after':'a + b'},True)
        self.source.write_text('changed')
        self.assertEqual(self.ctl.run(p['id'],p['approval'])['reason'],'STALE_OBSERVATION')
        self.assertFalse(list(self.root.glob('blusil-file-*')))

    def test_scope_ambiguous_invalid_and_missing_output(self):
        for args,output in [({'before':'a','after':'x'},True),
                            ({'before':'return a - b','after':'return )'},True),
                            ({'before':'return a - b','after':'return a + b'},False),
                            ({'before':'return a - b','after':'return a + b','path':'x'},True)]:
            with self.subTest(args=args),self.assertRaises(ValueError):
                self.plan('file.replace',args,output)
        self.assertFalse(list(self.root.glob('blusil-file-*')))

    def test_followup_uses_verified_copy(self):
        p=self.plan('file.replace',{'before':'a - b','after':'a + b'},True)
        r=self.ctl.run(p['id'],p['approval'])
        self.assertEqual(r['status'],'VERIFIED')
        next_job=self.ctl.create_next(p['id'],'search edited file',infer=lambda _:json.dumps(
            {'calls':[{'tool':'file.search','arguments':{'query':'a + b','limit':2}}]}))
        result=self.ctl.run(next_job['id'],next_job['approval'])
        self.assertEqual(result['steps'][0]['receipt']['result']['matches'][0]['line'],2)

    def test_overlapping_match_rejected(self):
        self.source=self.root/'example.txt'
        self.source.write_text('aaa')
        with self.assertRaises(ValueError):
            self.plan('file.replace',{'before':'aa','after':'x'},True)

    def test_code_is_never_executed(self):
        marker=self.root/'should-not-exist'
        self.source.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\nvalue = 1\n')
        p=self.plan('file.replace',{'before':'value = 1','after':'value = 2'},True)
        self.assertEqual(self.ctl.run(p['id'],p['approval'])['status'],'VERIFIED')
        self.assertFalse(marker.exists())

    def test_json_syntax_validation_and_search_cli(self):
        import subprocess
        import sys
        self.source=self.root/'settings.json'
        self.source.write_text('{"limit": 5}')
        with self.assertRaises(ValueError):
            self.plan('file.replace',{'before':'5','after':'}'},True)
        p=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'blusil'),
                          'tools','search',str(self.source),'limit'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout)['matched_lines'],1)
