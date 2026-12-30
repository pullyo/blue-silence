"""Human-facing terminal menu and progress; controller remains the source of truth."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import unicodedata

from .. import handoff
from ..controller import Controller
from ..store import connect, locked, state_root
from ..steering import TerminalPause
from .loading import LoadingMotion

LABEL = {"storage":"저장 로직", "screen":"설정 화면", "summary":"통합 요약"}
STATE = {"QUEUED":"대기", "RUNNING":"작업 중", "PAUSED":"일시 중지", "WAITING_APPROVAL":"승인 대기", "READY_TO_VERIFY":"검수 대기",
         "VERIFIED":"검수 통과", "BLOCKED":"중단", "REJECTED":"변경 거부", "FAILED":"검수 실패"}
REASONS = {"OPERATOR_PAUSED":"사용자 요청으로 안전한 배치 경계에서 멈췄어요.","unfinished execution intent; no automatic replay":"이전 실행 결과가 불명확해 다시 실행하지 않았어요.",
           "verification failed after one repair":"한 번 재시도했지만 검수를 통과하지 못했어요.",
           "frozen snapshot does not match the current artifact":"검수할 때의 버전과 현재 산출물이 달라요."}
DEMO = Path(__file__).resolve().parents[2] / "examples" / "settings-demo.json"

def visible(value):
    # Never let a label, file path or error output inject terminal controls.
    return "".join(c if not unicodedata.category(c).startswith("C") else f"\\u{ord(c):04x}"
                   for c in str(value))

class Board:
    def __init__(self):
        self.live = sys.stdout.isatty() and os.environ.get("TERM") not in (None,"dumb")
        self.color = self.live and "NO_COLOR" not in os.environ
        self.active_line = False
        self.motion = LoadingMotion()

    def line(self, text=""):
        with self.motion.lock:
            if self.active_line:
                print("\r\x1b[2K",end="",flush=True)
                self.active_line = False
            print(text,flush=True)

    def progress(self, text):
        # Keep the work/input region append-only while the footer animates.
        with self.motion.lock:
            cols = shutil.get_terminal_size((80,24)).columns
            if self.live and not self.motion.active and 2 * len(text) < cols and "NO_COLOR" not in os.environ:
                if self.active_line:
                    print("\r\x1b[2K",end="")
                print(text,end="",flush=True)
                self.active_line = True
            else:
                self.line(text)

    def event(self, kind, payload):
        if self.motion.event(kind, payload):
            return
        if kind == "batch":
            names = " · ".join(LABEL.get(k,k) for k in payload)
            self.progress(("◉ 동시 작업: " if len(payload) > 1 else "◉ 작업 중: ") + names)
        elif kind == "card":
            name, outcome = payload
            mark = "◇" if outcome == "PROPOSED" else "!"
            label = "변경안 제출" if outcome == "PROPOSED" else STATE.get(outcome,outcome)
            self.line(f"  {mark} {LABEL.get(name,name)} · {label}")
        elif kind == "verify":
            self.progress("◉ 최종 검수 중")

    def render(self, result):
        if isinstance(result,list):
            if not result:
                self.line("아직 작업이 없어요.")
            for entry in result:
                self.render(entry)
            return
        status = result["status"]
        title = f"{STATE.get(status,status)} ({status})"
        if self.color:
            tone = 32 if status == "VERIFIED" else 33 if status == "READY_TO_VERIFY" else 36
            title = f"\x1b[{tone}m{title}\x1b[0m"
        self.line()
        self.line(f"  {visible(result['id'])}   |   {title}")
        latest = {a["card"]:a for a in result["attempt_log"]}
        for key, item in latest.items():
            state = item["outcome"]
            if state == "PROPOSED":
                text = "검수 통과" if status == "VERIFIED" else "변경안 제출"
                mark = "✓" if status == "VERIFIED" else "◇"
            else:
                text = STATE.get(state,"실행 기록 확인 필요")
                mark = "!"
            self.line(f"  {mark} {LABEL.get(key,key)}   {text} · 시도 {item['attempt']}")
        if status == "VERIFIED" and result["verification"] and getattr(self, "live", False):
            self.line("  ✓ 100% 검수 통과")
        if result["verification"]:
            self.line(f"  ✓ 최종 검수 · 스냅샷 {result['snapshot_hash'][:12]}")
        if result["reason"]:
            self.line("  ! " + visible(REASONS.get(result["reason"],result["reason"])))
        quality = result.get("quality")
        if quality and quality["penalty_points"]:
            self.line(f"  품질 벌점: {quality['penalty_points']}점 (기록된 검증·거부 증거)")
        if "resume_block" in result:
            bookmark = json.dumps(result["resume_block"], ensure_ascii=False, separators=(",", ":"))
            self.line(f"  책갈피 ({result['resume_block_bytes']} B): " + visible(bookmark))
        self.line("  모의 실행 엔진 · 실제 AI 호출 없음")

def invoke(state, board, command, arg, *, prefer=None):
    root = state_root(state)
    with locked(root), connect(root) as db:
        interrupt = (TerminalPause(sys.stdin, reader=board.terminal_input, defer=board.defer_command,
                                    on_line=board.receive_steering)
                     if command in {"start", "resume"} and threading.current_thread() is threading.main_thread()
                     and hasattr(board, "terminal_input")
                     else None)
        if interrupt is not None and interrupt.enabled:
            board.line("  Enter 또는 /pause: 안전한 배치 경계에서 일시 중지 (입력은 실행하지 않음)")
        ctl = Controller(db,root,progress=board.event,interrupt_requested=interrupt)
        out = (ctl.resume(arg, prefer=prefer) if command == "resume" else getattr(ctl,command)(arg))
        if command == "start":
            # At most one bounded repair is allowed by the controller.
            for _ in range(2):
                if out["status"] != "READY_TO_VERIFY":
                    break
                out = ctl.verify(out["id"])
        if getattr(board, "show_evidence", False) and command != "inspect" and isinstance(out, dict):
            out = ctl.inspect(out["id"])
        return out

def get(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        return None

def main(state, spec=None):
    board = Board()
    board.line("  BLUE SILENCE  /  TERMINAL")
    board.line("  ─────────────────────")
    if spec:
        board.line("  합성 작업을 시작해요.")
        return action(state,board,"start",spec)
    while True:
        board.line()
        board.line("  1 데모 실행  ·  2 작업 현황  ·  3 재개")
        board.line("  4 검수      ·  5 작업 카드 파일 열기  ·  0 종료")
        choice = get("  선택 › ")
        if choice is None or choice in {"0","q","Q"}:
            return 0
        if choice == "1":
            action(state,board,"start",DEMO)
        elif choice == "2":
            action(state,board,"status",None)
        elif choice in {"3","4","5"}:
            arg = get("  작업 카드 JSON 경로 › " if choice == "5" else "  작업 ID › ")
            if arg is None:
                return 0
            if arg:
                action(state,board,{"3":"resume","4":"verify","5":"start"}[choice],arg)
        elif choice:
            board.line("  0~5 중에서 골라 주세요.")

def action(state, board, command, arg, *, prefer=None):
    try:
        if command == "context":
            from ..store import search_state

            matches = search_state(state, None, arg)
            for line in json.dumps(matches, ensure_ascii=True, indent=2).split("\n"):
                board.line(visible(line))
            return 0
        if command == "handoff":
            # Shared by both console layouts; never enter the write path.
            report = handoff.export(state, arg)
            for line in json.dumps(report, ensure_ascii=True, indent=2).split("\n"):
                board.line(visible(line))
            return 0
        if command == "start" and isinstance(arg,str):
            arg = Path(arg).expanduser()
        motion = getattr(board, "motion", None)
        with motion.running(command) if motion is not None else nullcontext():
            result = (invoke(state,board,command,arg,prefer=prefer) if prefer is not None
                      else invoke(state,board,command,arg))
            if motion is not None:
                motion.finish(result)
        # Replay only after the controller lock and live region are released.
        if command in {"start","resume","verify"} and hasattr(board,"review_motion"):
            board.review_motion()
        if command == "inspect":
            board.render_evidence(result)
        else:
            board.render(result)
        return 0
    except FileNotFoundError as exc:
        board.line("  ! 파일이나 폴더를 열 수 없어요: " + visible(exc.filename or "경로를 확인해 주세요."))
    except (ValueError,OSError,sqlite3.Error) as exc:
        board.line("  ! " + visible(exc))
    return 2
