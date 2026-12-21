"""Local terminal pause input; no commands or text are executed."""
import os
import select
import termios


class TerminalPause:
    """Poll canonical TTY input only at safe controller boundaries."""

    def __init__(self, stream, *, defer=None, on_line=None):
        self.fd = None
        self.defer = defer
        self.on_line = on_line
        try:
            fd = stream.fileno()
            if os.isatty(fd) and termios.tcgetattr(fd)[3] & termios.ICANON:
                self.fd = fd
        except (AttributeError, OSError, ValueError, termios.error):
            pass

    @property
    def enabled(self):
        return self.fd is not None

    def __call__(self):
        if self.fd is None:
            return False
        try:
            if not select.select([self.fd], [], [], 0)[0]:
                return False
            data = os.read(self.fd, 4096)
        except (OSError, ValueError):
            self.fd = None
            return True  # a channel failure stops at a safe boundary
        if not data:
            self.fd = None
            return True
        line = data.decode("utf-8", errors="replace").strip()
        # Queued console commands remain ordinary console commands. They must
        # not be mistaken for an interruption or disappear into the reader.
        if self.defer is not None and line.startswith("/") and line != "/pause":
            self.defer(line)
            return False
        if self.on_line is not None and line:
            self.on_line(line)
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
