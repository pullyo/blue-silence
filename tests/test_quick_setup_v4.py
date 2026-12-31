import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from ownerchef import quick_setup, setup_wizard as S, console
from ownerchef.visual.setup import SetupView
from ownerchef.visual import startup, mascot
from test_work_session import Board

class QuickV4Tests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.d=Path(t.name).resolve();self.state=self.d/'state';self.exe=self.d/'codex'
        self.marker=self.d/'launched';self.exe.write_text(f'#!/bin/sh\ntouch "{self.marker}"\nexit 1\n');self.exe.chmod(0o700)
        self.log=[]
    def run_setup(self,answers,which=None):
        it=iter(answers)
        return quick_setup.run(self.state,ask=lambda label:(self.log.append(label),next(it,None))[1],
            say=self.log.append,which=which or (lambda _:str(self.exe)),cwd=self.d,interactive=False)
    def test_provider_only_non_git_nothing_required(self):
        # Explicit model selection then YES, no paths/work policy in first-run.
        cfg=self.run_setup(['2','1','1','YES'])['settings']
        self.assertIsNone(cfg['workspace'])
        self.assertEqual(cfg['project_policy'],'plan-only')
        self.assertEqual(cfg['models']['code'],{'backend':'codex-sol','executable':str(self.exe),'model':'gpt-6.2-sol'})
        self.assertTrue(all(cfg['models'][r]=={'backend':'disabled'} for r in ('chat','document','reasoning')))
        self.assertNotIn('Git 프로젝트', '\n'.join(self.log));self.assertFalse(self.marker.exists())
    def test_missing_codex_returns_offline_demo(self):
        cfg=self.run_setup(['1','1','2','2','YES'],which=lambda _:None)['settings']
        self.assertTrue(all(v=={'backend':'disabled'} for v in cfg['models'].values()))
        self.assertIsNone(cfg['workspace']);self.assertIn('not found',' '.join(self.log))
    def test_unsupported_quick_locale_transparent(self):
        cfg=self.run_setup(['3','2','YES'])['settings']
        self.assertEqual(cfg['language'],'ja')
        self.assertIn('Quick setup uses English', '\n'.join(self.log))
    def test_brand_same_art_no_color_compact(self):
        lines=[]
        view=SetupView(lines.append,width=104,height=30,color=True,interactive=True)
        view.header()
        self.assertTrue(any(mascot.starlight_rows()[0] in row for row in lines))
        self.assertIn('BLUE SILENCE  /  v0.1',' '.join(lines))
        lines=[];view=SetupView(lines.append,width=38,height=12,color=False,interactive=True)
        view.header()
        self.assertIn('BLUE SILENCE',' '.join(lines));self.assertNotIn('◆',' '.join(lines));self.assertFalse(any('\x1b' in x for x in lines))
    def test_work_missing_workspace_explicit_and_no_dispatch(self):
        repo=self.d/'repo';out=self.d/'output';repo.mkdir();out.mkdir()
        subprocess.run(['git','init','-q',str(repo)],check=True)
        (repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        subprocess.run(['git','-C',str(repo),'add','calc.py'],check=True)
        self.run_setup(['1','1','1','YES'])
        board=Board(['/work','/back','/exit'],[str(repo),str(out),'1','YES'])
        with patch.dict(os.environ,{'PATH':str(self.d)+os.pathsep+os.environ['PATH']}),patch.object(console,'ConsoleBoard',return_value=board),patch.object(console,'project_goal') as dispatch:
            self.assertEqual(console.main(self.state),0);dispatch.assert_not_called()
        cfg=S.load_settings(self.state);self.assertEqual(cfg['workspace'],{'root':str(repo),'output':str(out)})
        self.assertEqual(cfg['project_policy'],'approved-copy');self.assertFalse(self.marker.exists())
        self.assertIn('Returned to the main console',' '.join(board.lines))
    def test_work_cancel_no_save(self):
        self.run_setup(['1','1','1','YES']);before=(self.state/S.FILE).read_bytes()
        board=Board(['/work','/exit'],['quit'])
        with patch.dict(os.environ,{'PATH':str(self.d)+os.pathsep+os.environ['PATH']}),patch.object(console,'ConsoleBoard',return_value=board),patch.object(console,'project_goal') as dispatch:
            self.assertEqual(console.main(self.state),0);dispatch.assert_not_called()
        self.assertEqual((self.state/S.FILE).read_bytes(),before);self.assertFalse(self.marker.exists())
    def test_workspace_change_immediately_after_save_blocks_session(self):
        repo=self.d/'repo';out=self.d/'out';repo.mkdir();out.mkdir()
        subprocess.run(['git','init','-q',str(repo)],check=True)
        (repo/'calc.py').write_text('def total(a,b):\n    return a+b\n')
        subprocess.run(['git','-C',str(repo),'add','calc.py'],check=True)
        self.run_setup(['1','1','1','YES'])
        original=S.save_settings
        def mutate(state,cfg,**kw):
            result=original(state,cfg,**kw)
            original(state,cfg|{'project_policy':'plan-only'})
            return result
        board=Board(['/work','/exit'],[str(repo),str(out),'1','YES'])
        with patch.dict(os.environ,{'PATH':str(self.d)+os.pathsep+os.environ['PATH']}),patch.object(console,'ConsoleBoard',return_value=board),patch.object(S,'save_settings',side_effect=mutate),patch.object(console,'project_goal') as dispatch:
            self.assertEqual(console.main(self.state),0);dispatch.assert_not_called()
        self.assertFalse(board.work_mode)
        self.assertIn('STALE_WORK_PROFILE',' '.join(board.lines))
