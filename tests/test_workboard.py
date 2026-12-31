"""Black-box console checks: workflow, evidence, and safe input."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class WorkboardTests(unittest.TestCase):
    def run_shell(self, state, commands):
        p = subprocess.run([sys.executable, "-B", "-m", "ownerchef", "--state",
                            str(state), "shell"], cwd=ROOT, input=commands,
                           text=True, capture_output=True, timeout=25, check=True)
        self.assertNotIn("\x1b", p.stdout)
        return p.stdout

    def test_empty_enter_is_idle_and_does_not_start_demo(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state"
            out = self.run_shell(state, "\n/exit\n")
            self.assertFalse(state.exists())
        self.assertIn("/work · 프로젝트 선택", out)
        self.assertNotIn("자연어로 작업을 요청하세요.", out)
        self.assertNotIn("검수 통과 (VERIFIED)", out)

    def test_explicit_demo_shows_real_board_phases(self):
        with tempfile.TemporaryDirectory() as d:
            out = self.run_shell(Path(d) / "state", "/demo\n/exit\n")
        self.assertIn("목표:", out)
        self.assertIn("동시 작업: 저장 로직 · 설정 화면", out)
        self.assertLess(out.index("통합 요약 [대기]"), out.index("통합 요약 [작업 중]"))
        self.assertLess(out.index("통합 요약 [작업 중]"), out.index("독립 검수 [검사 중]"))
        self.assertIn("검수 통과 (VERIFIED)", out)
        self.assertIn("모의 작업",out)
        self.assertIn("storage.txt",out)
        self.assertNotIn("100% 검수 통과",out)
        self.assertNotIn('"job_id":',out)

    def test_inspect_reopens_persisted_changed_files_and_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state"
            first = self.run_shell(state, "demo\n/exit\n")
            job = next(x.strip().split()[-1] for x in first.splitlines()
                       if x.strip().startswith("자세히: /inspect "))
            detail = self.run_shell(state, "/inspect " + job + "\n/exit\n")
            result = next(state.glob("result-*"))
            (result / "storage.txt").write_text("changed\n")
            stale = self.run_shell(state, "/inspect " + job + "\n/exit\n")
        for name in ("storage.txt", "screen.txt", "summary.txt"):
            self.assertIn(name, detail)
        self.assertIn("fixture-ready/v1", detail)
        self.assertIn("종료 코드 0", detail)
        self.assertIn("ready checks passed", detail)
        self.assertIn("책갈피", detail)
        self.assertIn('"job_id":',detail)
        self.assertIn("중단 (BLOCKED)", stale)
        self.assertIn("현재 유효한 통과 기록 없음", stale)
        self.assertIn("과거 검수 기록", stale)

    def test_unknown_input_remains_non_executable(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state"
            out = self.run_shell(state, "/inspect\n!touch marker\n/exit\n")
            self.assertFalse(list(state.glob("result-*")))
        self.assertIn("먼저 데모를 실행", out)
        self.assertIn("실행하지 않았어요", out)
