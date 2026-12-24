import unittest
from io import BytesIO
from zipfile import ZipFile
from ownerchef.tool_registry import builtin_registry, ToolRegistry, ToolSpec
from ownerchef import real_document as doc

class ToolRegistryTests(unittest.TestCase):
    def setUp(self):
        b=BytesIO()
        with ZipFile(b,'w') as z:
            z.writestr('mimetype','application/hwp+zip')
            z.writestr('Contents/section0.xml','<hp:p xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:t>Old</hp:t></hp:p>')
        self.original=b.getvalue()
        self.registry=builtin_registry()

    def test_registered_real_read_and_edit(self):
        self.assertEqual({x['name'] for x in self.registry.catalog()}, {'document.inspect','document.search','document.replace'})
        args={'limit': 5}
        bound=self.registry.bind('document.inspect',args,self.original)
        result=self.registry.invoke('document.inspect', args,self.original,allowed={'document.inspect'},binding=bound)
        self.assertEqual(result['text_runs'],[{'text':'Old','matches':1}])
        args={'before':'Old','after':'New'}
        bound=self.registry.bind('document.replace', args,self.original)
        changed=self.registry.invoke('document.replace',args,self.original,allowed={'document.replace'},binding=bound)
        self.assertEqual(doc.texts(doc.read_package(changed)[1]),{'New':1})

    def test_unknown_extra_scope_and_stale_arguments_rejected(self):
        args={'before':'Old','after':'New'}
        bound=self.registry.bind('document.replace', args,self.original)
        for name, parameters, source, scope in [('unknown',args,self.original,{'unknown'}),('document.replace',args|{'path':'/tmp/x'},self.original,{'document.replace'}),('document.replace',args|{'after':'Other'},self.original,{'document.replace'}),('document.replace',args,self.original+b'changed',{'document.replace'}),('document.replace',args,self.original,{'document.inspect'})]:
            with self.subTest(name=name,parameters=parameters,scope=scope), self.assertRaises(ValueError):
                self.registry.invoke(name,parameters,source,allowed=scope,binding=bound)

    def test_cli_catalog_exists(self):
        import subprocess
        import sys
        import json
        from pathlib import Path
        p=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'blusil'),'tools','list'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(len(json.loads(p.stdout)['tools']),5)
