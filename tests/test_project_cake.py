import json
from pathlib import Path
import subprocess
import tempfile
import unittest

class ProjectCakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        subprocess.run(['git','init','-q',str(self.root)],check=True)
        (self.root/'pkg').mkdir()
        (self.root/'pkg/__init__.py').write_text('')
        (self.root/'pkg/calc.py').write_text('def total_price(price, count):\n    return price + count\n')
        (self.root/'pkg/app.py').write_text('from .calc import total_price\nprint(total_price(2, 3))\n')
        (self.root/'README.md').write_text('Sample project\n')
        (self.root/'private.env').write_text('PRIVATE_VALUE=hidden')
        (self.root/'outside.py').symlink_to('/etc/passwd')
        subprocess.run(['git','-C',str(self.root),'add','pkg','README.md','outside.py','private.env'],check=True)
        (self.root/'untracked.py').write_text('SECRET=1')

    def test_tracked_project_graph_and_scope(self):
        from ownerchef.project_cake import load_project
        p=load_project(self.root)
        self.assertEqual(set(p.files),{'pkg/__init__.py','pkg/calc.py','pkg/app.py','README.md'})
        self.assertEqual(p.links['pkg/app.py'],('pkg/calc.py',))
        self.assertEqual(p.coverage['skipped'],2)
        self.assertEqual(p.symbols['pkg/calc.py'][0]['name'],'total_price')

    def test_relevant_search_and_bound_source(self):
        from ownerchef.project_cake import load_project,search,read_excerpt
        p=load_project(self.root)
        result=search(p,'total_price',limit=3)
        self.assertEqual(result['matches'][0]['path'],'pkg/calc.py')
        hit=read_excerpt(p,'pkg/calc.py',1,2,p.snapshot_sha256)
        self.assertIn('return price + count',hit['text'])
        with self.assertRaises(ValueError):
            read_excerpt(p,'../secret.py',1,2,p.snapshot_sha256)
        with self.assertRaises(ValueError):
            read_excerpt(p,'pkg/calc.py',1,2,'0'*64)
        (self.root/'pkg/calc.py').write_text('changed')
        with self.assertRaises(ValueError):
            read_excerpt(p,'pkg/calc.py',1,2,p.snapshot_sha256)

    def test_multiline_query_preserves_text_and_scope(self):
        from ownerchef.project_cake import load_project, search
        project = load_project(self.root)
        query = "total_price\r\n\t설명 👩\u200d💻"
        result = search(project, query, limit=3)
        self.assertEqual(result["query"], query)
        self.assertEqual(result["matches"][0]["path"], "pkg/calc.py")
        self.assertFalse(result["execution_authority"])
        for unsafe in ("total_price\x00", "total_price\u202e", "a\u200db"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                search(project, unsafe)

    def test_model_choices_only_from_offered_paths_and_read_only(self):
        from ownerchef.project_cake import explore
        received=[]
        def infer(raw):
            received.append(json.loads(raw))
            return json.dumps({'calls':[{'tool':'project.read','arguments':{'path':'pkg/calc.py','first':1,'last':2}}]})
        result=explore(self.root,'total_price 계산 오류',infer=infer)
        self.assertEqual(result['status'],'COMPLETED_READ_ONLY')
        self.assertFalse(result['execution_authority'])
        self.assertEqual(result['excerpts'][0]['path'],'pkg/calc.py')
        self.assertNotIn('untracked.py',str(received))
        self.assertLessEqual(result['model_input_bytes'],8000)
        for path in ('../secret.py','untracked.py','outside.py'):
            with self.assertRaises(ValueError):
                explore(self.root,'total_price',infer=lambda _:json.dumps({'calls':[{'tool':'project.read','arguments':{'path':path,'first':1,'last':1}}]}))

    def test_change_during_model_selection_denied(self):
        from ownerchef.project_cake import explore
        def infer(_):
            (self.root/'pkg/calc.py').write_text('def total_price(): return 0')
            return '{"calls":[{"tool":"project.read","arguments":{"path":"pkg/calc.py","first":1,"last":1}}]}'
        with self.assertRaisesRegex(ValueError,'STALE'):
            explore(self.root,'total_price',infer=infer)

    def test_real_cli_search(self):
        import sys
        p=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'blusil'),
            'project','search',str(self.root),'total_price'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout)['matches'][0]['path'],'pkg/calc.py')

    def test_model_overlong_range_is_attenuated(self):
        from ownerchef.project_cake import explore
        r=explore(self.root,'total_price',infer=lambda _: '{"calls":[{"tool":"project.read","arguments":{"path":"pkg/calc.py","first":1,"last":99}}]}')
        self.assertEqual(r['excerpts'][0]['last'],2)
        self.assertTrue(r['excerpts'][0]['range_limited'])
