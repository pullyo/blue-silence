import base64
import errno
import re
import fcntl
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import termios
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]

def start_pty(columns=100, reduced=False, rows=30, commands=b"/exit\n", wait_after_prompt=0, term_program="Apple_Terminal", multiplexer=False, banner="cauldron", wait_for_frames=0, require_echo=False, language=None, no_color=False):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
    env = os.environ | {"TERM":"xterm-256color","COLUMNS":str(columns),"LINES":str(rows)}
    env["TERM_PROGRAM"] = term_program
    env["OWNER_CHEF_BANNER"] = banner
    env.pop("TMUX", None)
    env.pop("STY", None)
    if multiplexer:
        env["TMUX"] = "fixture"
    env.pop("OWNER_CHEF_NO_MOTION",None)
    env.pop("NO_COLOR",None)
    if reduced:
        env["OWNER_CHEF_NO_MOTION"]="1"
    if no_color:
        env["NO_COLOR"]="1"
    state = tempfile.TemporaryDirectory(prefix="ownerchef-pty-")
    state_path = Path(state.name) / "state"
    if language is not None:
        from ownerchef import setup_wizard as setup
        setup.save_settings(state_path, {"schema":setup.SCHEMA,"language":language,
            "models":{role:{"backend":"disabled"} for role in setup.ROLES},"workspace":None,
            "project_policy":"plan-only","network_enabled":False,"automatic_api_fallback":False})
    child = subprocess.Popen([sys.executable,"-B","-m","ownerchef","--state",str(state_path),"shell"],
        cwd=ROOT, stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    raw = b""
    sent = False
    prompt_at = None
    try:
        until = time.monotonic() + 8
        while time.monotonic() < until:
            if (prompt_at is not None and not sent and time.monotonic() >= prompt_at + wait_after_prompt
                    and raw.count(b"\x1b[21A") >= wait_for_frames):
                if require_echo and not termios.tcgetattr(master)[3] & termios.ECHO:
                    raise AssertionError("splash disabled terminal input echo")
                os.write(master, commands)
                sent = True
            if not select.select([master],[],[],.05)[0]:
                continue
            try:
                data = os.read(master,65536)
            except OSError as exc:
                if exc.errno == errno.EIO: break
                raise
            if not data: break
            raw += data
            if prompt_at is None and "blusil ❯".encode() in raw:
                prompt_at = time.monotonic()
        try:
            code = child.wait(timeout=2)
        except subprocess.TimeoutExpired as exc:
            raise AssertionError(f"PTY child timed out (commands sent={sent}): {raw[-6000:]!r}") from exc
        if code != 0 or not sent:
            raise AssertionError(f"PTY child exited {code} (commands sent={sent}): {raw[-6000:]!r}")
        return raw
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(master)
        state.cleanup()

class LogoTests(unittest.TestCase):
    def test_animation_draws_then_returns_to_input(self):
        output = start_pty(wait_for_frames=12).decode()
        before, after = output.split("blusil ❯", 1)
        self.assertIn("BLUE SILENCE", before)
        self.assertIn("작업 분배 · 병렬 실행 · 독립 검수", output)
        self.assertIn("\x1b[48;2;", output)
        self.assertNotIn("▀", output)
        self.assertNotIn("▄", output)
        self.assertNotIn("╭─────────────────", output)
        self.assertGreaterEqual(after.count("\x1b[21A"), 12)
        self.assertIn("/exit", after)

    def test_animation_preserves_terminal_echo_while_waiting(self):
        output = start_pty(wait_for_frames=1, require_echo=True)
        self.assertIn(b"/exit", output)

    def test_bubbles_move_but_the_pot_is_fixed(self):
        from ownerchef import cauldron
        frames = [cauldron.pixels(i) for i in range(cauldron.FRAMES)]
        self.assertEqual(len(set(frames)), cauldron.FRAMES)
        self.assertTrue(all(len(f) == 34 and all(len(row) == 32 for row in f) for f in frames))
        self.assertTrue(all(f[12:] == frames[0][12:] for f in frames))
        self.assertTrue(all("s" in "".join(f[:8]) for f in frames))

    def test_static_modes_do_not_rewind_cursor(self):
        for config in ({"reduced":True},{"columns":34},{"rows":7}):
            with self.subTest(config=config):
                output=start_pty(**config)
                self.assertIn(b"BLUE SILENCE",output)
                self.assertNotIn(b"\x1b[18A",output)
                self.assertNotIn(b"\x1b[21A",output)

    def test_default_apple_terminal_explains_optional_chat_and_explicit_demo(self):
        output = start_pty(banner="", commands=b"/demo\n/inspect\n/exit\n")
        startup = output.split("blusil ❯".encode(), 1)[0]
        self.assertIn(b"BLUE SILENCE", startup)
        self.assertIn("자연어 대화는 선택 사항".encode(), startup)
        self.assertIn(b"/help", startup)
        self.assertIn(b"/demo",startup)
        self.assertIn("세션".encode(), startup)
        self.assertIn("시작하기".encode(), startup)
        self.assertIn("스킬".encode(), startup)
        self.assertIn(b"hwpx-edit", startup)
        self.assertIn("미지정".encode(), startup)
        self.assertNotIn("병렬 작업 → 독립 검수".encode(), startup)
        self.assertIn(b";48;2;", startup)
        self.assertNotIn(b"\x1b]1337;", startup)
        self.assertEqual(startup.count(b"\r\n"), 29)
        self.assertTrue(startup.startswith(b"\x1b[2J\x1b[H"), startup[:80])
        self.assertIn(b"VERIFIED", output)

    def test_plain_banner_does_not_require_a_wide_terminal(self):
        output = start_pty(columns=34, rows=12, banner="")
        startup = output.split("blusil ❯".encode(), 1)[0]
        self.assertIn(b"BLUE SILENCE", startup)
        self.assertIn(b"/inspect", startup)
        self.assertNotIn("●──┐".encode(), startup)

    def test_iterm_receives_the_bundled_gif_and_accepts_input(self):
        output = start_pty(term_program="iTerm.app", commands=b"/demo\n/exit\n")
        match = re.search(rb"\x1b\]1337;File=([^:]+):([A-Za-z0-9+/=]+)\x07", output)
        self.assertIsNotNone(match, output[-500:])
        self.assertIn(b"inline=1", match[1])
        self.assertEqual(base64.b64decode(match[2], validate=True),
                         (ROOT / "ownerchef/assets/cauldron.gif").read_bytes())
        self.assertIn(b"VERIFIED", output)

    def test_default_and_unsupported_sessions_never_emit_image_protocol(self):
        for config in ({}, {"term_program": "iTerm.app", "multiplexer": True},
                       {"term_program": "iTerm.app", "reduced": True}):
            with self.subTest(config=config):
                output = start_pty(**config)
                self.assertNotIn(b"\x1b]1337;File=", output)
                self.assertIn(b"\x1b[48;2;", output)

    def test_default_terminal_draws_live_board_and_keeps_evidence(self):
        output = start_pty(columns=112, commands=b"/demo\n/inspect\n/exit\n")
        self.assertIn("저장 로직 [작업 중]".encode(), output)
        self.assertIn("설정 화면 [작업 중]".encode(), output)
        self.assertIn(b"\r\x1b[2K", output)
        self.assertIn("독립 검수 [검사 중]".encode(), output)
        self.assertIn(b"fixture-ready/v1", output)
        self.assertIn(b"storage.txt", output)
        self.assertIn(b"VERIFIED", output)

    def test_narrow_terminal_falls_back_to_separate_rows(self):
        output = start_pty(columns=44, reduced=True, commands=b"/demo\n/exit\n")
        self.assertIn("저장 로직 [작업 중]\r\n  설정 화면 [작업 중]".encode(), output)
        self.assertIn(b"VERIFIED", output)

    def test_redirected_output_has_no_animation_controls(self):
        p=subprocess.run([sys.executable,"-B","-m","ownerchef","shell"],cwd=ROOT,
                         input=b"/exit\n",capture_output=True,timeout=5,check=True)
        self.assertIn(b"BLUE SILENCE",p.stdout)
        self.assertNotIn(b"\x1b",p.stdout)
