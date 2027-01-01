"""Actual entry-point copy tests: bounded support inventory stays out of model context."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ownerchef import project_cake as cake

CLI = Path(__file__).resolve().parents[1] / 'blusil'

class CopyInventoryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = root / 'repo'
        self.repo.mkdir()
        self.out = root / 'output'
        self.out.mkdir()
        self.state = root / 'state'
        self.src = self.repo / 'calc.py'
        self.src.write_text('MARKER = "\ufaff"\ndef add(a,b):\n    return a-b\n')
        (self.repo/'tests').mkdir()
        (self.repo/'tests/test_calc.py').write_text(
            'import os, unittest\nfrom pathlib import Path\nfrom calc import add\n'
            'class T(unittest.TestCase):\n'
            '    def test_copy(self):\n'
            '        self.assertEqual(add(2,3),5)\n'
            '        self.assertTrue(os.access("launch",os.X_OK))\n'
            '        self.assertEqual(Path("assets/icon.gif").read_bytes(),b"GIF89a-copy-only")\n'
            '        self.assertTrue(Path("LICENSE").is_file())\n')
        (self.repo/'assets').mkdir()
        (self.repo/'assets/icon.gif').write_bytes(b'GIF89a-copy-only')
        (self.repo/'assets/oversize.gif').write_bytes(b'GIF89a'+b'x'*cake.MAX_FILE_BYTES)
        (self.repo/'assets/fake.gif').write_bytes(b'not an image')
        (self.repo/'assets/secret.gif').write_bytes(b'GIF89a-private')
        (self.repo/'assets/symlink.gif').symlink_to('icon.gif')
        (self.repo/'launch').write_text('#!/usr/bin/env python3\nprint("copy-only")\n')
        (self.repo/'launch').chmod(0o700)
        (self.repo/'LICENSE').write_text('License metadata')
        (self.repo/'private.env').write_text('PRIVATE_KEY=hidden')
        (self.repo/'ordinary').write_text('arbitrary extensionless content')
        subprocess.run(['git','init','-q',self.repo],check=True)
        subprocess.run(['git','-C',self.repo,'add','.'],check=True)
        (self.repo/'assets/untracked.gif').write_bytes(b'GIF89a-untracked')

    def cli(self,*args,code=0):
        result=subprocess.run([sys.executable,'-B',CLI,'--state',self.state,'project',*args],
                              capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,code,result.stdout+result.stderr)
        return json.loads(result.stdout or result.stderr)

    def plan(self):
        return self.cli('edit-plan',self.repo,'--output-dir',self.out,'--file','calc.py',
                        '--function','add','--request','Fix add calculation',
                        '--before','return a-b','--after','return a+b')

    def test_inventory_and_real_cli_copy(self):
        p=cake.load_project(self.repo)
        self.assertIn('calc.py',p.files)
        self.assertEqual(set(p.support_files),{'assets/icon.gif','launch','LICENSE'})
        self.assertEqual(p.coverage['copy_only'],3)
        self.assertEqual(p.coverage['indexed']+p.coverage['copy_only']+p.coverage['skipped'],
                         p.coverage['tracked'])
        self.assertNotIn('assets/icon.gif',str(cake.search(p,'copy-only')))
        plan=self.plan()
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'])
        self.assertEqual(copied['status'],'VERIFIED_COPY')
        artifact=Path(copied['receipt']['artifact'])
        self.assertEqual((artifact/'assets/icon.gif').read_bytes(),b'GIF89a-copy-only')
        self.assertTrue(os.access(artifact/'launch',os.X_OK))
        self.assertEqual(set(p.files)|set(p.support_files),
                         {f.relative_to(artifact).as_posix() for f in artifact.rglob('*') if f.is_file()})
        tested=self.cli('test-run',plan['id'],'--approval',copied['test_approval'],'--trust-project-code')
        self.assertEqual(tested['status'],'TESTS_PASSED')
        self.assertIn('return a-b',self.src.read_text())

    def test_support_content_change_invalidates_plan(self):
        plan=self.plan()
        (self.repo/'assets/icon.gif').write_bytes(b'GIF89a-new')
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'],code=2)
        self.assertEqual(copied['status'],'BLOCKED')
        self.assertEqual(copied['reason'],'STALE_PROJECT_SNAPSHOT')

    def test_support_copy_mode_tamper_invalidates_receipt(self):
        plan=self.plan()
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'])
        artifact=Path(copied['receipt']['artifact'])
        (artifact/'launch').chmod(0o600)
        status=self.cli('edit-status',plan['id'],code=2)
        self.assertEqual(status['status'],'BLOCKED')
        self.assertEqual(status['reason'],'ARTIFACT_OR_SOURCE_MISMATCH')

    def test_support_read_and_write_denied(self):
        p=cake.load_project(self.repo)
        with self.assertRaises(ValueError):
            cake.read_excerpt(p,'assets/icon.gif',1,1,p.snapshot_sha256)
        with self.assertRaises(ValueError):
            cake.read_excerpt(p,'launch',1,1,p.snapshot_sha256)
        result=self.cli('edit-plan',self.repo,'--output-dir',self.out,'--file','launch',
                        '--function','add','--request','Modify launcher',
                        '--before','copy-only','--after','changed',code=2)
        self.assertNotEqual(result.get('status'),'WAITING_APPROVAL')

    def test_skipped_tracked_test_module_blocks_execution(self):
        missing=self.repo/'tests/test_hidden.py'
        missing.write_text('import unittest\n# unsafe \u202e control')
        subprocess.run(['git','-C',self.repo,'add',missing],check=True)
        plan=self.plan()
        self.assertEqual(plan['plan']['coverage']['omitted_test_python'],1)
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'])
        self.assertEqual(copied['status'],'VERIFIED_COPY')
        tested=self.cli('test-run',plan['id'],'--approval',copied['test_approval'],
                        '--trust-project-code',code=2)
        self.assertEqual(tested['reason'],'INCOMPLETE_TEST_INVENTORY')
        self.assertIsNone(tested['test_receipt'])

    def test_tracked_symlink_replaced_by_regular_file_still_excluded(self):
        path=self.repo/'assets/symlink.gif'
        path.unlink()
        path.write_bytes(b'GIF89a-now-regular')
        self.assertNotIn('assets/symlink.gif',cake.load_project(self.repo).support_files)

    def test_asset_tamper_invalidates_receipt(self):
        plan=self.plan()
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'])
        artifact=Path(copied['receipt']['artifact'])
        (artifact/'assets/icon.gif').write_bytes(b'GIF89a-changed')
        status=self.cli('edit-status',plan['id'],code=2)
        self.assertEqual(status['reason'],'ARTIFACT_OR_SOURCE_MISMATCH')

    def test_source_index_mode_change_invalidates_plan(self):
        plan=self.plan()
        subprocess.run(['git','-C',self.repo,'update-index','--chmod=-x','launch'],check=True)
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'],code=2)
        self.assertEqual(copied['reason'],'STALE_PROJECT_SNAPSHOT')

    def test_support_never_crowds_out_source_budget(self):
        from unittest.mock import patch
        with patch.object(cake,'MAX_FILES',2):
            p=cake.load_project(self.repo)
        self.assertEqual(set(p.files),{'calc.py','tests/test_calc.py'})
        self.assertEqual(p.support_files,{})

    def test_worktree_executable_change_invalidates_plan_even_before_staging(self):
        plan=self.plan()
        (self.repo/'launch').chmod(0o600)
        copied=self.cli('edit-run',plan['id'],'--approval',plan['approval'],code=2)
        self.assertEqual(copied['reason'],'STALE_PROJECT_SNAPSHOT')
