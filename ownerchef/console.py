"""Original interactive presentation; execution remains in the existing controller."""
import base64
from collections import deque
from contextlib import nullcontext
import json
import os
import select
import shlex
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
from pathlib import Path
from uuid import uuid4

from .visual import cauldron, ui, route
from .steering import INCOMPLETE_INPUT, TerminalInput, natural_intent

SPLASH_GIF = Path(__file__).resolve().parent / "assets" / "cauldron.gif"
MAX_SPLASH_BYTES = 128 * 1024

COMMANDS = {
    "/setup": ("", "모델·작업 공간 간편 설정", 0, 0),
    "/demo": ("", "새 모의 데모", 0, 0),
    "/start": (" <경로>", "작업 카드 JSON 열기", 1, 1),
    "/status": (" [작업 ID]", "작업 현황", 0, 1),
    "/inspect": (" [작업 ID]", "변경 파일과 검수 기록", 0, 1),
    "/resume": (" <작업 ID> [우선 카드]", "중단된 작업 재개", 1, 2),
    "/verify": (" <작업 ID>", "고정 버전 검수", 1, 1),
    "/handoff": (" <작업 ID>", "읽기 전용 인계 JSON", 1, 1),
    "/project-plan": (" <Git 프로젝트> <출력폴더>", "Task Planner · 작업 카드 제안 검토", 2, 2),
    "/project-parallel": (" <Git 프로젝트> <출력폴더>", "Codex Sol 작업 카드 검토와 OpenAI 전송 승인", 2, 2),
    "/project-edit": (" <Git 프로젝트> <출력폴더> <파일...>", "프로젝트 수정 계획", 3, 6),
    "/project-repair": (" <실패 작업 ID> <파일...>", "실패한 수정안 일부 재검토", 2, 5),
    "/project-resume": (" <작업 ID>", "프로젝트 검토 재개", 1, 1),
    "/project-status": (" <작업 ID>", "프로젝트 작업 기록", 1, 1),
    "/project": (" <Git 프로젝트>", "프로젝트 코드 탐색", 1, 1),
    "/agent": (" [파일] [출력폴더]", "로컬 AI 도구 자동 선택", 0, 2),
    "/agent-next": (" <작업 ID> [파일] [출력폴더]", "이전 결과로 다음 계획", 1, 3),
    "/agent-status": (" <작업 ID>", "도구 실행·검증 기록", 1, 1),
    "/document": (" <HWPX> <출력폴더>", "로컬 AI 자연어 문서 편집", 2, 2),
    "/document-status": (" <작업 ID>", "실제 문서 작업 상태", 1, 1),
    "/document-resume": (" <작업 ID>", "안전하게 일시 중단된 문서 작업 재개", 1, 1),
    "/document-exact": (" <HWPX> <출력폴더>", "정확한 텍스트 직접 편집", 2, 2),
    "/context": (" <검색어>", "최근 작업의 컨텍스트 조각 조회", 1, 1),
    "/replay": ("", "최근 작업 단계 다시 보기 (재실행 없음)", 0, 0),
    "/timeline": ("", "최근 작업 상태 기록", 0, 0),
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

    def get_saku(self,state):
        from .setup_wizard import local_config_for
        from .saku_locale import SakuSession
        config=local_config_for(state,'chat')
        if config is None:raise ValueError('사쿠를 먼저 설정해 주세요: /setup')
        if getattr(self,'_saku_session',None) is None or self._saku_config!=config:
            self.close_saku()
            self._saku_session=SakuSession(config)
            self._saku_config=config
        return self._saku_session

    def close_saku(self):
        session=getattr(self,'_saku_session',None)
        self._saku_session=None
        self._saku_config=None
        if session is not None:session.close()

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
            6: self.paint("자연어로 작업을 요청하세요", "2"),
            9: self.paint("/demo", "1;33") + "      모의 실행",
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
        self.line(self.paint("  BLUE SILENCE", "1;37") + "  " + self.paint("v0.1", "33") + "   작업 도구")
        media = base64.b64encode(data).decode("ascii")
        protocol = f"\x1b]1337;File=inline=1;size={len(data)};width=32;height=12;preserveAspectRatio=1:{media}\x07"
        self.line(protocol)
        self.line("  자연어로 작업을 요청하세요")
        self.line("  /demo 모의 실행 · /status 작업 목록 · /inspect 검수 근거")
        self.line("  /help 명령 · /exit 종료")
        return True

    def text_welcome(self, width):
        from .visual.setup_language import translate
        t=lambda text: translate(getattr(self,'language','ko'),text)
        title = self.paint("BLUE SILENCE", "1;37") + "  " + self.paint("v0.1", "2")
        if width < 52:
            self.line("  " + title)
            self.line("  "+t("자연어로 작업을 요청하세요."))
            self.line("  /demo "+t("모의 실행")+" · /help")
            self.line(t("  /status 작업  /inspect 검수"))
            return
        for mark, label in (
            ("●──┐   ", title),
            ("   ├─◆ ", t("병렬 작업 → 독립 검수")),
            ("●──┘   ", t("자연어로 작업을 요청하세요.")),
        ):
            self.line("  " + self.paint(mark, "96") + "  " + label)
        self.line()
        self.line("  " + self.paint("/agent", "36") + "  "+t("파일·도구 작업")+"   "
                  + self.paint("/demo", "2") + "  "+t("모의 실행"))
        self.line(self.paint(t("  /status  작업 목록   /inspect  상세   /help  도움말"), "2"))

    def welcome(self):
        state,cfg,project = getattr(self,"startup_context",(None,None,None))
        width, height = shutil.get_terminal_size((80, 24))
        banner = os.environ.get("OWNER_CHEF_BANNER", "")
        if (not banner and self.color and self.use_terminal_input and width >= 76 and height >= 21
                and not os.environ.get("OWNER_CHEF_NO_MOTION")):
            from .visual import startup
            from . import skill_registry
            skills = [x['name'] for x in skill_registry.catalog()]
            count = None
            try:
                registered = skill_registry.read_catalog(state) if state is not None else []
                count = len(registered)
                skills.extend(x.name for x in registered)
            except (OSError, ValueError, sqlite3.Error):
                pass
            rows = startup.render(width,height,self.language,cfg,project,skills,count)
            if len(rows) <= height-2:
                # Clear only the visible viewport; preserve terminal scrollback.
                sys.stdout.write("\x1b[2J\x1b[H")
                for row in rows:
                    self.line(row)
                return True
        self.line()
        if getattr(self,'language','ko')!='ko':
            self.text_welcome(width)
            return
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
        motion = getattr(self, "motion", None)
        with motion.lock if motion is not None else nullcontext():
            # One redrawable row. Narrow terminals and pipes get readable scrollback.
            if getattr(self, "live", False) and self.color and not self.motion.active and cell_width(row) < cols:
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
        motion = getattr(self, "motion", None)
        if motion is not None and motion.event(kind, payload):
            return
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
        """Concise ordinary result; raw evidence remains available via /inspect."""
        self.card_states = None
        if isinstance(result, list):
            if not result:
                self.line("  아직 작업이 없어요.")
            for item in result:
                state = item["status"]
                self.line("  " + ui.visible(item["id"]) + "  |  "
                          + ui.visible(ui.STATE.get(state,state)) + " (" + ui.visible(state) + ")")
            return
        state = result["status"]
        self.paused_job = result["id"] if state == "PAUSED" else None
        proved = state == "VERIFIED" and bool(result.get("verification"))
        tone = "32" if proved else "31" if state in {"BLOCKED","FAILED","REJECTED"} else "33"
        self.line()
        goals = result.get("goals") or []
        if goals:
            cols = shutil.get_terminal_size((80,24)).columns
            target = route.clip(goals[0],max(1,cols-5))
            if len(goals)>1:
                target = route.clip(target,max(1,cols-15)) + f" 외 {len(goals)-1}개"
            self.line("  " + self.paint(target,"1;37"))
        self.line("  " + self.paint(("✓ " if proved else "◇ ") +
                  ui.visible(ui.STATE.get(state,state)) + " (" + ui.visible(state) + ")",tone))
        latest = {a["card"]:a for a in result.get("attempt_log",[])}
        cards = {c["id"]:c["status"] for c in (result.get("resume_block") or {}).get("cards",[])}
        for key, attempt in latest.items():
            cards.setdefault(key, "PROPOSED" if attempt["outcome"]=="PROPOSED" else attempt["outcome"])
        # Per-card labels are derived from the durable result, not the animation.
        self.line(self.paint(f"  모의 작업 · 실제 AI 호출 없음 · 카드 {len(cards)}개","2"))
        for i,(key,card_state) in enumerate(cards.items()):
            mark = "✓" if proved and card_state=="VERIFIED" else "◇" if card_state in {"PROPOSED","VERIFIED"} else "!" if card_state in {"BLOCKED","REJECTED","FAILED","NO_RECEIPT"} else "○"
            suffix = "" if mark=="✓" else "  ·  " + ui.visible(ui.STATE.get(card_state,card_state))
            branch = "└─" if i==len(cards)-1 else "├─"
            self.line("  " + branch + " " + self.paint(mark,"32" if mark=="✓" else "31" if mark=="!" else "2")
                      + " " + ui.visible(ui.LABEL.get(key,key)) + suffix)
        changed = result.get("changed_files",[])
        if changed and state in {"VERIFIED","READY_TO_VERIFY"}:
            self.line("  변경 파일 " + self.paint(str(len(changed))+"개","36")
                      + "  ·  " + ", ".join(map(ui.visible,changed)))
        if result.get("reason"):
            self.line("  ! " + ui.visible(ui.REASONS.get(result["reason"],result["reason"])))
        quality = result.get("quality") or {}
        if quality.get("penalty_points"):
            self.line("  품질 벌점: " + str(quality["penalty_points"]) + "점")
        self.line(self.paint("  자세히: /inspect " + ui.visible(result["id"]),"2"))

    def review_motion(self, automatic=True):
        review = self.motion.review
        if review is None or not review.frames:
            if not automatic:
                self.line("  아직 기록된 작업이 없어요.")
            return
        if automatic and self.deferred_inputs:
            return
        review.play(automatic=automatic)

    def render_document(self, result):
        cols = shutil.get_terminal_size((80,24)).columns
        for line in route.document_rows(result, cols, color=self.color):
            self.line(line)
        if result.get("verification"):
            proof = result["verification"]
            self.line("  산출물: " + ui.visible(proof["document"]))
            self.line("  검수 기록: " + ui.visible(proof["receipt"]))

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
    board.line("  모의 실행 · 실제 AI 호출 없음")
    with tempfile.TemporaryDirectory(prefix="ownerchef-demo-") as folder:
        spec = Path(folder) / "demo.json"
        data = json.loads(ui.DEMO.read_text(encoding="utf-8"))
        data["id"] = "settings-" + uuid4().hex[:12]
        spec.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        ui.action(state, board, "start", spec)

def agent_result(board, result, *, preview=False, detail=False):
    if result.get("status") == "CLARIFY":
        board.line("  추가 확인: " + ui.visible(result["question"]))
        return
    board.line("  blusil / AGENT  ·  " + ui.visible(result["status"]))
    board.line("  작업 ID: " + ui.visible(result["id"]))
    if result.get("source"):
        board.line("  대상 파일: " + ui.visible(result["source"]))
    if result.get("output"):
        board.line("  출력 폴더: " + ui.visible(result["output"]))
    if result.get("skill"):
        board.line("  스킬: " + ui.visible(result["skill"]["name"]))
    if not preview and not detail:
        for line in route.agent_rows(result,shutil.get_terminal_size((80,24)).columns,color=board.color)[1:]:
            board.line(line)
        board.line("  결과")
        for step in result["steps"]:
            receipt=step.get("receipt") or {}
            data=receipt.get("result")
            if isinstance(data,dict) and "structuredContent" in data:
                data=data["structuredContent"]
            if step["status"]=="VERIFIED" and step["tool"]=="mcp.builtin.text.sha256" and isinstance(data,dict):
                board.line("    SHA-256  "+ui.visible(data.get("sha256","")))
            elif step["tool"]=="file.replace" and step["status"]=="VERIFIED" and isinstance(data,dict):
                board.line("    원본 유지 · 수정 사본: "+ui.visible(data["artifact"]))
                board.line("    구문 검사: "+ui.visible(data["syntax"])+" · 코드 실행 안 함")
            elif step["tool"]=="file.search" and step["status"]=="COMPLETED_READ_ONLY" and isinstance(data,dict):
                board.line(f"    검색 결과 {data['matched_lines']}줄")
                for hit in data["matches"][:3]:
                    board.line(f"    {hit['line']}행 · "+ui.visible(hit["snippet"]))
            elif step["tool"]=="document.search" and step["status"]=="COMPLETED_READ_ONLY" and isinstance(data,dict):
                board.line(f"    검색 결과 {data['matched_segments']}개 · 반환 {len(data['matches'])}개")
                for hit in data["matches"][:3]:
                    board.line(f"    문단 {hit['paragraph']} · "+ui.visible(hit["snippet"]))
                if len(data["matches"])>3:
                    board.line("    반환된 나머지 결과는 상세 보기에서 확인하세요.")
                if data["omitted"]:
                    board.line(f"    {data['omitted']}개 생략 · 검색어를 좁혀 다시 검색할 수 있어요.")
            elif step["status"] in {"COMPLETED_READ_ONLY","COMPLETED_UNVERIFIED"} and data is not None:
                short=ui.visible(json.dumps(data,ensure_ascii=False))
                board.line("    "+ui.visible(route.agent_label(step["tool"]))+": "+short[:240]+("…" if len(short)>240 else ""))
        board.line("  자세히: /agent-status "+ui.visible(result["id"])+"  ·  /timeline  ·  /replay")
    for i,step in enumerate(result["steps"] if preview or detail else []):
        marker="╰" if i==len(result["steps"])-1 else "├"
        board.line("  "+marker+"─ "+ui.visible(route.agent_label(step["tool"]) if preview else step["tool"])+" ["+ui.visible(step["status"])+"]")
        if preview and route.agent_label(step["tool"]) != step["tool"]:
            board.line("     도구: "+ui.visible(step["tool"]))
        if preview:
            board.line("     "+ui.visible(json.dumps(step["arguments"],ensure_ascii=False)))
            if "matches" in step:
                board.line(f"     이 문구의 변경 대상 {step['matches']}곳")
        elif step.get("receipt"):
            receipt=step["receipt"]
            data=receipt.get("result")
            if isinstance(data,dict) and "structuredContent" in data:
                data=data["structuredContent"]
            if data is not None:
                board.line("     "+ui.visible(json.dumps(data,ensure_ascii=False)))
    if preview and result.get("document_matches"):
        board.line(f"  문서 수정 대상 총 {result['document_matches']}곳 · 원본은 보존됩니다.")
        if result.get("required_all_matches"):
            board.line("  동일한 문구가 여러 곳에 있습니다. 한 곳만 바꾸려면 취소하세요.")
    if result.get("reason"):
        board.line("  ! "+ui.visible(result["reason"]))
    if result.get("verification"):
        proof=result["verification"]
        board.line("  구조 검수: "+ui.visible(proof["status"]))
        board.line("  산출물: "+ui.visible(proof["document"]))
        board.line("  시각적 조판은 별도 확인 필요")


def agent_request(board, state, request, *, source=None, output=None, parent_id=None,role=None):
    from .agent_runtime import AgentController, build_plan
    from .store import state_root, locked, connect
    board.line("  로컬 AI · 등록 도구 및 정확한 인자 선택 중 (아직 실행하지 않음)")
    try:
        prior=None
        if parent_id:
            existing_root=state_root(state,create=False)
            with locked(existing_root),connect(existing_root) as db:
                prior=AgentController(db,existing_root).prior(parent_id)
        from .skill_registry import read_catalog
        from .setup_wizard import infer_for,role_for_source
        from .agent_runtime import infer_local
        proposal=build_plan(request,source=source,output=output,prior=prior,registered_skills=read_catalog(state),
                            infer=infer_for(state,role or role_for_source(source,prior),fallback=infer_local))
        if proposal.get("status")=="CLARIFY":
            agent_result(board,proposal)
            return
        root=state_root(state)
        with locked(root),connect(root) as db:
            plan=AgentController(db,root).persist(proposal)
        agent_result(board,plan,preview=True)
        bulk=plan.get("required_all_matches")
        expected=f"ALL {bulk}" if bulk else "YES"
        prompt=(f"  전체 {bulk}곳을 모두 변경하려면 ALL {bulk} 입력 (그 외 취소): " if bulk else
                "  표시된 호출을 한 번 실행하려면 YES: ")
        if board._read_prompt(prompt)!=expected:
            with locked(root),connect(root) as db:
                AgentController(db,root).cancel(plan["id"])
            board.line("  취소: 도구를 실행하지 않았습니다.")
            return
        motion=board.motion
        def event(kind,payload):
            motion.event(kind,payload)
        board.line("  승인 확인 · 실제 도구 실행 중")
        with motion.running("agent"):
            with locked(root),connect(root) as db:
                result=AgentController(db,root,progress=event).run(plan["id"],plan["approval"],all_matches=bulk)
            motion.finish(result)
        board.review_motion()
        agent_result(board,result)
    except (ValueError,OSError) as exc:
        board.line("  ! "+ui.visible(str(exc)))


def project_plan_review(board,state,root,output,result,*,sol=False,executable=None):
    """Scope review precedes exact edit review; neither grants test authority."""
    if result["status"]=="CLARIFY":
        board.line("  추가 확인: "+ui.visible(result["question"]))
        return
    if result["status"]=="NO_MATCH":
        board.line("  관련 파일을 찾지 못했어요. 함수 이름이나 파일명으로 다시 요청하세요.")
        return
    board.line("  Task Planner · 실제 프로젝트 작업 카드 (제안)")
    if result.get("skill"):
        board.line("  선택 스킬: "+ui.visible(result["skill"]["name"]))
    for card in result["cards"]:
        board.line("  "+ui.visible(card["card_id"])+": "+ui.visible(card["write_scope"][0]))
        board.line("    "+ui.visible(card["goal"]))
        if scope:=card.get("scope"):
            board.line(f"    함수 {ui.visible(scope['name'])} · {scope['first']}–{scope['last']}행")
        if card["depends_on"]:
            board.line("    선행 후보: "+ui.visible(", ".join(card["depends_on"])))
        if card["related_tests"]:
            board.line("    관련 테스트: "+ui.visible(", ".join(card["related_tests"])))
    board.line("  정적 관계만 확인 · 실행 권한 없음 · 런타임 관계 미확인")
    if result["status"]!="PROPOSED":
        board.line("  ! 계획 보류: "+ui.visible(", ".join(result["unknowns"])))
        return
    if sol:
        paths=result["proposed_write_scope"]
        if len(paths)>2:
            board.line("  Codex Sol은 파일을 최대 두 개 지원합니다. 요청에 파일명을 지정하세요.")
            return
        if any(card["depends_on"] for card in result["cards"]):
            board.line("  CODEX_DEPENDENCY_DEFERRED · 선행 관계가 있는 파일은 한 번에 하나씩 요청하세요.")
            return
        independent=(len(paths)==2 and
                     board._read_prompt("  두 변경이 서로 독립적이며 병렬 실행을 원하면 YES (Enter=순차): ")=="YES")
        from . import project_work
        from .store import state_root,locked,connect
        state_dir=state_root(state)
        with locked(state_dir),connect(state_dir) as db:
            plan=project_work.parallel_plan(db,root,output,paths,result["goal"],
                                            snapshot=result["snapshot_sha256"],independent=independent,
                                            executable=executable,confirm=lambda packets: _sol_consent(board,packets))
        project_review(board,state,plan)
        return
    board.line("  승인해도 아직 원본 수정이나 테스트를 실행하지 않아요.")
    if board._read_prompt("  이 파일 범위에서 정확한 수정안을 만들려면 YES: ")!="YES":
        board.line("  작업 계획만 표시했어요. 실행하지 않았습니다.")
        return
    from . import project_work
    from .store import state_root,locked,connect
    state_dir=state_root(state)
    with locked(state_dir),connect(state_dir) as db:
        from .setup_wizard import infer_for
        plan=project_work.create(db,root,output,result["proposed_write_scope"],
                                 result["goal"],snapshot=result["snapshot_sha256"],skill_binding=result.get("skill"),
                                 infer=infer_for(state,"code"))
    project_review(board,state,plan)


def _sol_consent(board,packets):
    from .project_sol import consent_lines
    for line in consent_lines(packets):
        board.line(line)
    return board._read_prompt("  이 요청의 OpenAI 전송을 승인하려면 YES: ")


def _show_sol(board,proof):
    if proof is None:
        return
    backend = proof.get("scheduler_backend")
    scheduler = f" · {ui.visible(backend)}" if backend is not None else ""
    board.line(f"  Codex Sol · {proof['model']} · {proof['schedule']}{scheduler} · overlap {proof['overlap_ns']/1e9:.3f}s")
    for card in proof["cards"]:
        for attempt in card["attempts"]:
            receipt=attempt["receipt"] or {}
            board.line(f"    {ui.visible(card['path'])} · {ui.visible(receipt.get('thread_id') or '—')}"
                       +(" · "+ui.visible(attempt["reason"]) if attempt["reason"] else ""))
    review=proof.get("review")
    if review:
        board.line(f"  Codex review · {review['verdict'] or '—'} · "
                   +ui.visible((review["receipt"] or {}).get("thread_id") or "—"))


def _project_repair_plan(db,state,board,job,paths,request):
    from . import project_work
    from .setup_wizard import codex_sol_for,infer_for
    executable=codex_sol_for(state)
    if executable:
        return project_work.repair_plan(db,job,paths,request,executable=executable,
                                        confirm=lambda packets: _sol_consent(board,packets))
    return project_work.repair_plan(db,job,paths,request,infer=infer_for(state,"code"))


def project_review(board,state,result):
    """Safe review boundaries: pause without approving, resume with a new token."""
    from . import project_work
    from .store import state_root,locked,connect
    if result["status"]=="CLARIFY":
        board.line("  추가 확인: "+ui.visible(result["question"]))
        return
    if result["status"]=="CANCELLED" and "id" not in result:
        board.line("  전송을 취소했어요.")
        return
    root=state_root(state,create=False)
    job=result["id"]
    _show_sol(board,result["plan"].get("codex_sol"))
    if result["plan"].get("codex_sol"):
        board.line("  /project-status "+ui.visible(job))
    while result["status"] in {"WAITING_APPROVAL","VERIFIED_COPY"}:
        from .setup_wizard import require_project_execution
        try:
            require_project_execution(state)
        except ValueError as exc:
            board.line("  ! "+ui.visible(str(exc)))
            return
        if result["status"]=="WAITING_APPROVAL":
            plan=result["plan"]
            board.line("  프로젝트 수정 계획 · 원본 보존")
            if plan.get("repair"):
                board.line("  재작업 · 이전 검수 결과 기반 · 새 승인 필요")
                board.line("  이전 작업: "+ui.visible(plan["repair"]["parent_job"]))
            if plan.get("skill"):
                board.line("  스킬: "+ui.visible(plan["skill"]["name"]))
            for c in plan["changes"]:
                board.line("  "+ui.visible(c["path"]))
                if scope:=c.get("scope"):
                    board.line(f"    함수 {ui.visible(scope['name'])} · 수정 허용 {scope['first']}–{scope['last']}행")
                board.line("    - "+ui.visible(c["before"]))
                board.line("    + "+ui.visible(c["after"]))
            board.line(f"  출력: {ui.visible(plan['output'])} · 추적 파일 사본")
            answer=board._read_prompt("  수정 사본을 만들려면 YES (잠깐만 / 취소): ")
            action=project_work.run
            token=result["approval"]
            kwargs={}
        else:
            board.line("  ✓ 수정 사본 검증 · 원본 유지")
            board.line("  "+ui.visible(result["receipt"]["artifact"]))
            board.line("  테스트: "+ui.visible(" ".join(result["plan"]["test_command"])))
            board.line("  주의: 신뢰하는 프로젝트 코드만 실행하세요. OS 격리는 제공하지 않습니다.")
            answer=board._read_prompt("  별도 테스트 실행을 승인하려면 YES (잠깐만 / 취소): ")
            action=project_work.test_run
            token=result["test_approval"]
            kwargs={"trusted":True}
        with locked(root),connect(root) as db:
            if answer=="YES":
                try:
                    require_project_execution(state)
                except ValueError as exc:
                    board.line("  ! "+ui.visible(str(exc)))
                    return
                result=action(db,job,token,**kwargs)
            elif answer in {"취소","취소해줘","NO"}:
                result=project_work.cancel(db,job)
            else:
                result=project_work.pause(db,job)
        if result["status"].startswith("PAUSED_"):
            board.project_paused_id=job
            board.line("  일시 중지 · 계속해줘로 검토 재개 (새 승인 필요)")
            board.line("  또는 /project-resume "+ui.visible(job))
            return
    board.project_paused_id=None
    label={"TESTS_PASSED":"✓ 테스트 통과","TESTS_FAILED":"! 테스트 실패",
           "TESTS_UNVERIFIED":"! 미검증 · 통과한 테스트가 없습니다","CANCELLED":"× 취소","BLOCKED":"! 작업 중단"}.get(result["status"],result["status"])
    board.line("  "+ui.visible(label)+" ("+ui.visible(result["status"])+")")
    if result.get("test_receipt"):
        proof=result["test_receipt"]
        board.line(f"  통과 {proof['passed']}개 · 건너뜀 {proof['skipped']}개 · 실패 {proof['failures']}개 · 오류 {proof['errors']}개 · 종료 코드 {proof['returncode']}")
        board.line("  자세히: /project-status "+ui.visible(job))
        if result["status"]=="TESTS_FAILED" and not result["plan"].get("repair"):
            project_repair_review(board,state,job)
        elif result["status"]=="TESTS_FAILED":
            board.line("  재작업 상한 도달 · 새 작업 계획에서 다시 검토하세요.")
    if result.get("reason"):
        board.line("  ! "+ui.visible(result["reason"]))

def project_repair_review(board,state,job):
    """Offer one bounded repair without requiring a command or guessing a fault."""
    from . import project_work
    from .store import state_root,locked,connect
    root=state_root(state,create=False)
    try:
        with locked(root),connect(root) as db:
            options=project_work.repair_options(db,job)
    except (ValueError,OSError,KeyError,TypeError) as exc:
        board.line("  재작업 보류: "+ui.visible(str(exc)))
        return
    board.line("  실패 근거 (테스트 출력, 신뢰하지 않는 데이터):")
    for line in options["failure"]["output_tail"].splitlines()[-8:]:
        board.line("    "+ui.visible(line))
    board.line("  이전 변경 파일 중 재검토할 범위를 고르세요. 실패 파일은 자동 확정하지 않습니다.")
    for index,path in enumerate(options["paths"],1):
        board.line(f"    {index}. "+ui.visible(path))
    answer=board._read_prompt("  재검토할 번호 (쉼표로 구분, Enter=종료): ")
    if answer is None or not answer.strip():
        board.line("  실패한 사본과 검수 기록을 그대로 보존했어요.")
        return
    answer=answer.strip()
    if answer=="YES" and len(options["paths"])==1:
        answer="1"
    parts=[part.strip() for part in answer.split(",")]
    if (not parts or len(parts)>len(options["paths"]) or
        any(not p.isascii() or not p.isdecimal() or len(p)>1 or
            not 1<=int(p)<=len(options["paths"]) for p in parts) or
        len(set(parts))!=len(parts)):
        board.line("  재작업하지 않았어요. 표시된 파일 번호만 선택할 수 있습니다.")
        return
    paths=[options["paths"][int(p)-1] for p in parts]
    board.line("  이전 목적과 실패 근거로 선택 파일의 수정안만 생성 중")
    try:
        request=options["request"]
        # One clarification can refine the original goal, never the selected
        # paths. A clarification is not a persisted repair or an approval.
        for attempt in range(2):
            with locked(root),connect(root) as db:
                current=project_work.repair_options(db,job)
                if current["evidence"]!=options["evidence"]:
                    raise ValueError("REPAIR_EVIDENCE_CHANGED")
                repair=_project_repair_plan(db,state,board,job,paths,request)
            if repair["status"]!="CLARIFY":
                project_review(board,state,repair)
                return
            board.line("  추가 확인: "+ui.visible(repair["question"]))
            if attempt:
                board.line("  추가 확인 상한 도달 · 기존 실패 기록을 보존합니다.")
                return
            reply=board._read_prompt("  추가 설명 (Enter=종료): ")
            if (reply is None or not reply.strip() or natural_intent(reply) is not None
                or reply.strip() in {"취소","취소해줘","NO"}):
                board.line("  재작업하지 않았어요. 기존 실패 기록은 그대로입니다.")
                return
            request=options["request"]+"; 추가 설명: "+reply.strip()
    except (ValueError,OSError,KeyError,TypeError) as exc:
        board.line("  재작업 보류: "+ui.visible(str(exc)))


def project_resume(board,state,job):
    from . import project_work
    from .store import state_root,locked,connect
    root=state_root(state,create=False)
    with locked(root),connect(root) as db:
        result=project_work.resume(db,job)
    project_review(board,state,result)


def project_goal(board,state,root,output,request,*,sol=False):
    from .project_doma import propose,propose_sol,infer_local
    from .skill_registry import read_catalog
    from .setup_wizard import codex_sol_for,infer_for
    board.line("  Context Retrieval → Task Planner · 파일과 작업 카드 제안 중")
    try:
        executable=codex_sol_for(state)
        if sol or executable:
            result=propose_sol(root,request)
            project_plan_review(board,state,root,output,result,sol=True,executable=executable)
            return
        result=propose(root,request,registered_skills=read_catalog(state),infer=infer_for(state,"code",fallback=infer_local))
        project_plan_review(board,state,root,output,result)
    except (ValueError,OSError) as exc:
        board.line("  ! "+ui.visible(str(exc)))



_INPUT_CANCELLED=object()


def _ask_path(board,label,*,directory,optional=False):
    value=board._read_prompt(label)
    if value is None or value.strip() in {'quit','exit','취소'}:
        return _INPUT_CANCELLED
    if not value.strip():return None if optional else _INPUT_CANCELLED
    p=Path(value.strip()).expanduser().resolve(strict=True)
    if not (p.is_dir() if directory else p.is_file()):
        raise ValueError('기존 폴더 또는 파일의 정확한 경로를 지정하세요.')
    return p


def automatic_request(board,state,request):
    """Saku proposes a category; no category is an approval or file selection."""
    from .intent_router import classify
    from . import setup_wizard
    from .agent_runtime import _valid_request
    _valid_request(request)
    from .saku_locale import refusal_for
    config=setup_wizard.load_settings(state)
    refusal=refusal_for(request,config.get('language','ko') if config else 'ko')
    if refusal is not None:
        board.line("  "+ui.visible(refusal))
        return
    board.line("  사쿠 · 요청 유형 확인 중")
    session=board.get_saku(state)
    try:
        intent=classify(request,session.complete)
    except (ValueError,OSError):
        board.close_saku()
        raise
    if intent=='chat':
        board.line("  사쿠 · 언어별 대화 (도구 실행 없음)")
        try:result=setup_wizard.chat(state,request,session=session)
        except (ValueError,OSError):
            board.close_saku()
            raise
        for line in result['text'].splitlines():board.line("  "+ui.visible(line))
        return
    # Apple unified memory may not be sufficient for simultaneous Saku and
    # specialist weights. Close the owned inference server before loading another.
    board.close_saku()
    if intent in ('code_answer','document_answer','reasoning_answer'):
        role=intent.split('_',1)[0]
        board.line("  전문 모델 · "+role+" (답변만, 도구 실행 없음)")
        result=setup_wizard.specialist_answer(state,role,request)
        for line in result['text'].splitlines():board.line("  "+ui.visible(line))
    elif intent=='code_work':
        workspace=setup_wizard.workspace_for(state)
        if workspace is None:
            root=_ask_path(board,"  작업할 Git 프로젝트 폴더 (Enter=취소): ",directory=True)
            if root is _INPUT_CANCELLED:return
            output=_ask_path(board,"  기존 사본 저장 폴더 (Enter=취소): ",directory=True)
            if output is _INPUT_CANCELLED:return
            if root==output or root in output.parents:raise ValueError('출력 폴더는 원본 프로젝트 밖에 있어야 합니다.')
            workspace=(root,output)
        board.line("  코딩 모델 · 선택된 작업 공간에서 계획만 제안")
        project_goal(board,state,*workspace,request)
    elif intent=='document_work':
        source=_ask_path(board,"  읽거나 수정할 HWPX/텍스트 문서 경로 (Enter=취소): ",directory=False)
        if source is _INPUT_CANCELLED:return
        from .file_tools import SUFFIXES
        if source.suffix.lower() not in SUFFIXES|{'.hwpx'}:
            raise ValueError('HWPX 또는 지원되는 UTF-8 텍스트 파일만 선택하세요.')
        output=_ask_path(board,"  사본 저장 폴더 (Enter=읽기 전용): ",directory=True,optional=True)
        if output is _INPUT_CANCELLED:return
        board.line("  문서 모델 · 선택된 원본 범위에서 승인 요청")
        agent_request(board,state,request,source=source,output=output,role='document')
    elif intent=='tool_work':
        board.line("  추론 모델 · 등록 도구 계획만 제안")
        agent_request(board,state,request,role='reasoning')
    elif intent=='clarify':
        board.line("  대화, 코딩, 문서, 도구 중 원하는 작업과 목표를 조금 더 알려 주세요.")
    else:
        raise ValueError('분류 결과를 확인하지 못했습니다. 실행하지 않았어요.')

def main(state,*,project=None):
    board=ConsoleBoard()
    try:return _main(state,board,project=project)
    finally:board.close_saku()


def _main(state,board,*,project=None):
    if project is not None:
        from .project_cake import load_project
        selected=load_project(project[0])
        output=Path(project[1]).expanduser().resolve(strict=True)
        if not output.is_dir() or output==selected.root or selected.root in output.parents:
            raise ValueError("select existing output directory outside source project")
        project=(selected.root,output)
    from .setup_wizard import load_settings
    from .visual.setup_language import translate
    cfg=load_settings(state)
    board.language=cfg.get('language','ko') if cfg else 'ko'
    board.startup_context = (state,cfg,project)
    dashboard = board.welcome()
    board.project_paused_id=None
    if not dashboard:
        board.line(translate(board.language,"  /setup · 모델과 작업 공간 간편 설정"))
    if project is not None and not dashboard:
        board.line("  프로젝트 세션 · "+ui.visible(str(project[0])))
        board.line("  사본 저장: "+ui.visible(str(project[1])))
        board.line("  자연어로 작업 목표를 말하세요. 원본은 수정하지 않습니다.")
    first = True
    while True:
        board.line()
        raw = board.read_command(first)
        if raw is None:
            board.line()
            return 0
        first = False
        if not raw:
            continue
        intent = natural_intent(raw)
        if intent is not None:
            kind, prefer = intent
            if kind == "pause":
                board.line("  실행 중인 작업이 없어요. 현재 상태를 유지합니다.")
                continue
            if board.project_paused_id is not None and prefer is None:
                try:
                    project_resume(board,state,board.project_paused_id)
                except (ValueError,OSError) as exc:
                    board.line("  ! "+ui.visible(str(exc)))
                continue
            if board.paused_job is None:
                board.line("  아직 선택된 일시 중지 작업이 없어요.")
                continue
            ui.action(state, board, "resume", board.paused_job, prefer=prefer)
            continue
        raw = {"demo": "/demo", "status": "/status", "help": "/help"}.get(raw, raw)
        if not raw.startswith("/") and not raw.startswith(("!","$","`","<incomplete input>")):
            if project is not None:
                project_goal(board,state,*project,raw)
            else:
                from . import setup_wizard
                try:
                    if setup_wizard.load_settings(state) is not None:
                        automatic_request(board,state,raw)
                    else:
                        agent_request(board,state,raw)
                except (ValueError,OSError) as exc:
                    board.line("  ! "+ui.visible(str(exc)))
            continue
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
        if command not in {"/help","/status","/inspect","/agent-status","/project-status","/document-status"}:
            board.close_saku()
        if command == "/exit":
            return 0
        if command == "/help":
            for name, (usage, desc, _, _) in COMMANDS.items():
                board.line(f"  {name}{usage:<10}  {desc}")
        elif command == "/setup":
            from .setup_wizard import run_wizard
            try:
                result=run_wizard(state,ask=board._read_prompt,say=board.line,
                           interactive=getattr(board,'live',False) and sys.stdin.isatty(),choose_language=True)
                if result['status']=='SAVED':board.language=result['settings'].get('language','ko')
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command in {"/project-plan","/project-parallel"}:
            request=board._read_prompt("  프로젝트에서 무엇을 할까요? ")
            if request is None:
                return 0
            project_goal(board,state,args[0],args[1],request,sol=command=="/project-parallel")
        elif command == "/project-edit":
            from . import project_work
            from .store import state_root,locked,connect
            request=board._read_prompt("  어떤 부분을 수정할까요? ")
            if request is None:
                return 0
            board.line("  로컬 AI · 수정 계획 생성 중")
            try:
                root=state_root(state)
                with locked(root),connect(root) as db:
                    from .setup_wizard import infer_for
                    result=project_work.create(db,args[0],args[1],args[2:],request,infer=infer_for(state,"code"))
                project_review(board,state,result)
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command == "/project-repair":
            from .store import state_root,locked,connect
            request=board._read_prompt("  실패한 검수를 보고 어떤 부분을 재수정할까요? ")
            if request is None:
                return 0
            try:
                root=state_root(state,create=False)
                with locked(root),connect(root) as db:
                    result=_project_repair_plan(db,state,board,args[0],args[1:],request)
                project_review(board,state,result)
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command == "/project-resume":
            try:
                project_resume(board,state,args[0])
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command == "/project-status":
            from . import project_work
            from .store import state_root,locked,connect
            try:
                root=state_root(state,create=False)
                with locked(root),connect(root) as db:
                    info=project_work.status(db,args[0])
                board.line("  "+ui.visible(info["status"]))
                _show_sol(board,info["plan"].get("codex_sol"))
                if info.get("receipt"):
                    board.line("  "+ui.visible(info["receipt"]["artifact"]))
                if info.get("test_receipt"):
                    proof=info["test_receipt"]
                    board.line(f"  통과 {proof['passed']}개 · 건너뜀 {proof['skipped']}개 · 실패 {proof['failures']}개 · 오류 {proof['errors']}개 · 종료 코드 {proof['returncode']}")
                    for line in proof["output_tail"].splitlines()[-12:]:
                        board.line("  "+ui.visible(line))
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command == "/project":
            from .project_cake import explore
            request=board._read_prompt("  어떤 코드나 기능을 찾을까요? ")
            if request is None:
                return 0
            board.line("  Context Retrieval · 읽기 전용 프로젝트 탐색 중")
            try:
                from .setup_wizard import infer_for
                result=explore(args[0],request,infer=infer_for(state,"code"))
                cover=result["coverage"]
                board.line(f"  추적 {cover['tracked']}개 · 탐색 {cover['indexed']}개 · 제외 {cover['skipped']}개")
                if result["status"]=="CLARIFY":
                    board.line("  추가 확인: "+ui.visible(result["question"]))
                elif result["status"]=="NO_MATCH":
                    board.line("  관련 코드를 찾지 못했어요. 함수 이름이나 키워드로 다시 검색하세요.")
                else:
                    for hit in result["excerpts"]:
                        board.line(f"  {ui.visible(hit['path'])}:{hit['first']}-{hit['last']}")
                        for line in hit["text"].splitlines():
                            board.line("    "+ui.visible(line))
                    board.line("  읽기 완료 · 파일 변경/코드 실행 없음")
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command == "/agent":
            request=board._read_prompt("  어떤 작업을 할까요? ")
            if request is None:
                return 0
            agent_request(board,state,request,
                          source=Path(args[0]).expanduser() if args else None,
                          output=Path(args[1]).expanduser() if len(args)==2 else None)
        elif command == "/agent-next":
            request=board._read_prompt("  이전 결과를 바탕으로 어떤 작업을 할까요? ")
            if request is None:
                return 0
            agent_request(board,state,request,parent_id=args[0],
                          source=Path(args[1]).expanduser() if len(args)>1 else None,
                          output=Path(args[2]).expanduser() if len(args)>2 else None)
        elif command == "/agent-status":
            from .agent_runtime import AgentController
            from .store import state_root, locked, connect
            try:
                root=state_root(state,create=False)
                with locked(root),connect(root) as db:
                    result=AgentController(db,root).status(args[0])
                agent_result(board,result,detail=True)
            except (ValueError,OSError) as exc:
                board.line("  ! "+ui.visible(str(exc)))
        elif command == "/replay":
            board.review_motion(automatic=False)
        elif command == "/timeline":
            if board.motion.review is None or not board.motion.review.frames:
                board.line("  아직 기록된 작업이 없어요.")
            else:
                for line in board.motion.review.summary():
                    board.line(ui.visible(line))
        elif command in {"/document-status", "/document-resume"}:
            from .document_execution import DocumentController
            from .store import state_root, locked, connect
            try:
                root = state_root(state, create=False)
                motion = board.motion
                with locked(root), connect(root) as db:
                    ctl = DocumentController(db, root, progress=motion.event)
                    if command == "/document-status":
                        result = ctl.status(args[0])
                    else:
                        with motion.running("document"):
                            result = ctl.resume(args[0])
                            motion.finish(result)
                if command == "/document-resume":
                    board.review_motion()
                board.render_document(result)
            except (ValueError, OSError) as exc:
                board.line("  ! " + ui.visible(str(exc)))
        elif command in {"/document", "/document-exact"}:
            from .real_document import preview
            from .document_execution import DocumentController
            from .store import state_root, locked, connect
            from .visual.loading import LoadingMotion
            source, output_dir = (Path(a).expanduser() for a in args)
            if not output_dir.is_dir():
                board.line("  ! 기존 출력 폴더를 지정하세요.")
                continue
            try:
                skill = None
                if command == "/document":
                    from .document_advisor import propose
                    from .skill_registry import select_skill
                    skill = select_skill("document")
                    from .visual.loading import LoadingMotion
                    request = board._read_prompt("  무엇을 수정할까요? ")
                    if request is None:
                        return 0
                    board.line("  로컬 AI가 수정 계획을 검토하고 있어요.")
                    motion = LoadingMotion()
                    with motion.running("document"):
                        motion.event("plan", ([{"id":"수정 계획","goal":"자연어 요청 해석"}], set()))
                        from .setup_wizard import local_config_for
                        plan = propose(source, request, output_dir, skill=skill,
                                       config=local_config_for(state,"document"))
                    pairs = [(c["before"], c["after"]) for c in plan["changes"]]
                else:
                    old = board._read_prompt("  변경 전 전체 텍스트: ")
                    if old is None:
                        return 0
                    new = board._read_prompt("  변경 후 텍스트: ")
                    if new is None:
                        return 0
                    pairs = [(old, new)]
                    plan = preview(source, pairs, output_dir)
                root = state_root(state)
                with locked(root), connect(root) as db:
                    job = DocumentController(db, root).create(plan, skill=skill)
                board.line("  작업 ID: " + ui.visible(job["id"]))
                board.render_document(job)
                for c in plan["changes"]:
                    board.line("  " + ui.visible(c["before"]) + " → " + ui.visible(c["after"])
                               + f" ({c['matches']}곳)")
                board.line(f"  수정 대상 {plan['matches']}개 · 원본은 보존됩니다.")
                answer = board._read_prompt("  적용하려면 YES: ")
                if answer is None:
                    with locked(root), connect(root) as db:
                        DocumentController(db, root).cancel(job["id"])
                    return 0
                if answer != "YES":
                    with locked(root), connect(root) as db:
                        DocumentController(db, root).cancel(job["id"])
                    board.line("  취소: 문서 변경 없음")
                    continue
                motion = board.motion
                with locked(root), connect(root) as db, motion.running("document"):
                    result = DocumentController(db, root, progress=motion.event).run(job["id"], job["approval"])
                    motion.finish(result)
                board.review_motion()
                board.render_document(result)
                if result["status"] != "VERIFIED_STRUCTURE":
                    board.line("  ! " + ui.visible(result["status"] + ": " + str(result["reason"])))
                    continue
                evidence = result["verification"]
                board.line("  ✓ 구조 검수 통과: " + ui.visible(evidence["document"]))
                board.line("  시각 조판 및 미리보기 캐시는 별도 확인 필요")
            except (ValueError, OSError) as exc:
                board.line("  ! " + ui.visible(str(exc)))
        elif command == "/demo":
            demo(state, board)
        elif command == "/resume" and len(args) == 2:
            ui.action(state, board, "resume", args[0], prefer=args[1])
        else:
            ui.action(state, board, command[1:], args[0] if args else None)
