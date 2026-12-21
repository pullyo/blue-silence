"""Original interactive presentation; execution remains in the existing controller."""
import base64
from collections import deque
import json
import os
import select
import shlex
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path
from uuid import uuid4

from .visual import cauldron, ui
from .steering import INCOMPLETE_INPUT, TerminalInput, natural_intent

SPLASH_GIF = Path(__file__).resolve().parent / "assets" / "cauldron.gif"
MAX_SPLASH_BYTES = 128 * 1024

COMMANDS = {
    "/demo": ("", "새 모의 데모", 0, 0),
    "/start": (" <경로>", "작업 카드 JSON 열기", 1, 1),
    "/status": (" [작업 ID]", "작업 현황", 0, 1),
    "/inspect": (" [작업 ID]", "변경 파일과 검수 기록", 0, 1),
    "/resume": (" <작업 ID> [우선 카드]", "중단된 작업 재개", 1, 2),
    "/verify": (" <작업 ID>", "고정 버전 검수", 1, 1),
    "/handoff": (" <작업 ID>", "읽기 전용 인계 JSON", 1, 1),
    "/context": (" <검색어>", "최근 작업의 컨텍스트 조각 조회", 1, 1),
    "/help": ("", "명령 보기", 0, 0),
    "/exit": ("", "종료", 0, 0),
}

def cell_width(text):
    return sum(0 if unicodedata.combining(ch)
               else 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in text)

class ConsoleBoard(ui.Board):
    show_evidence = True

    def __init__(self):
        super().__init__()
        self.terminal_input = TerminalInput(sys.stdin)
        self.use_terminal_input = self.terminal_input.enabled
        self.deferred_inputs = deque()
        self.paused_job = None

    def receive_steering(self, line):
        self.deferred_inputs.append(("steering", line[:512] if len(line) <= 512 else "<input too long>"))

    def defer_command(self, line):
        self.deferred_inputs.append(("command", line))
    card_states = None
    splash_size = None
    large_splash = False

    def paint(self, text, code):
        return f"\x1b[{code}m{text}\x1b[0m" if self.color else text

    def logo_frame(self, phase):
        copy = {
            3: self.paint("BLUE SILENCE", "1;37") + "  " + self.paint("v0.1", "33"),
            5: "작업 분배 · 병렬 실행 · 독립 검수",
            6: self.paint("모의 모드 · 실제 AI 호출 없음", "2"),
            9: self.paint("Enter", "1;33") + "      데모 시작",
            10: self.paint("/status", "36") + "    작업 목록",
            11: self.paint("/inspect", "36") + "   검수 근거",
            12: self.paint("/help", "36") + "      명령 보기",
            13: self.paint("/exit", "36") + "      종료",
        }
        return ["  " + art + ("    " + copy[i] if i in copy else "")
                for i, art in enumerate(cauldron.terminal_rows(phase, large=self.large_splash))]

    def inline_splash(self, width, height):
        # Only use the documented iTerm2 image protocol on a direct session.
        if (not self.color or not sys.stdin.isatty() or width < 60 or height < 18
                or os.environ.get("TERM_PROGRAM") != "iTerm.app"
                or os.environ.get("TERM", "").startswith(("screen", "tmux"))
                or any(key in os.environ for key in ("TMUX", "STY", "OWNER_CHEF_NO_MOTION"))):
            return False
        try:
            with SPLASH_GIF.open("rb") as stream:
                data = stream.read(MAX_SPLASH_BYTES + 1)
        except OSError:
            return False
        if len(data) > MAX_SPLASH_BYTES or not data.startswith((b"GIF87a", b"GIF89a")) or not data.endswith(b";"):
            return False
        self.line(self.paint("  BLUE SILENCE", "1;37") + "  " + self.paint("v0.1", "33") + "   모의 실행 모드")
        media = base64.b64encode(data).decode("ascii")
        protocol = f"\x1b]1337;File=inline=1;size={len(data)};width=32;height=12;preserveAspectRatio=1:{media}\x07"
        self.line(protocol)
        self.line("  Enter 데모 시작 · /status 작업 목록 · /inspect 검수 근거")
        self.line("  /help 명령 · /exit 종료")
        return True

    def text_welcome(self, width):
        title = self.paint("BLUE SILENCE", "1;37") + "  " + self.paint("v0.1", "2")
        badge = self.paint("DEMO", "33")
        if width < 52:
            self.line("  " + title)
            self.line("  " + badge + " · 모의 작업")
            self.line("  " + self.paint("Enter", "1;96") + " 데모 시작")
            self.line("  /status 작업  /inspect 검수")
            self.line("  /help 명령    /exit 종료")
            return

        # A small dependency mark: two workers converge into one verified result.
        for mark, label in (
            ("●──┐   ", title),
            ("   ├─◆ ", "병렬 작업 → 독립 검수"),
            ("●──┘   ", badge + "  모의 작업 · 실제 AI 호출 없음"),
        ):
            self.line("  " + self.paint(mark, "96") + "  " + label)
        self.line()
        enter = self.paint("Enter", "1;96") + "  데모 시작"
        status = self.paint("/status", "36") + "  작업 목록"
        inspect = self.paint("/inspect", "36") + "  검수 근거"
        if width >= 76:
            self.line("  " + "     ".join((enter, status, inspect)))
        else:
            self.line("  " + enter)
            self.line("  " + status + "     " + inspect)
        self.line(self.paint("  /help  명령    /exit  종료", "2"))

    def welcome(self):
        width, height = shutil.get_terminal_size((80, 24))
        self.line()
        banner = os.environ.get("OWNER_CHEF_BANNER", "")
        if banner != "minimal" and self.inline_splash(width, height):
            return
        if banner != "cauldron" or not self.color or width < 76 or height < 20:
            self.text_welcome(width)
            return
        self.large_splash = width >= 84 and height >= 23
        for line in self.logo_frame(0):
            self.line(line)
        if "OWNER_CHEF_NO_MOTION" not in os.environ and sys.stdin.isatty():
            self.splash_size = width, height

    def _read_prompt(self, prompt):
        if not self.use_terminal_input:
            return ui.get(prompt)
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = self.terminal_input.read_line()
        if line is INCOMPLETE_INPUT:
            self.line("  입력이 불완전해 명령을 실행하지 않았습니다. 줄바꿈 후 다시 입력해 주세요.")
            return None if not self.terminal_input.enabled else "<incomplete input>"
        return line

    def read_command(self, first):
        prompt = "  blusil ❯ "
        while self.deferred_inputs:
            kind, text = self.deferred_inputs.popleft()
            if kind == "command":
                return text
            intent = natural_intent(text)
            if intent and intent[0] == "resume" and self.paused_job is not None:
                return text
            if intent is None and text != "/pause":
                self.line("  요청을 확인했어요: " + ui.visible(text))
                self.line("  모의 모드에서 알 수 없는 변경은 실행하지 않아요. 계속해줘 / 요약 먼저 해줘 등으로 재개할 수 있어요.")
        if not first or self.splash_size is None or not self.use_terminal_input:
            return self._read_prompt(prompt)
        # Watch for the first keystroke without consuming it, then restore
        # canonical editing before the single shared reader accepts the line.
        try:
            import termios
            fd = sys.stdin.fileno()
            original = termios.tcgetattr(fd)
            # Observe the first keystroke without consuming it or suppressing
            # the terminal's existing echo. tty.setcbreak clears ECHO, which
            # can hide an entire pasted line on POSIX terminals.
            preview = original[:]
            preview[6] = original[6][:]
            preview[3] &= ~termios.ICANON
            preview[6][termios.VMIN] = 1
            preview[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, preview)
        except (ImportError, OSError, ValueError):
            return self._read_prompt(prompt)
        sys.stdout.write(prompt)
        sys.stdout.flush()
        try:
            phase = 0
            while not select.select([fd], [], [], cauldron.FRAME_SECONDS)[0]:
                if shutil.get_terminal_size((80, 24)) != self.splash_size:
                    break
                phase = (phase + 1) % cauldron.FRAMES
                art = ["  " + row for row in cauldron.terminal_rows(phase, large=self.large_splash)]
                # Redraw only the art on the left; leave command text and prompt alone.
                sys.stdout.write(f"\x1b7\x1b[{len(art) + 1}A\r" + "\x1b[1B\r".join(art) + "\x1b8")
                sys.stdout.flush()
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, original)
        # The first prompt is still visible and input may already be echoed.
        # Do not erase or reprint that line before the single reader consumes it.
        return self._read_prompt("")

    def board_row(self):
        entries = []
        for key, state in self.card_states.items():
            label = "독립 검수" if key is None else ui.LABEL.get(key, key)
            entries.append(f"{label} [{state}]")
        row = "  " + "  │  ".join(entries)
        cols = shutil.get_terminal_size((80, 24)).columns
        # One redrawable row. Narrow terminals and pipes get readable scrollback.
        if getattr(self, "live", False) and self.color and cell_width(row) < cols:
            if self.active_line:
                sys.stdout.write("\r\x1b[2K")
            sys.stdout.write(row)
            sys.stdout.flush()
            self.active_line = True
        elif cell_width(row) < cols:
            self.line(row)
        else:
            for entry in entries:
                self.line("  " + entry)

    def event(self, kind, payload):
        if kind == "plan":
            cards, done = payload
            self.card_states = {c["id"]: "통합" if c["id"] in done else "대기" for c in cards}
            self.card_states[None] = "대기"
            self.line()
            for goal in dict.fromkeys(c["goal"] for c in cards):
                self.line("  목표: " + ui.visible(goal))
            self.board_row()
        elif kind == "batch" and self.card_states is not None:
            for key in tuple(self.card_states):
                if self.card_states[key] == "변경안 제출":
                    self.card_states[key] = "통합"
            for key in payload:
                self.card_states[key] = "작업 중"
            names = " · ".join(ui.LABEL.get(k, k) for k in payload)
            self.line(self.paint("  ● ", "33") + ("동시 작업: " if len(payload) > 1 else "작업 중: ") + names)
            self.board_row()
        elif kind == "card" and self.card_states is not None:
            key, state = payload
            self.card_states[key] = "변경안 제출" if state == "PROPOSED" else ui.STATE.get(state, state)
            self.board_row()
        elif kind == "verify" and self.card_states is not None:
            for key in self.card_states:
                if self.card_states[key] == "변경안 제출":
                    self.card_states[key] = "통합"
            self.card_states[None] = "검사 중"
            self.board_row()
        else:
            super().event(kind, payload)

    def render(self, result):
        self.card_states = None
        super().render(result)
        if isinstance(result, dict):
            self.paused_job = result["id"] if result["status"] == "PAUSED" else None
        if isinstance(result, dict) and "changed_files" in result:
            if result["changed_files"] and result["status"] in {"VERIFIED", "READY_TO_VERIFY"}:
                self.line("  변경: " + ", ".join(map(ui.visible, result["changed_files"])))
            if result["verification"]:
                self.line("  ✓ 독립 검수 [" + ui.visible(result["verification"]["verifier"]) + "]")
            self.line("  자세히: /inspect " + ui.visible(result["id"]))

    def render_evidence(self, result):
        self.card_states = None
        if result is None:
            self.line("  아직 작업이 없어요. 먼저 데모를 실행해 주세요.")
            return
        ui.Board.render(self, result)
        for goal in result["goals"]:
            self.line("  목표: " + ui.visible(goal))
        if result["changed_files"]:
            self.line("  고정 스냅샷의 변경 파일")
            for path in result["changed_files"]:
                self.line("    " + ui.visible(path))
        for item in result["attempt_log"]:
            if item.get("observation_id"):
                self.line(f"  {ui.visible(item['card'])} observation_id: {ui.visible(item['observation_id'])}")
                self.line("    base_state_hash: " + ui.visible(item["base_state_hash"]))
        for grant in result.get("approvals", []):
            self.line(f"  {ui.visible(grant['card_id'])} approval_id: {ui.visible(grant['approval_id'])}"
                      f" · consumed: {str(grant['consumed']).lower()}")
            self.line("    observation_id: " + ui.visible(grant["observation_id"]))
            self.line("    base_state_hash: " + ui.visible(grant["base_state_hash"]))
        current = result["verification"]
        if not current:
            self.line("  현재 유효한 통과 기록 없음")
        receipt = current or result["last_check"]
        if receipt:
            title = "독립 검수 기록" if current else "과거 검수 기록"
            self.line(f"  {title}: {ui.visible(receipt['verifier'])} · 종료 코드 {receipt['exit_code']}")
            self.line("    " + ui.visible(receipt["log"]))
            self.line("    스냅샷 " + ui.visible(receipt["snapshot_hash"]))

def demo(state, board):
    # Fresh fixture ID each time, with ordinary persisted status and receipt.
    with tempfile.TemporaryDirectory(prefix="ownerchef-demo-") as folder:
        spec = Path(folder) / "demo.json"
        data = json.loads(ui.DEMO.read_text(encoding="utf-8"))
        data["id"] = "settings-" + uuid4().hex[:12]
        spec.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        ui.action(state, board, "start", spec)

def main(state):
    board = ConsoleBoard()
    board.welcome()
    first = True
    while True:
        board.line()
        raw = board.read_command(first)
        if raw is None:
            board.line()
            return 0
        if not raw and first:
            raw = "/demo"
        first = False
        if not raw:
            continue
        intent = natural_intent(raw)
        if intent is not None:
            kind, prefer = intent
            if kind == "pause":
                board.line("  실행 중인 작업이 없어요. 현재 상태를 유지합니다.")
                continue
            if board.paused_job is None:
                board.line("  아직 선택된 일시 중지 작업이 없어요.")
                continue
            ui.action(state, board, "resume", board.paused_job, prefer=prefer)
            continue
        raw = {"demo": "/demo", "status": "/status", "help": "/help"}.get(raw, raw)
        try:
            command, *args = shlex.split(raw)
        except ValueError:
            board.line("  ! 따옴표를 닫았는지 확인해 주세요.")
            continue
        if command not in COMMANDS:
            board.line("  ! 실행하지 않았어요. /help에서 사용할 명령을 확인하세요.")
            continue
        syntax, _, minimum, maximum = COMMANDS[command]
        if not minimum <= len(args) <= maximum:
            board.line(f"  사용법: {command}{syntax}")
            continue
        if command == "/exit":
            return 0
        if command == "/help":
            for name, (usage, desc, _, _) in COMMANDS.items():
                board.line(f"  {name}{usage:<10}  {desc}")
        elif command == "/demo":
            demo(state, board)
        elif command == "/resume" and len(args) == 2:
            ui.action(state, board, "resume", args[0], prefer=args[1])
        else:
            ui.action(state, board, command[1:], args[0] if args else None)
