"""Run the local V1 scheduler and dispatch only validated native tickets."""
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import time
from typing import NamedTuple


BACKEND = 'rust-stdio-v1'
_RELEASE = Path(__file__).resolve().parents[1] / 'native/blusil-core/target/release/blusil-core'
_MAX_FRAME = 2048
_IO_SECONDS = 2
_WORKER_SECONDS = 100  # The live Codex worker has its own 90-second deadline.
_TICKET = re.compile(rb'(0|[1-9][0-9]?):([12])')


class SchedulerError(ValueError):
    pass


class WorkerBatchError(SchedulerError):
    """The dispatch aborted; completed results are evidence, not accepted work."""

    def __init__(self, code, results, failed, pending):
        super().__init__(code)
        self.results = results
        self.failed = failed
        self.pending = pending


class Ticket(NamedTuple):
    index: int
    attempt: int


def _invalid():
    return SchedulerError('CODEX_SCHEDULER_PROTOCOL_ERROR')


class NativeScheduler:
    @classmethod
    def local(cls, graph, cap):
        """Use only the repository release artifact. Absence allows fallback."""
        path = _RELEASE
        try:
            if path.resolve() != path:
                raise SchedulerError('CODEX_SCHEDULER_UNSAFE_PATH')
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return None
        except (OSError, RuntimeError) as exc:
            raise SchedulerError('CODEX_SCHEDULER_UNAVAILABLE') from exc
        if not stat.S_ISREG(mode) or not mode & 0o111:
            raise SchedulerError('CODEX_SCHEDULER_UNAVAILABLE')
        return cls(graph, cap)

    def __init__(self, graph, cap):
        if type(cap) is not int or not 1 <= cap <= 8 or not 1 <= len(graph) <= 64:
            raise _invalid()
        for row in graph:
            if (len(row) > 8 or any(type(dep) is not int or not 0 <= dep < len(graph) for dep in row)
                or sorted(set(row)) != list(row)):
                raise _invalid()
        self.graph = tuple(tuple(row) for row in graph)
        self.cap = cap
        self.running = set()
        self.retried = set()
        self.terminal = {}
        self.aborted = False

    def __enter__(self):
        path = _RELEASE
        try:
            self.child = subprocess.Popen([str(path)], cwd=path.parent, env={},
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, bufsize=0)
        except OSError as exc:
            raise SchedulerError('CODEX_SCHEDULER_UNAVAILABLE') from exc
        try:
            assert self.child.stdin is not None and self.child.stdout is not None
            self.stdin = self.child.stdin
            self.stdout = self.child.stdout
            os.set_blocking(self.stdin.fileno(), False)
            os.set_blocking(self.stdout.fileno(), False)
            rows = ' '.join(','.join(map(str, row)) or '-' for row in self.graph)
            self._expect(f'INIT {self.cap} {rows}', b'OK')
        except BaseException:
            self._dispose()
            raise
        return self

    def __exit__(self, error_type, *_):
        try:
            if error_type is None:
                if self.aborted:
                    raise _invalid()
                self._expect('STOP', b'BYE')
                self._check_shutdown()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SchedulerError('CODEX_SCHEDULER_SHUTDOWN_ERROR') from exc
        finally:
            self._dispose()

    def _check_shutdown(self):
        # Require both EOF (no bytes after BYE) and a clean exit within one
        # bounded window. A ready nonblocking pipe can still race with read.
        deadline = time.monotonic() + _IO_SECONDS
        with selectors.DefaultSelector() as selection:
            selection.register(self.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selection.select(remaining):
                    raise subprocess.TimeoutExpired('scheduler STOP', _IO_SECONDS)
                try:
                    extra = os.read(self.stdout.fileno(), 1)
                except BlockingIOError:
                    continue
                if extra:
                    raise _invalid()
                break
        if self.child.wait(timeout=max(0, deadline - time.monotonic())) != 0:
            raise _invalid()

    def _dispose(self):
        try:
            if self.child.poll() is None:
                self.child.kill()
                self.child.wait(timeout=_IO_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SchedulerError('CODEX_SCHEDULER_SHUTDOWN_ERROR') from exc
        finally:
            if self.child.stdin is not None:
                self.child.stdin.close()
            if self.child.stdout is not None:
                self.child.stdout.close()

    def _exchange(self, command):
        pending = f'V1 {command}\n'.encode('ascii')
        if len(pending) > _MAX_FRAME:
            raise _invalid()
        response = bytearray()
        deadline = time.monotonic() + _IO_SECONDS

        def ready(selection):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selection.select(remaining):
                raise SchedulerError('CODEX_SCHEDULER_TIMEOUT')

        try:
            with selectors.DefaultSelector() as selection:
                selection.register(self.stdin, selectors.EVENT_WRITE)
                while pending:
                    ready(selection)
                    pending = pending[os.write(self.stdin.fileno(), pending):]
                selection.unregister(self.stdin)
                selection.register(self.stdout, selectors.EVENT_READ)
                while len(response) < _MAX_FRAME:
                    ready(selection)
                    chunk = os.read(self.stdout.fileno(), _MAX_FRAME - len(response))
                    if not chunk:
                        raise _invalid()
                    response.extend(chunk)
                    if b'\n' in chunk:
                        if response.startswith(b'V1 ') and response.count(b'\n') == 1 and response.endswith(b'\n'):
                            return bytes(response[3:-1])
                        raise _invalid()
        except OSError as exc:
            raise SchedulerError('CODEX_SCHEDULER_IO_ERROR') from exc
        raise _invalid()

    def _expect(self, command, expected):
        if self._exchange(command) != expected:
            raise _invalid()

    def _next(self):
        if self.aborted:
            raise _invalid()
        reply = self._exchange('NEXT')
        # Derive the allowed reply from previously acknowledged facts. Only
        # the tickets returned by the child can enter the callback executor.
        active = {ticket.index for ticket in self.running}
        eligible = [Ticket(index, 2 if index in self.retried else 1)
                    for index, deps in enumerate(self.graph)
                    if index not in self.terminal and index not in active
                    and all(self.terminal.get(dep) == 'S' for dep in deps)]
        expected = eligible[:self.cap - len(active)]
        if expected:
            fields = reply.split(b' ')
            matches = [_TICKET.fullmatch(field) for field in fields[1:]]
            tickets = [Ticket(int(match[1]), int(match[2])) for match in matches if match is not None]
            if fields[0] != b'RUN' or len(tickets) != len(matches) or tickets != expected:
                raise _invalid()
            self.running.update(tickets)
            return tickets, None
        if active:
            if reply != b'WAIT':
                raise _invalid()
            return [], None

        states = dict(self.terminal)
        for _ in self.graph:
            for index, deps in enumerate(self.graph):
                if index not in states and any(states.get(dep) in ('F', 'B') for dep in deps):
                    states[index] = 'B'
        if len(states) != len(self.graph):
            raise _invalid()
        terminal = tuple(states[index] for index in range(len(self.graph)))
        if reply != ('END ' + ' '.join(terminal)).encode('ascii'):
            raise _invalid()
        return [], terminal

    def run_ready(self, callback, *, cancel=None):
        tickets, _ = self._next()
        if not tickets:
            return {}
        pool = ThreadPoolExecutor(max_workers=len(tickets))
        try:
            calls = {ticket: pool.submit(callback, ticket.index) for ticket in tickets}
            done, pending = wait(calls.values(), timeout=_WORKER_SECONDS, return_when=FIRST_EXCEPTION)
            results, failed = {}, {}
            for ticket, future in calls.items():
                if future in done:
                    try:
                        results[ticket] = future.result()
                    except Exception as exc:
                        failed[ticket] = exc
            if failed or pending:
                code = ('CODEX_SCHEDULER_WORKER_ERROR' if failed
                        else 'CODEX_SCHEDULER_WORKER_TIMEOUT')
                incomplete = tuple(ticket for ticket, future in calls.items() if future in pending)
                raise WorkerBatchError(code, results, failed, incomplete)
        except BaseException as exc:
            # Never dispatch again after a fatal batch. Only the caller can
            # validate a result/receipt; do not acknowledge successes here.
            self.aborted = True
            try:
                if cancel is not None:
                    cancel()
            except Exception:
                exc.add_note('CODEX_SCHEDULER_CANCEL_ERROR')
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown()
        return results

    def complete(self, ticket, outcome):
        if self.aborted or ticket not in self.running or outcome not in ('S', 'F', 'R'):
            raise _invalid()
        self._expect(f'DONE {ticket.index}:{ticket.attempt} {outcome}', b'OK')
        self.running.remove(ticket)
        if outcome == 'R' and ticket.attempt == 1:
            self.retried.add(ticket.index)
        else:
            self.terminal[ticket.index] = 'F' if outcome == 'R' else outcome

    def finish(self):
        _, terminal = self._next()
        if terminal is None:
            raise _invalid()
        return terminal
