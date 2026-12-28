"""Check the offline checkout installer against actual executable entry points."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CheckoutInstallTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.home = root / 'fake home'
        self.home.mkdir()
        self.cwd = root / 'outside checkout'
        self.cwd.mkdir()
        self.bin = self.home / '.local/bin'
        self.command = self.bin / 'blusil'
        # Use a source-only copy; never create state in the real checkout.
        self.checkout = root / 'Blue Silence checkout'
        self.checkout.mkdir()
        for name in ('blusil', 'kimjang', 'install'):
            shutil.copy2(ROOT / name, self.checkout / name)
        for name in ('ownerchef', 'examples'):
            shutil.copytree(ROOT / name, self.checkout / name,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        self.env = dict(os.environ, HOME=str(self.home),
                        PATH=os.pathsep.join((str(self.bin), str(Path(sys.executable).parent), os.environ.get('PATH', ''))))
        self.env.pop('PYTHONPATH', None)

    def run_command(self, *args, env=None):
        return subprocess.run(args, cwd=self.cwd, env=self.env if env is None else env,
                              capture_output=True, text=True, timeout=20)

    def install(self, *args):
        return self.run_command(self.checkout / 'install', *args)

    def test_local_install_runs_from_other_directory_and_keeps_checkout_state(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.command.is_symlink())
        self.assertEqual(self.command.resolve(), self.checkout / 'blusil')
        self.assertFalse((self.checkout / '.owner-chef-state').exists())
        help_result = self.run_command('blusil', '--help')
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn('setup', help_result.stdout)
        status = self.run_command('blusil', 'status')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout), [])
        self.assertTrue((self.checkout / '.owner-chef-state/chef.sqlite3').is_file())
        self.assertFalse((self.cwd / '.owner-chef-state').exists())
        skills = self.run_command('blusil', 'skills', 'list')
        self.assertEqual(skills.returncode, 0, skills.stderr)
        self.assertIn('hwpx-edit', skills.stdout)
        # Keep the existing historical launchers operational.
        self.assertEqual(self.run_command(self.checkout / 'kimjang', '--help').returncode, 0)
        self.assertEqual(subprocess.run([sys.executable, '-B', '-m', 'ownerchef', '--help'],
                                       cwd=self.checkout, env=self.env, capture_output=True, timeout=20).returncode, 0)
        self.assertEqual(self.install().returncode, 0)
        self.assertTrue(self.command.is_symlink())

    def test_install_reports_path_and_works_without_bin_on_path(self):
        env = dict(self.env, PATH=str(Path(sys.executable).parent) + os.pathsep + '/usr/bin:/bin')
        result = self.run_command(self.checkout / 'install', env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('export PATH=', result.stdout)
        self.assertIn(str(self.bin), result.stdout)
        help_result = self.run_command(self.command, '--help', env=env)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn('setup', help_result.stdout)

    def test_install_refuses_existing_file_or_dangling_link(self):
        self.bin.mkdir(parents=True)
        self.command.write_text('do not overwrite')
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.command.read_text(), 'do not overwrite')
        self.command.unlink()
        missing = self.home / 'missing target'
        self.command.symlink_to(missing)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.command.readlink(), missing)

    def test_custom_bin_directory_and_uninstall_leave_state_untouched(self):
        alternate = self.home / 'custom programs'
        result = self.install('--bin-dir', str(alternate))
        self.assertEqual(result.returncode, 0, result.stderr)
        command = alternate / 'blusil'
        self.assertTrue(command.is_symlink())
        state = self.home / 'state'
        status = self.run_command(command, '--state', state, 'status')
        self.assertEqual(status.returncode, 0, status.stderr)
        result = self.install('--bin-dir', str(alternate), '--uninstall')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(command.is_symlink())
        self.assertTrue((state / 'chef.sqlite3').is_file())
        command.write_text('foreign executable')
        self.assertNotEqual(self.install('--bin-dir', str(alternate), '--uninstall').returncode, 0)
        self.assertEqual(command.read_text(), 'foreign executable')
