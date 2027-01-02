"""Exact, bounded lexical scoring bridge for the optional bundled Rust binary."""
import copy
import os
from pathlib import Path
import selectors
import stat
import struct
import subprocess
import time
import threading

_RELEASE = Path(__file__).resolve().parents[1] / 'native/blusil-core/target/release/blusil-index'
_MAX_FRAME = 96 * 1024 * 1024
_MAX_FILES = 3072
_MAX_TEXT = 4 * 1024 * 1024
_MAX_NAME = 2048
_TIMEOUT = 10


def _error(code):
    return ValueError('NATIVE_INDEX_' + code)


def _frame(project, tokens, identifiers, *, prepared=False):
    if not 0 <= len(project.files) <= _MAX_FILES:
        raise _error('LIMIT')
    data = bytearray(b'BSI2' if prepared else b'BSI1')

    def number(value):
        data.extend(struct.pack('<I', value))

    def text(value, limit, empty=False):
        raw = value.encode('utf-8')
        if len(raw) > limit or not (raw or empty) or len(data) + len(raw) + 4 > _MAX_FRAME:
            raise _error('LIMIT')
        number(len(raw))
        data.extend(raw)

    def values(items, limit):
        if len(items) > limit:
            raise _error('LIMIT')
        number(len(items))
        for item in items:
            text(item, _MAX_NAME)

    if not prepared:
        values(tokens, 12)
        values(identifiers, 12)
    number(len(project.files))
    for path, raw in project.files.items():
        text(path.casefold(), _MAX_NAME)
        number(int(path.endswith('.py')))
        text(raw.decode('utf-8').casefold(), _MAX_TEXT, empty=True)
        values(tuple(s['name'].casefold() for s in project.symbols[path]), 64)
    if len(data) > _MAX_FRAME:
        raise _error('LIMIT')
    return data


def _parse(output, paths, n_tokens, n_ids):
    max_score = n_tokens * 36 + n_ids * 120 + (15 if n_ids else 0)
    if len(output) < 8 or output[:4] != b'BSI1':
        raise _error('PROTOCOL')
    count, = struct.unpack_from('<I', output, 4)
    if count > len(paths) or len(output) != 8 + count * 8:
        raise _error('PROTOCOL')
    result = []
    previous = -1
    for at in range(8, len(output), 8):
        index, score = struct.unpack_from('<II', output, at)
        if not previous < index < len(paths) or not 0 < score <= max_score:
            raise _error('PROTOCOL')
        previous = index
        result.append((-score, paths[index]))
    return result


def _start(*args):
    path = _RELEASE
    try:
        if path.resolve(strict=True) != path:
            raise _error('UNSAFE_PATH')
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or not mode & 0o111:
            raise _error('UNAVAILABLE')
        child = subprocess.Popen([str(path), *args], cwd=path.parent, env={},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, bufsize=0)
    except (OSError, RuntimeError) as exc:
        raise _error('UNAVAILABLE') from exc
    return child


def _run(data, count):
    child = _start()
    try:
        assert child.stdin is not None and child.stdout is not None
        stdin = child.stdin.fileno()
        stdout = child.stdout.fileno()
        os.set_blocking(stdin, False)
        os.set_blocking(stdout, False)
        deadline = time.monotonic() + _TIMEOUT
        bound = 8 + count * 8
        pos = 0
        output = bytearray()
        with selectors.DefaultSelector() as poll:
            poll.register(stdin, selectors.EVENT_WRITE)
            poll.register(stdout, selectors.EVENT_READ)
            while poll.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _error('TIMEOUT')
                events = poll.select(remaining)
                if not events:
                    raise _error('TIMEOUT')
                for key, _ in events:
                    if key.fd == stdin:
                        try:
                            pos += os.write(stdin, memoryview(data)[pos:pos + 65536])
                        except BlockingIOError:
                            continue
                        if pos == len(data):
                            poll.unregister(stdin)
                            child.stdin.close()
                    else:
                        try:
                            chunk = os.read(stdout, min(65536, bound + 1 - len(output)))
                        except BlockingIOError:
                            continue
                        if not chunk:
                            poll.unregister(stdout)
                        else:
                            output.extend(chunk)
                            if len(output) > bound:
                                raise _error('PROTOCOL')
        if pos != len(data) or child.wait(timeout=max(0, deadline-time.monotonic())) != 0:
            raise _error('PROTOCOL')
        return bytes(output)
    except subprocess.TimeoutExpired as exc:
        raise _error('TIMEOUT') from exc
    except OSError as exc:
        raise _error('IO') from exc
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        child.stdin.close()
        child.stdout.close()


def rank(project, tokens, identifiers):
    """Return native scores for this immutable host-approved project snapshot."""
    data = _frame(project, tokens, identifiers)
    return _parse(_run(data, len(project.files)), tuple(project.files), len(tokens), len(identifiers))


def _query_frame(tokens, identifiers):
    data = bytearray(b'BSQ2')
    for values in (tokens, identifiers):
        if len(values) > 12:
            raise _error('LIMIT')
        data.extend(struct.pack('<I', len(values)))
        for value in values:
            raw = value.encode('utf-8')
            if not 0 < len(raw) <= _MAX_NAME:
                raise _error('LIMIT')
            data.extend(struct.pack('<I', len(raw)))
            data.extend(raw)
    if len(data) > 65536:
        raise _error('LIMIT')
    return data


class SearchSession:
    """Explicit single-thread session for exactly one admitted Project snapshot.

    Source state is copied by reference to immutable bytes (containers copied);
    nested symbol metadata is copied. The original object and order must match
    on every query. Like ordinary search, this searches the admitted snapshot,
    not the live working tree. Load a fresh Project for changed files.
    """
    def __init__(self, project):
        self._project = project
        self._child = None
        self._closed = False
        self._invalid = False
        self._queries = 0

    def __enter__(self):
        if self._child is not None or self._closed:
            raise _error('SESSION_CLOSED')
        p = self._project
        self._thread = threading.get_ident()
        self._files = dict(p.files)
        self._paths = tuple(p.files)
        self._symbols = copy.deepcopy(p.symbols)
        self._links = copy.deepcopy(p.links)
        self._coverage = copy.deepcopy(p.coverage)
        self._seal = (p.root, p.snapshot_sha256, p.executable_paths)
        self._support = dict(p.support_files)
        data = _frame(p, (), (), prepared=True)
        self._check(p)
        self._child = _start('--session')
        try:
            assert self._child.stdin is not None and self._child.stdout is not None
            self._stdin = self._child.stdin.fileno()
            self._stdout = self._child.stdout.fileno()
            os.set_blocking(self._stdin, False)
            os.set_blocking(self._stdout, False)
            if self._exchange(data, 4) != b'BSA2':
                raise _error('PROTOCOL')
            return self
        except BaseException:
            self._close(kill=True)
            raise

    def _check(self, project):
        if self._closed or self._invalid:
            raise _error('SESSION_CLOSED')
        if threading.get_ident() != self._thread:
            raise _error('SESSION_THREAD')
        if (project is not self._project or tuple(project.files) != self._paths
                or project.files != self._files or project.symbols != self._symbols
                or project.links != self._links or project.coverage != self._coverage
                or project.support_files != self._support
                or (project.root, project.snapshot_sha256, project.executable_paths) != self._seal):
            self._invalid = True
            raise _error('STALE_SNAPSHOT')

    def _exchange(self, body, bound):
        """One length-prefixed request/response, exact read and bounded deadline."""
        deadline = time.monotonic() + _TIMEOUT
        header = struct.pack('<I', len(body))
        segments = (memoryview(header), memoryview(body))
        segment = pos = 0
        output = bytearray()
        expected = None
        try:
            with selectors.DefaultSelector() as poll:
                poll.register(self._stdin, selectors.EVENT_WRITE)
                poll.register(self._stdout, selectors.EVENT_READ)
                while poll.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _error('TIMEOUT')
                    events = poll.select(remaining)
                    if not events:
                        raise _error('TIMEOUT')
                    for key, _ in events:
                        if key.fd == self._stdin:
                            try:
                                pos += os.write(self._stdin, segments[segment][pos:pos+65536])
                            except BlockingIOError:
                                continue
                            if pos == len(segments[segment]):
                                segment += 1
                                pos = 0
                                if segment == len(segments):
                                    poll.unregister(self._stdin)
                        else:
                            try:
                                chunk = os.read(self._stdout, 65536)
                            except BlockingIOError:
                                continue
                            if not chunk:
                                raise _error('PROTOCOL')
                            output.extend(chunk)
                            if expected is None and len(output) >= 4:
                                expected, = struct.unpack_from('<I', output)
                                if not 0 < expected <= bound:
                                    raise _error('PROTOCOL')
                            if len(output) > bound+4:
                                raise _error('PROTOCOL')
                            if expected is not None and len(output) >= expected+4:
                                if len(output) != expected+4 or segment != len(segments):
                                    raise _error('PROTOCOL')
                                poll.unregister(self._stdout)
                if expected is None or len(output) != expected+4:
                    raise _error('PROTOCOL')
            return bytes(output[4:])
        except OSError as exc:
            raise _error('IO') from exc

    def rank(self, project, tokens, identifiers):
        if self._child is None:
            raise _error('SESSION_NOT_STARTED')
        self._check(project)
        if self._queries >= 4096:
            raise _error('LIMIT')
        self._queries += 1
        try:
            body = _query_frame(tokens, identifiers)
            response = self._exchange(body, 8 + len(self._paths)*8)
            self._check(project)
            return _parse(response, self._paths, len(tokens), len(identifiers))
        except BaseException:
            self._close(kill=True)
            raise

    def _close(self, *, kill):
        self._closed = True
        child = self._child
        if child is None:
            return
        deadline = time.monotonic() + 2
        try:
            child.stdin.close()
            if kill and child.poll() is None:
                child.kill()
            if not kill:
                # A normal close requires clean EOF, not merely exit status.
                with selectors.DefaultSelector() as poll:
                    poll.register(self._stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline-time.monotonic()
                        if remaining <= 0 or not poll.select(remaining):
                            raise _error('TIMEOUT')
                        try:
                            extra = os.read(self._stdout, 1)
                        except BlockingIOError:
                            continue
                        if extra:
                            raise _error('PROTOCOL')
                        break
            code = child.wait(timeout=max(0, deadline-time.monotonic()))
            if not kill and code != 0:
                raise _error('PROTOCOL')
        except subprocess.TimeoutExpired as exc:
            raise _error('TIMEOUT') from exc
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            child.stdout.close()

    def __exit__(self, exc_type, *_):
        if not self._closed:
            self._close(kill=exc_type is not None)
