"""Presentation-only CLI motion; no progress guesses or execution authority."""
from contextlib import contextmanager
import os
import sys
import threading
import time
import unicodedata
from . import route
from .replay import ReviewTimeline

FRAME_SECONDS = 0.24
MIN_COLS = 64
MIN_ROWS = 18
PANEL_ROWS = 8
_WIDTH = 24
_RING = ((11, 0), (14, 0), (17, 0), (20, 1),
         (21, 2), (20, 3), (17, 4), (14, 4),
         (11, 4), (8, 4), (5, 4), (2, 3),
         (1, 2), (2, 1), (5, 0), (8, 0))
_ART_COLUMN = 36
_LABEL = {"storage": "저장 로직", "screen": "설정 화면", "summary": "통합 요약"}
_STATE = {"PROPOSED": "변경안 제출", "BLOCKED": "중단", "REJECTED": "변경 거부",
          "PROVIDER_UNAVAILABLE": "공급자 대기"}


def frame(stage, tick):
    """A packet moving along a fixed task route, never a filled progress bar."""
    if stage == "작업":
        pos = tick % 17
        track = "".join("●" if i == pos else "─" for i in range(17))
        return ("○" + track + "▷◇").ljust(_WIDTH)
    return ("·" * (1 + tick % 3)).ljust(_WIDTH)


def motion_scene(stage, tick):
    """Five fixed terminal rows: orbit for planning, radar for verification."""
    cells = [[" "] * _WIDTH for _ in range(5)]
    for x, y in _RING:
        cells[y][x] = "·"
    x, y = _RING[tick % len(_RING)]
    cx, cy = 11, 2
    if stage == "검수":
        # Sweep a visible radial beam; it is intentionally not a progress meter.
        steps = max(abs(x - cx), abs(y - cy))
        for step in range(1, steps, 2):
            px = round(cx + (x - cx) * step / steps)
            py = round(cy + (y - cy) * step / steps)
            cells[py][px] = "•"
    cells[cy][cx] = "◉"
    cells[y][x] = "●"
    return tuple("".join(row) for row in cells)


class LoadingMotion:
    """Render the actual card board in a compact, fixed top region.

    One thread writes a bounded frame, never reads stdin or touches the controller.
    The main terminal output shares its lock. The canonical input stays in the
    scrolling region; cursor save/restore never edits the input line.
    """
    def __init__(self):
        self.lock = threading.RLock()
        self.active = False
        self.document_mode = False
        self.agent_mode = False
        self.agent_snapshot = None
        self.agent_document = None
        self.agent_phase = ""
        self.stage = ""
        self.tick = 0
        self._phase_started = time.monotonic()
        self._last_rows = ()
        self._stop = threading.Event()
        self._thread = None
        self._stream = None
        self._size = None
        self.cards = {}
        self.goal = ""
        self.verification = "대기"
        self.final = None
        self.route_mode = False
        self.graph_cards = []
        self.document_snapshot = None
        self.document_phase = ""
        self.route_events = []
        self.review = None
        self.recording_review = False

    @staticmethod
    def eligible(stream):
        term = os.environ.get("TERM", "")
        return (stream.isatty() and term.startswith(("xterm", "rxvt", "alacritty"))
                and not any(k in os.environ for k in
                            ("NO_COLOR", "OWNER_CHEF_NO_MOTION", "TMUX", "STY")))

    def _write(self, content):
        self._stream.write(content)
        self._stream.flush()

    def _terminal_size(self):
        return os.get_terminal_size(self._stream.fileno())

    @staticmethod
    def _clip(value, width):
        result = []
        for ch in str(value):
            if unicodedata.category(ch).startswith("C"):
                ch = "?"
            size = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if width < size:
                break
            result.append(ch)
            width -= size
        return "".join(result)

    @classmethod
    def _with_art(cls, label, art):
        label = cls._clip(label, 29)
        columns = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                      for ch in label)
        return label + " " * max(3, 32 - columns) + art

    def _rows(self):
        phase = "계획" if self.stage == "계획" else "검수" if self.stage == "검수" else "작업"
        if self.final:
            phase = self.final
        planning = self.stage == "계획" and not self.final
        checking = self.verification == "검사 중" and not self.final
        rows = [("  BLUE SILENCE   /   " + phase + ("   ·   실제 문서" if self.document_mode else "   ·   모의 작업"), "1;37", ""),
                ("  목표: " + self.goal if self.goal else "  작업 요청 확인", "2", "")]
        plan = ("계획 [작업 분해]" if planning else
                "계획 [확인]" if not self.cards else "계획 [카드 준비]")
        rows.append((self._with_art("  " + plan, "" if planning else "✓" if self.cards else "·"),
                     "96" if planning else "37", ""))
        for key, status in self.cards.items():
            running = status == "작업 중" and not self.final
            mark = ("" if running else "✓" if status == "검수 통과" else
                    "◇" if status in ("변경안 제출", "통합") else "·")
            rows.append((self._with_art("  " + _LABEL.get(key, key) + " [" + status + "]", mark),
                         "96" if running else "32" if status == "검수 통과" else "37",
                         frame("작업", self.tick).rstrip() if running else ""))
        while len(rows) < 6:
            rows.append(("", "0", ""))
        rows.append((self._with_art("  독립 검수 [" + self.verification + "]",
                                    "" if checking else "✓" if self.verification == "검수 통과" else "·"),
                     "96" if checking else "32" if self.verification == "검수 통과" else "37", ""))
        # A single spatial scene shares the same board as the real card labels.
        if planning or checking:
            for i, art in enumerate(motion_scene("계획" if planning else "검수", self.tick), 2):
                line, tone, _ = rows[i]
                rows[i] = (line, tone, art)
        rows.append(("", "0", ""))
        return rows

    def _draw(self):
        if not self.active:
            return
        if self._terminal_size() != self._size:
            self._restore()
            self._stop.set()
            return
        # Status events may arrive in bursts; only elapsed time advances art.
        self.tick = max(0, int((time.monotonic() - self._phase_started) / FRAME_SECONDS))
        if self.agent_mode or self.route_mode:
            if self.agent_mode:
                rows = route.agent_rows(self.agent_snapshot or {"status":"WAITING_APPROVAL","steps":[]},
                                        self._size.columns,self.agent_phase,self.tick,True,
                                        document=self.agent_document)
            elif self.document_mode and self.document_snapshot is not None:
                rows = route.document_rows(self.document_snapshot, self._size.columns,
                                           self.document_phase, self.tick, True, self.route_events)
            else:
                rows = route.synthetic_rows(self.graph_cards, self.cards, self.verification,
                                            self.final, self._size.columns, self.goal, self.tick, True)
                if self.document_mode:
                    rows = ["  blusil / REAL HWPX", "  TASK ROUTE", "  "+("◐","◓","◑","◒")[self.tick%4]+" Planning / waiting for actual cards"]
            rows = tuple(rows + [""] * max(0, (route.AGENT_ROWS if self.agent_mode else route.ROUTE_ROWS)-len(rows)))
            pieces = ["\x1b7"]
            for i, line in enumerate(rows, 1):
                if i <= len(self._last_rows) and self._last_rows[i-1] == line:
                    continue
                pieces.append(f"\x1b[{i};1H\r\x1b[2K" + line + "\x1b[0m")
            if len(pieces) > 1:
                self._write("".join(pieces)+"\x1b8")
            self._last_rows = rows
            return
        if (not self.document_mode and not self.agent_mode
                and self._size.columns >= 76 and self._size.lines >= 21):
            from .startup import work_rows
            rows = tuple(work_rows(self._size.columns, self.cards, self.goal, self.stage,
                                   self.verification, self.final, self.tick))
            pieces = ["\x1b7"]
            for i,line in enumerate(rows,1):
                if i <= len(self._last_rows) and self._last_rows[i-1] == line:
                    continue
                pieces.append(f"\x1b[{i};1H\r\x1b[2K"+line+"\x1b[0m")
            if len(pieces)>1:
                self._write("".join(pieces)+"\x1b8")
            self._last_rows=rows
            return
        rows = tuple(self._rows())
        pieces = ["\x1b7"]
        for i, (line, tone, art) in enumerate(rows, 1):
            if i <= len(self._last_rows) and self._last_rows[i - 1] == (line, tone, art):
                continue
            limit = self._size.columns - 1
            display = self._clip(line, limit)
            if art:
                columns = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                              for ch in display)
                display += " " * max(0, _ART_COLUMN - columns)
                display += "\x1b[96m" + self._clip(art, max(0, limit - max(columns, _ART_COLUMN)))
            pieces.append(f"\x1b[{i};1H\r\x1b[2K\x1b[{tone}m" + display + "\x1b[0m")
        if len(pieces) > 1:
            self._write("".join(pieces) + "\x1b8")
        self._last_rows = rows

    def _restore(self):
        if self.active:
            self.active = False
            try:
                # Keep the card board as visible history, restore the full
                # scrolling region and leave the input cursor below the board.
                self._write("\x1b7\x1b[r\x1b8")
            except (OSError, ValueError):
                pass

    def _run(self):
        while not self._stop.wait(FRAME_SECONDS):
            with self.lock:
                try:
                    self._draw()
                except (OSError, ValueError):
                    self._restore()
                    self._stop.set()
                    break

    def event(self, kind, payload=None):
        with self.lock:
            if self.recording_review and self.review is not None:
                self.review.event(kind,payload)
            if not self.active:
                return False
            previous_stage = self.stage
            if self.agent_mode and kind == "agent_state":
                self.agent_phase, state = payload
                self.agent_snapshot = route.agent_snapshot(state)
                if self.agent_phase != "DOCUMENT_RUNNING":
                    self.agent_document = None
            elif self.agent_mode and kind == "document_state":
                _, state = payload
                self.agent_document = route.agent_child_snapshot(state)
            elif kind == "document_state":
                self.document_phase, self.document_snapshot = payload
                self.route_events = (self.route_events + [self.document_phase])[-3:]
            elif kind == "plan":
                cards, done = payload
                self.graph_cards = list(cards)
                if len(cards) > (8 if self.route_mode else 3):
                    self._restore()
                    self._stop.set()
                    return False  # Large jobs keep every card in normal scrollback.
                self.stage = "계획"
                self.cards = {c["id"]: "통합" if c["id"] in done else "대기" for c in cards}
                self.goal = " · ".join(dict.fromkeys(c["goal"] for c in cards))
                self.verification = "대기"
            elif kind == "batch":
                self.stage = "작업"
                for key, status in self.cards.items():
                    if status == "변경안 제출":
                        self.cards[key] = "통합"
                for key in payload or ():
                    self.cards[key] = "작업 중"
            elif kind == "card":
                key, outcome = payload
                self.cards[key] = _STATE.get(outcome, "실행 기록 확인")
            elif kind == "verify":
                self.stage = "검수"
                self.verification = "검사 중"
                for key, status in self.cards.items():
                    if status == "변경안 제출":
                        self.cards[key] = "통합"
            if self.stage != previous_stage:
                self._phase_started = time.monotonic()
            if len(self.cards) > (8 if self.route_mode else 3):
                self._restore()
                self._stop.set()
                return False
            try:
                self._draw()
            except (OSError, ValueError):
                self._restore()
                self._stop.set()
            return self.active

    def finish(self, result):
        with self.lock:
            if self.recording_review and self.review is not None:
                self.review.finish(result)
            if not self.active or not isinstance(result, dict):
                return
            status = result["status"]
            if self.agent_mode:
                self.agent_snapshot = route.agent_snapshot(result)
                self.agent_document = None
            if self.document_mode and result.get("mode") == "REAL_HWPX":
                self.document_snapshot = result
                self.document_phase = ""
            self.final = {"VERIFIED": "검수 통과", "VERIFIED_STRUCTURE": "구조 검수 통과", "PAUSED": "일시 중지",
                          "WAITING_APPROVAL": "승인 대기",
                          "READY_TO_VERIFY": "검수 대기", "BLOCKED": "중단",
                          "FAILED": "검수 실패"}.get(status, "작업 종료")
            if status in {"VERIFIED", "VERIFIED_STRUCTURE"}:
                if result.get("verification"):
                    self.verification = "검수 통과"
                    self.cards = {key: "검수 통과" for key in self.cards}
                else:
                    self.final = "검수 근거 없음"
                    self.verification = "검수 근거 없음"
            elif self.verification == "검사 중":
                self.verification = self.final
            try:
                self._draw()
            except (OSError, ValueError):
                self._restore()
                self._stop.set()

    @contextmanager
    def running(self, command):
        self.recording_review = command in {"start", "resume", "verify", "document", "agent"}
        if self.recording_review:
            self.review = ReviewTimeline(command)
        try:
            with self._live_running(command):
                yield
        finally:
            self.recording_review = False

    @contextmanager
    def _live_running(self, command):
        if command not in {"start", "resume", "verify", "document", "agent"} or not self.eligible(sys.stdout):
            yield
            return
        self.document_mode = command == "document"
        self.agent_mode = command == "agent"
        self.agent_snapshot = None
        self.agent_document = None
        self.agent_phase = ""
        self._stream = sys.stdout
        try:
            size = self._terminal_size()
        except (OSError, ValueError):
            yield
            return
        if size.columns < MIN_COLS or size.lines < MIN_ROWS:
            yield
            return
        self._size = size
        self.route_mode = size.columns >= route.WIDE_COLS and size.lines >= route.ROUTE_MIN_ROWS
        self.graph_cards = []
        self.document_snapshot = None
        self.document_phase = ""
        self.route_events = []
        self._stop.clear()
        self.stage = "계획" if command in {"start", "document"} else "요청"
        self.tick = 0
        self._phase_started = time.monotonic()
        self._last_rows = ()
        self.cards = {}
        self.goal = ""
        self.verification = "대기"
        self.final = None
        try:
            try:
                with self.lock:
                    self.active = True
                    panel_rows = route.AGENT_ROWS if self.agent_mode else route.ROUTE_ROWS if self.route_mode else PANEL_ROWS
                    # Advance the old screen into ordinary scrollback, then
                    # place the live work board together above the input region.
                    self._write("\n" * size.lines + f"\x1b[{panel_rows+1};{size.lines}r"
                                f"\x1b[{panel_rows+1};1H")
                    self._draw()
                thread = threading.Thread(target=self._run, name="blusil-loading", daemon=True)
                thread.start()
                self._thread = thread
            except (OSError, ValueError, RuntimeError):
                with self.lock:
                    self._restore()
            yield
        finally:
            self._stop.set()
            if self._thread is not None:
                self._thread.join()
                self._thread = None
            with self.lock:
                self._restore()
