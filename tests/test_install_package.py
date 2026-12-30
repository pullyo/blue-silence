"""Opt-in offline install smoke test; no global tool or source mutation."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('BLUSIL_TEST_PACKAGING') == '1',
                     'set BLUSIL_TEST_PACKAGING=1 with uv and cached build tools')
class PackagedInstallTests(unittest.TestCase):
    def test_offline_tool_install_and_verified_demo(self):
        uv = shutil.which('uv')
        self.assertIsNotNone(uv, 'install uv first or omit opt-in test')
        with tempfile.TemporaryDirectory(prefix='blusil-wheel-') as temp:
            root = Path(temp).resolve()
            home = root / 'home'
            home.mkdir()
            source = root / 'source checkout'
            source.mkdir()
            for name in ('pyproject.toml', 'README.md', 'README.pypi.md', 'MANIFEST.in', 'LICENSE', 'NOTICE'):
                shutil.copy2(ROOT / name, source / name)
            for name in ('ownerchef', 'examples'):
                shutil.copytree(ROOT / name, source / name,
                                ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            # Synthetic canaries model checkout-local state and credentials.
            # Never read or copy the actual user's sensitive files.
            (source / '.env.document-model.json').write_text('DO_NOT_PACKAGE_CANARY')
            (source / '.owner-chef-state').mkdir()
            (source / '.owner-chef-state' / 'private.sqlite3').write_text('DO_NOT_PACKAGE_CANARY')
            (source / 'native/blusil-core/target/release').mkdir(parents=True)
            (source / 'native/blusil-core/target/release/blusil-core').write_text('NATIVE_CANARY')
            outside = root / 'outside source'
            outside.mkdir()
            bin_dir = root / 'bin'
            # Reuse cached build dependencies, not global tool installations.
            env = dict(os.environ, HOME=str(home), UV_TOOL_DIR=str(root / 'tools'),
                       UV_TOOL_BIN_DIR=str(bin_dir), UV_CACHE_DIR=str(Path.home() / '.cache/uv'),
                       UV_PYTHON_DOWNLOADS='never', UV_OFFLINE='1',
                       PATH=os.pathsep.join([str(bin_dir), str(Path(sys.executable).parent), os.environ.get('PATH', '')]))
            env.pop('PYTHONPATH', None)
            def run(*args, timeout=30):
                result = subprocess.run(args, cwd=outside, env=env, capture_output=True,
                                        text=True, timeout=timeout)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout
            run(uv, 'tool', 'install', '--offline', '--python', sys.executable,
                str(source), timeout=120)
            # A regular install must remain runnable after the source is removed.
            shutil.rmtree(source)
            package_python = root / 'tools/blue-silence/bin/python'
            metadata = json.loads(run(package_python, '-B', '-c',
                'import importlib.metadata as m,json;d=m.distribution("blue-silence");'
                'print(json.dumps({"files":[str(p) for p in d.files],"requires":d.requires}))'))
            files = metadata['files']
            self.assertFalse(metadata['requires'])
            self.assertIn('ownerchef/assets/cauldron.gif', files)
            self.assertIn('ownerchef/skills/hwpx-edit/SKILL.md', files)
            self.assertIn('examples/settings-demo.json', files)
            self.assertTrue(any(f.endswith('/licenses/LICENSE') for f in files))
            self.assertTrue(any(f.endswith('/licenses/NOTICE') for f in files))
            self.assertFalse(any('.env.' in f or '.owner-chef-state' in f or 'private.sqlite3' in f
                                 or 'native/blusil-core' in f for f in files))
            self.assertIn('setup', run('blusil', '--help'))
            self.assertEqual(json.loads(run('blusil', 'status')), [])
            self.assertTrue((home / '.blue-silence-state/chef.sqlite3').is_file())
            self.assertFalse((outside / '.owner-chef-state').exists())
            self.assertIn('hwpx-edit', run('blusil', 'skills', 'list'))
            result = json.loads(run('blusil-demo', '--json'))
            self.assertEqual(result['before']['status'], 'READY_TO_VERIFY')
            self.assertEqual(result['failed_check']['exit_code'], 1)
            self.assertEqual(result['after']['status'], 'VERIFIED')
            self.assertEqual(result['replay_cards'], ['storage', 'summary'])
            self.assertTrue(result['screen_receipt_preserved'])
            self.assertEqual(result['attempts_after'], result['attempts_after_reverify'])
            print('Packaged verified demo:', result['elapsed_seconds'], 'seconds')
