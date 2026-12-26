from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class ChefShellTests(unittest.TestCase):
    def shell(self, state, content):
        return subprocess.run([sys.executable, "-B", "-m", "ownerchef", "--state",
                               str(state), "shell"], cwd=ROOT, input=content,
                              text=True, capture_output=True, timeout=25)

    def test_console_repl_runs_demo_and_returns_to_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            out = self.shell(Path(d)/"state", "/demo\n/status\n/exit\n")
        self.assertEqual(out.returncode,0,out.stderr)
        self.assertIn("BLUE SILENCE",out.stdout)
        self.assertIn("blusil ❯",out.stdout)
        self.assertIn("동시 작업: 저장 로직 · 설정 화면",out.stdout)
        self.assertIn("검수 통과 (VERIFIED)",out.stdout)
        self.assertNotIn('"attempt_log"',out.stdout)
        self.assertNotIn("\x1b",out.stdout)

    def test_help_and_rejects_arbitrary_shell(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"state"
            out = self.shell(path, "/help\n!touch marker\n/exit\n")
            self.assertFalse(path.exists())
        self.assertEqual(out.returncode,0,out.stderr)
        self.assertIn("/start <경로>",out.stdout)
        self.assertIn("실행하지 않았어요",out.stdout)

    def test_start_accepts_quoted_path_with_spaces_and_demo_is_repeatable(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            spec = path / "settings task.json"
            spec.write_bytes((ROOT/"examples"/"settings-demo.json").read_bytes())
            out = self.shell(path/"state",f'/start "{spec}"\n/demo\n/demo\n/exit\n')
        self.assertEqual(out.returncode,0,out.stderr)
        self.assertEqual(out.stdout.count("동시 작업: 저장 로직 · 설정 화면"),3,out.stdout)
