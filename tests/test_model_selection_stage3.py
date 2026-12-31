import unittest
import tempfile
import sys
from pathlib import Path
from unittest.mock import patch
from ownerchef import setup_wizard as S, model_connections as M
class Selection(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.state=Path(self.tmp.name)/'state'
        self.exe=str(Path(sys.executable).resolve())
        self.cfg=dict(schema=S.SCHEMA,models={r:{'backend':'disabled'} for r in S.ROLES},workspace=None,project_policy='plan-only',network_enabled=False,automatic_api_fallback=False)
        S.save_settings(self.state,self.cfg)
    def test_preview_no_change_and_explicit_activation(self):
        with patch.object(M.shutil,'which',return_value=self.exe),patch.object(M,'_probe_codex') as probe:
            result=M.connect_codex(self.state,self.exe,'gpt-6.2-sol',activate=False)
            self.assertEqual(result['status'],'PREVIEW');self.assertEqual(S.load_settings(self.state),self.cfg)
            self.assertEqual(M.connect_codex(self.state,self.exe,'gpt-6.2-sol',activate=True)['status'],'CONFIGURED')
            probe.assert_not_called()
        self.assertEqual(S.load_settings(self.state)['models']['code']['model'],'gpt-6.2-sol')
        self.assertEqual(S.load_settings(self.state)['project_policy'],'plan-only')
    def test_unknown_model_and_mismatched_path_rejected(self):
        with patch.object(M.shutil,'which',return_value=self.exe):
            for path,model in [(self.exe,'unverified-model'),('/usr/bin/true','gpt-6.2-sol')]:
                with self.assertRaises(ValueError):M.connect_codex(self.state,path,model,activate=True)
        self.assertEqual(S.load_settings(self.state),self.cfg)
    def test_disabled_requires_explicit_profile(self):
        with self.assertRaises(ValueError):M.require_codex_profile(self.state)
    def test_status_distinct(self):
        result=M.status(self.state)
        self.assertEqual(result['profiles']['code']['model_support'],'NOT_APPLICABLE')
        self.assertFalse(result['profiles']['code']['generation_verified'])
        self.assertEqual(result['supported_models']['codex-sol'],['gpt-6.2-sol'])
    def test_registered_path_change_and_invalid_model_fail_closed(self):
        with patch.object(M.shutil,'which',return_value=self.exe):
            M.connect_codex(self.state,self.exe,'gpt-6.2-sol',activate=True)
            self.assertEqual(M.require_codex_profile(self.state),self.exe)
        with patch.object(M.shutil,'which',return_value='/usr/bin/true'):
            with self.assertRaisesRegex(ValueError,'CODEX_EXECUTABLE_UNVERIFIED'):M.require_codex_profile(self.state)
        cfg=S.load_settings(self.state);cfg['models']['code']['model']='gpt-other'
        with self.assertRaises(ValueError):S.save_settings(self.state,cfg)
    def test_active_codex_status_login_not_generation(self):
        with patch.object(M.shutil,'which',return_value=self.exe):
            M.connect_codex(self.state,self.exe,'gpt-6.2-sol',activate=True)
            with patch.object(M,'_probe_codex',return_value='LOCAL_LOGIN_CONFIRMED') as probe:
                row=M.status(self.state)['profiles']['code'];probe.assert_not_called()
                self.assertEqual(row['authentication'],'UNVERIFIED')
                row=M.status(self.state,probe=True)['profiles']['code'];probe.assert_called_once()
                self.assertEqual(row['authentication'],'LOCAL_LOGIN_CONFIRMED')
                self.assertFalse(row['generation_verified']);self.assertFalse(row['execution_verified'])
                self.assertEqual(row['model_support'],'ADAPTER_SUPPORTED_ACCOUNT_UNVERIFIED')
