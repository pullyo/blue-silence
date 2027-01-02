"""Opt-in, bounded local stdio bridge for pure UTF-8 edge trimming.

The caller sends only already-bounded edge bytes, never paths or commands.
No fallback after explicit selection; native output is checked for maximal
valid prefix/suffix equivalence before any search result or preview is used.
"""
import os
from pathlib import Path
import selectors
import stat
import struct
import subprocess
import time

_RELEASE = Path(__file__).resolve().parents[1] / "native/blusil-core/target/release/blusil-context"
_MAX_ITEMS = 64
_MAX_EDGE = 512
_IO_SECONDS = 2
_MAGIC = b"BCX1"
_RESPONSE = b"BCO1"


def _error():
    return ValueError("NATIVE_CONTEXT_PROTOCOL_ERROR")


def _artifact():
    path = _RELEASE
    try:
        if path.resolve() != path:
            raise ValueError("NATIVE_CONTEXT_UNSAFE_PATH")
        mode = path.lstat().st_mode
    except (OSError, RuntimeError) as exc:
        raise ValueError("NATIVE_CONTEXT_UNAVAILABLE") from exc
    if not stat.S_ISREG(mode) or not mode & 0o111:
        raise ValueError("NATIVE_CONTEXT_UNAVAILABLE")
    return path


def _exchange(payload, cap):
    """Exactly one fixed child, bounded request/output and monotonic I/O deadline."""
    path = _artifact()
    try:
        child = subprocess.Popen([str(path)], cwd=path.parent, env={}, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    except OSError as exc:
        raise ValueError("NATIVE_CONTEXT_UNAVAILABLE") from exc
    deadline = time.monotonic() + _IO_SECONDS
    pending = memoryview(payload)
    response = bytearray()
    try:
        os.set_blocking(child.stdin.fileno(), False)
        os.set_blocking(child.stdout.fileno(), False)
        with selectors.DefaultSelector() as select:
            select.register(child.stdin, selectors.EVENT_WRITE, "write")
            select.register(child.stdout, selectors.EVENT_READ, "read")
            while select.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("NATIVE_CONTEXT_TIMEOUT")
                events = select.select(remaining)
                if not events:
                    raise ValueError("NATIVE_CONTEXT_TIMEOUT")
                for key, _ in events:
                    try:
                        if key.data == "write":
                            pending = pending[os.write(key.fd, pending):]
                            if not pending:
                                select.unregister(key.fileobj)
                                child.stdin.close()
                        else:
                            chunk = os.read(key.fd, min(8192, cap + 1 - len(response)))
                            if not chunk:
                                select.unregister(key.fileobj)
                            else:
                                response.extend(chunk)
                                if len(response) > cap:
                                    raise _error()
                    except BlockingIOError:
                        continue
        if child.wait(timeout=max(0, deadline - time.monotonic())) != 0:
            raise _error()
        return bytes(response)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("NATIVE_CONTEXT_TIMEOUT") from exc
    except OSError as exc:
        raise ValueError("NATIVE_CONTEXT_IO_ERROR") from exc
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=_IO_SECONDS)
        child.stdin.close()
        child.stdout.close()


def _checked_text(mode, data, result):
    # The only permitted removal is an incomplete codepoint at the cut edge.
    # Decode the returned UTF-8 strictly and check maximality without blindly
    # trusting a shorter, forged valid response.
    try:
        text = result.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _error() from exc
    delta = len(data) - len(result)
    if not 0 <= delta <= 3:
        raise _error()
    if mode == 0:
        if not data.startswith(result):
            raise _error()
        if delta:
            tail = data[len(result):]
            try:
                tail.decode("utf-8")
            except UnicodeDecodeError as exc:
                if exc.start != 0 or exc.reason != "unexpected end of data":
                    raise _error() from exc
            else:
                raise _error()
    elif not data.endswith(result) or any(b & 0xc0 != 0x80 for b in data[:delta]):
        raise _error()
    return text


def trim_edges(items):
    """Trim at most 64 bounded UTF-8 prefix/suffix byte edges as one request.

    Each item is (0, prefix_bytes) or (1, suffix_bytes), where the byte edge
    is sliced from a valid Python string. No previous or future content is read.
    """
    if type(items) is not tuple or len(items) > _MAX_ITEMS:
        raise ValueError("NATIVE_CONTEXT_INPUT")
    if not items:
        return ()
    payload = bytearray(_MAGIC + struct.pack(">H", len(items)))
    cap = 6
    for item in items:
        if (type(item) is not tuple or len(item) != 2 or type(item[0]) is not int
                or item[0] not in (0, 1) or type(item[1]) is not bytes or len(item[1]) > _MAX_EDGE):
            raise ValueError("NATIVE_CONTEXT_INPUT")
        mode, data = item
        payload.extend(struct.pack(">BH", mode, len(data)))
        payload.extend(data)
        cap += 2 + len(data)
    response = _exchange(payload, cap)
    if len(response) < 6 or len(response) > cap or response[:6] != _RESPONSE + struct.pack(">H", len(items)):
        raise _error()
    pos = 6
    values = []
    for mode, data in items:
        if len(response) < pos + 2:
            raise _error()
        size = struct.unpack_from(">H", response, pos)[0]
        pos += 2
        if size > len(data) or len(response) < pos + size:
            raise _error()
        values.append(_checked_text(mode, data, response[pos:pos+size]))
        pos += size
    if pos != len(response):
        raise _error()
    return tuple(values)
