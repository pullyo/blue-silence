import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class TerminalBoard(unittest.TestCase):
    def test_menu_demo_streams_parallel_batch_and_final_verdict(self):
        with tempfile.TemporaryDirectory() as t:
            p = subprocess.run([sys.executable, "-B", "-m", "ownerchef", "--state",
                                str(Path(t)/"state"), "ui"], input="1\n0\n", text=True,
                               capture_output=True, cwd=ROOT, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("BLUE SILENCE", p.stdout)
        self.assertIn("동시 작업: 저장 로직 · 설정 화면", p.stdout)
        self.assertLess(p.stdout.index("동시 작업:"), p.stdout.index("작업 중: 통합 요약"))
        self.assertIn("검수 통과 (VERIFIED)", p.stdout)
        self.assertNotIn('"attempt_log"', p.stdout)
        self.assertNotIn("\x1b", p.stdout)

    def test_explicit_spec_and_input_error(self):
        with tempfile.TemporaryDirectory() as t:
            args = [sys.executable,"-B","-m","ownerchef","--state",str(Path(t)/"state"),"ui"]
            p = subprocess.run(args + ["missing.json"], text=True,capture_output=True,
                               cwd=ROOT,timeout=15)
            self.assertEqual(p.returncode,2)
            self.assertIn("열 수 없어요",p.stdout)
            p = subprocess.run(args + ["examples/settings-demo.json"],text=True,capture_output=True,
                               cwd=ROOT,timeout=15)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertIn("검수 통과 (VERIFIED)",p.stdout)
