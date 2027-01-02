"""Opt-in bounded native supervision of the existing fixed fixture protocol.

The caller trusts the installed repository release artifact, Python executable,
and package root. Neither this transport nor a worktree is an OS sandbox.
"""
import math
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import sys
import time

from .contracts import Budget, Rejected
from .process_lifecycle import TerminationUnverified, terminate_group, wait_leader

_PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
_RELEASE = Path(_PACKAGE_ROOT) / "native/blusil-core/target/release/blusil-supervisor"
_MAX_INPUT = 1024 * 1024
_MAX_FRAME = 32768 + 64
_MAX_STDERR = 65536
_MAX_MS = 3_600_000
_MODES = frozenset(("worker", "verify", "environment"))


def _rejected():
    return Rejected("trusted native fixture supervisor did not return a valid result")


def _budget():
    return Budget("fixture subprocess time budget exceeded")


def decode_receipt(raw):
    if type(raw) is not bytes or len(raw) > _MAX_FRAME:
        raise _rejected()
    if raw == b"V1 TIMEOUT\n":
        raise _budget()
    if raw == b"V1 CRASH\n":
        return 86, b""
    header, sep, payload = raw.partition(b"\n")
    match = re.fullmatch(rb"V1 OK ([01]) ([1-9][0-9]{0,4})", header)
    if not sep or not match or len(payload) != int(match[2]) or len(payload) > 32768:
        raise _rejected()
    return int(match[1]), payload


def _release():
    try:
        info = _RELEASE.lstat()
        if (not _RELEASE.is_absolute() or _RELEASE.resolve(strict=True) != _RELEASE
                or not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111
                or info.st_mode & 0o022):
            raise _rejected()
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, Rejected):
            raise
        raise _rejected() from exc
    return _RELEASE


def supervise(mode, payload, *, cwd, timeout, env):
    """Return a checked transport receipt; no fallback after native selection."""
    if mode not in _MODES:
        raise ValueError("unknown trusted fixture command")
    if type(payload) is not bytes or not 0 < len(payload) <= _MAX_INPUT:
        raise _rejected()
    if type(timeout) not in (int, float) or not 0 < timeout <= _MAX_MS / 1000:
        raise _budget()
    deadline = time.monotonic() + timeout
    if os.name != "posix" or not Path(sys.executable).is_absolute():
        raise _rejected()
    binary = _release()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _budget()
    argv = [str(binary), "V1", sys.executable, _PACKAGE_ROOT, mode,
            str(max(1, math.floor(remaining * 1000)))]
    child = None
    success = False
    try:
        child = subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, bufsize=0)
        frame = bytearray()
        nerr = 0
        sent = 0
        assert child.stdin is not None and child.stdout is not None and child.stderr is not None
        with selectors.DefaultSelector() as poll:
            for stream, event in ((child.stdin, selectors.EVENT_WRITE),
                                  (child.stdout, selectors.EVENT_READ),
                                  (child.stderr, selectors.EVENT_READ)):
                os.set_blocking(stream.fileno(), False)
                poll.register(stream, event)
            while poll.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _budget()
                events = poll.select(remaining)
                if not events:
                    raise _budget()
                for key, _ in events:
                    stream = key.fileobj
                    try:
                        if stream is child.stdin:
                            sent += os.write(stream.fileno(), payload[sent:sent+65536])
                            if sent == len(payload):
                                poll.unregister(stream)
                                stream.close()
                            continue
                        chunk = os.read(stream.fileno(), 8192)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        poll.unregister(stream)
                        stream.close()
                    elif stream is child.stdout:
                        frame.extend(chunk)
                        if len(frame) > _MAX_FRAME:
                            raise _rejected()
                    else:
                        nerr += len(chunk)
                        if nerr > _MAX_STDERR:
                            raise _rejected()
        # Do not reap leader until all pipes close. If cancellation happens
        # before wait, its PID is still reserved, so group kill cannot target
        # some unrelated subsequently created session.
        if nerr:
            raise _rejected()
        receipt = decode_receipt(bytes(frame))
        wait_leader(child, deadline=deadline)
        success = True
        return receipt
    except TerminationUnverified as exc:
        raise Rejected("native fixture group cleanup could not be verified") from exc
    except subprocess.TimeoutExpired as exc:
        raise _budget() from exc
    except OSError as exc:
        raise _rejected() from exc
    finally:
        if child is not None:
            try:
                result = terminate_group(child, normal=success)
                if success and result.returncode != 0:
                    raise _rejected()
            except TerminationUnverified as exc:
                raise Rejected("native fixture group cleanup could not be verified") from exc
            finally:
                for stream in (child.stdin, child.stdout, child.stderr):
                    if stream is not None:
                        stream.close()
