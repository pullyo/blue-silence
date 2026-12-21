"""Single-reader local terminal input; no commands or text are executed here."""
from collections import deque
import os
import select
import termios


NO_INPUT = object()
INCOMPLETE_INPUT = object()
MAX_BOUNDARY_LINES = 32
INCOMPLETE_NOTICE = "<incomplete input; retype after newline>"
BOUNDARY_NOTICE = "<pending input: review before resuming>"


class TerminalInput:
    """One canonical TTY reader shared by idle prompts and batch boundaries."""

    def __init__(self, stream):
        self.fd = None
        self.lines = deque()
        self._discard_fragment = False
        try:
            fd = stream.fileno()
            if os.isatty(fd) and termios.tcgetattr(fd)[3] & termios.ICANON:
                self.fd = fd
        except (AttributeError, OSError, ValueError, termios.error):
            pass

    @property
    def enabled(self):
        return self.fd is not None

    def read_line(self, *, block=True):
        if self.lines:
            return self.lines.popleft()
        if self.fd is None:
            return None
        try:
            if not block and not select.select([self.fd], [], [], 0)[0]:
                return INCOMPLETE_INPUT if self._discard_fragment else NO_INPUT
            # A canonical read normally returns one line; preserve any additional
            # complete lines and never bypass a separate TextIO/readline buffer.
            data = os.read(self.fd, 65536)
        except (OSError, ValueError):
            self.fd = None
            return None
        if not data:
            self.fd = None
            return None
        lines = data.split(b"\n")
        tail = lines.pop()
        for line in lines:
            if self._discard_fragment:
                # A fragment and its untrusted continuation never become a
                # command. Signal review rather than treating a suffix as one.
                self._discard_fragment = False
                self.lines.append(INCOMPLETE_INPUT)
                continue
            if len(line) > 4096:
                self.lines.append(INCOMPLETE_INPUT)
                continue
            try:
                self.lines.append(line.decode("utf-8").strip())
            except UnicodeDecodeError:
                self.lines.append(INCOMPLETE_INPUT)
        if tail:
            self._discard_fragment = True
            self.lines.append(INCOMPLETE_INPUT)
        return self.lines.popleft()


class TerminalPause:
    """Poll a shared canonical TTY only at safe controller boundaries."""

    def __init__(self, stream, *, reader=None, defer=None, on_line=None):
        self.reader = reader if reader is not None else TerminalInput(stream)
        self.defer = defer
        self.on_line = on_line

    @property
    def enabled(self):
        return self.reader.enabled

    def __call__(self):
        if not self.enabled:
            return False
        for _ in range(MAX_BOUNDARY_LINES):
            line = self.reader.read_line(block=False)
            if line is NO_INPUT:
                return False
            if line is None:
                return True
            if line is INCOMPLETE_INPUT:
                if self.on_line is not None:
                    self.on_line(INCOMPLETE_NOTICE)
                return True
            if self.defer is not None and line.startswith("/") and line != "/pause":
                # Ordinary commands remain deferred in FIFO order, but cannot
                # hide an already-queued interruption from this batch boundary.
                self.defer(line)
                continue
            if self.on_line is not None and line:
                self.on_line(line)
            return True
        # An exhausted observation budget is not an empty input queue.
        if self.on_line is not None:
            self.on_line(BOUNDARY_NOTICE)
        return True


# Exact, deliberately small offline vocabulary. Unknown sentences are data,
# not instructions that may change a contract or dispatch a tool.
def natural_intent(text):
    if not isinstance(text, str) or len(text) > 100:
        return None
    text = " ".join(text.strip().rstrip(".!?").split())
    if text in {"멈춰", "멈춰줘", "잠깐 멈춰", "잠깐 멈춰줘", "잠깐만", "중단해줘"}:
        return ("pause", None)
    if text in {"계속해", "계속해줘", "이어서 해줘", "다시 시작해", "재개해줘"}:
        return ("resume", None)
    for label, card in (("화면", "screen"), ("저장", "storage"), ("요약", "summary")):
        if text in {label + " 먼저", label + " 먼저 해줘", label + "부터 해줘"}:
            return ("resume", card)
    return None
