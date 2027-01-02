"""Bounded stdio bridge for exact structural checks, not execution authority."""
import os
from pathlib import Path
import selectors
import stat
import struct
import subprocess
import time

BACKEND = "rust-evidence-stdio-v1"
_RELEASE = Path(__file__).resolve().parents[1] / "native/blusil-core/target/release/blusil-evidence"
_MAGIC = b"BEV1"
_MAX = 4 * 1024 * 1024
_TIMEOUT = 2
_RECEIPT_ERROR = "verification receipt is incomplete or does not match snapshot"


class EvidenceError(ValueError):
    """A requested native artifact or protocol is unavailable; never fall back."""


def enabled():
    mode = os.environ.get("BLUSIL_NATIVE_EVIDENCE", "0")
    if mode not in ("0", "1"):
        raise EvidenceError("invalid BLUSIL_NATIVE_EVIDENCE option")
    return mode == "1"


def _add_string(frame, value):
    if type(value) is not str:
        raise EvidenceError("invalid native evidence value")
    try:
        raw = value.encode("utf-8")
    except UnicodeError:
        raise EvidenceError("invalid native evidence UTF-8") from None
    if len(raw) > 65536 or len(frame) + 4 + len(raw) > _MAX:
        raise EvidenceError("native evidence frame budget exceeded")
    frame.extend(struct.pack(">I", len(raw)))
    frame.extend(raw)


def _add_list(frame, values):
    if type(values) not in (list, tuple) or len(values) > 4096:
        raise EvidenceError("invalid native evidence list")
    frame.extend(struct.pack(">I", len(values)))
    for value in values:
        _add_string(frame, value)


def _exchange(frame):
    if not isinstance(frame, bytearray) or len(frame) > _MAX:
        raise EvidenceError("native evidence frame budget exceeded")
    try:
        if _RELEASE.resolve(strict=True) != _RELEASE:
            raise EvidenceError("unsafe native evidence path")
        mode = _RELEASE.lstat().st_mode
        if not stat.S_ISREG(mode) or not mode & 0o111:
            raise EvidenceError("unavailable native evidence artifact")
        child = subprocess.Popen([str(_RELEASE)], cwd=_RELEASE.parent, env={},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, bufsize=0)
    except (OSError, RuntimeError):
        raise EvidenceError("unavailable native evidence artifact") from None
    response = bytearray()
    deadline = time.monotonic() + _TIMEOUT
    try:
        assert child.stdin is not None and child.stdout is not None
        os.set_blocking(child.stdin.fileno(), False)
        os.set_blocking(child.stdout.fileno(), False)
        offset = 0
        with selectors.DefaultSelector() as sel:
            sel.register(child.stdin, selectors.EVENT_WRITE)
            sel.register(child.stdout, selectors.EVENT_READ)
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise EvidenceError("native evidence timeout")
                events = sel.select(remaining)
                if not events:
                    raise EvidenceError("native evidence timeout")
                for key, event in events:
                    if event == selectors.EVENT_WRITE:
                        try:
                            offset += os.write(child.stdin.fileno(), memoryview(frame)[offset:])
                        except BlockingIOError:
                            continue
                        if offset == len(frame):
                            sel.unregister(child.stdin)
                            child.stdin.close()
                    else:
                        try:
                            chunk = os.read(child.stdout.fileno(), min(65536, _MAX + 1 - len(response)))
                        except BlockingIOError:
                            continue
                        if not chunk:
                            sel.unregister(child.stdout)
                        else:
                            response.extend(chunk)
                            if len(response) > _MAX:
                                raise EvidenceError("native evidence reply budget exceeded")
        if child.wait(timeout=max(0, deadline - time.monotonic())) != 0:
            raise EvidenceError("native evidence protocol failure")
        return bytes(response)
    except (OSError, subprocess.TimeoutExpired):
        raise EvidenceError("native evidence I/O failure") from None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=_TIMEOUT)
        for stream in (child.stdin, child.stdout):
            if stream is not None and not stream.closed:
                stream.close()


def validate_receipt(report, tree, expected_hash, expected_diff):
    """Exact receipt semantics for ordinary JSON data; Python owns canonical hashes."""
    if (type(report) is not dict or type(report.get("exit_code")) is not int
            or report["exit_code"] not in (0, 1)
            or type(report.get("diff_summary")) is not list
            or type(report.get("failed_paths")) is not list
            or not all(type(report.get(k)) is str for k in ("snapshot_hash", "runner", "verifier", "log"))
            or not isinstance(tree, dict)):
        raise ValueError(_RECEIPT_ERROR)
    frame = bytearray(_MAGIC + b"V")
    try:
        for value in (expected_hash, report["snapshot_hash"], report["runner"], report["verifier"]):
            _add_string(frame, value)
        _add_list(frame, expected_diff)
        _add_list(frame, report["diff_summary"])
        frame.extend(struct.pack(">I", report["exit_code"]))
        _add_string(frame, report["log"])
        _add_list(frame, list(tree))
        _add_list(frame, report["failed_paths"])
    except EvidenceError:
        raise ValueError(_RECEIPT_ERROR) from None
    reply = _exchange(frame)
    if reply == _MAGIC + b"A":
        raise ValueError(_RECEIPT_ERROR)
    if reply != _MAGIC + b"O":
        raise EvidenceError("invalid native evidence reply")


def repair_scope(cards, failed_paths):
    if type(cards) not in (tuple, list) or not 1 <= len(cards) <= 64:
        raise EvidenceError("invalid native evidence cards")
    frame = bytearray(_MAGIC + b"R" + struct.pack(">I", len(cards)))
    try:
        for card in cards:
            _add_string(frame, card["id"])
            _add_list(frame, card["allow_files"])
            _add_list(frame, card["requires"])
        _add_list(frame, failed_paths)
    except (KeyError, TypeError, EvidenceError):
        raise ValueError("AMBIGUOUS_REPAIR_SCOPE") from None
    reply = _exchange(frame)
    if reply == _MAGIC + b"A":
        raise ValueError("AMBIGUOUS_REPAIR_SCOPE")
    if not reply.startswith(_MAGIC + b"R") or len(reply) < 9:
        raise EvidenceError("invalid native evidence reply")
    count = struct.unpack_from(">I", reply, 5)[0]
    if not 1 <= count <= len(cards):
        raise EvidenceError("invalid native repair scope")
    cursor = 9
    ids = []
    try:
        for _ in range(count):
            length = struct.unpack_from(">I", reply, cursor)[0]
            cursor += 4
            if not 1 <= length <= 65536 or cursor + length > len(reply):
                raise EvidenceError("invalid native repair scope")
            ids.append(reply[cursor:cursor+length].decode("utf-8"))
            cursor += length
    except (UnicodeError, struct.error):
        raise EvidenceError("invalid native repair scope") from None
    if cursor != len(reply) or ids != sorted(set(ids)) or not set(ids) <= {c["id"] for c in cards}:
        raise EvidenceError("invalid native repair scope")
    return set(ids)
