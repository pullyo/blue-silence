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

from .process_lifecycle import TerminationUnverified, terminate_group, wait_leader


BACKEND = 'rust-stdio-v1'
_RELEASE = Path(__file__).resolve().parents[1] / 'native/blusil-core/target/release/blusil-core'
_MAX_FRAME = 2048
_IO_SECONDS = 2
_CANCEL_DRAIN_SECONDS = 1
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


def run_batch(tickets, callback, *, cancel=None):
    """Shared bounded callback lifecycle for native tickets and fallback."""
    if not tickets:
        return {}
    pool = ThreadPoolExecutor(max_workers=len(tickets))
    calls = {}
    try:
        for ticket in tickets:
            calls[ticket] = pool.submit(callback, ticket.index)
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
        try:
            if cancel is not None:
                cancel()
        except Exception:
            exc.add_note('CODEX_SCHEDULER_CANCEL_ERROR')
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        # Future cancellation cannot interrupt a running Python callback.
        # Drain boundedly and reject all post-cancellation success values.
        deadline = time.monotonic() + _CANCEL_DRAIN_SECONDS
        while any(not future.done() for future in calls.values()):
            if time.monotonic() >= deadline:
                exc.add_note('CODEX_SCHEDULER_TERMINATION_UNVERIFIED')
                if isinstance(exc, WorkerBatchError):
                    exc.args = ('CODEX_SCHEDULER_TERMINATION_UNVERIFIED',)
                break
            time.sleep(0.01)
        raise
    pool.shutdown()
    return results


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
        dependents = [[] for _ in self.graph]
        for index, deps in enumerate(self.graph):
            for dependency in deps:
                dependents[dependency].append(index)
        self._dependents = tuple(tuple(row) for row in dependents)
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
                                          stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True)
        except OSError as exc:
            raise SchedulerError('CODEX_SCHEDULER_UNAVAILABLE') from exc
        self._clean_stop = False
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
        except TerminationUnverified as exc:
            raise SchedulerError('CODEX_SCHEDULER_TERMINATION_UNVERIFIED') from exc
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
        wait_leader(self.child, deadline=deadline)
        self._clean_stop = True

    def _dispose(self):
        try:
            result = terminate_group(self.child, normal=self._clean_stop)
            if self._clean_stop and result.returncode != 0:
                raise _invalid()
        except TerminationUnverified as exc:
            raise SchedulerError('CODEX_SCHEDULER_TERMINATION_UNVERIFIED') from exc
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
        try:
            return self._next_verified()
        except BaseException:
            # The native peer may already have issued tickets; unknown
            # protocol state cannot be retried or acknowledged.
            self.aborted = True
            raise

    def _next_verified(self):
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

        terminal = self._snapshot()
        if any(state not in ('S', 'F', 'B') for state in terminal):
            raise _invalid()
        if reply != ('END ' + ' '.join(terminal)).encode('ascii'):
            raise _invalid()
        return [], terminal

    def _snapshot(self):
        """Independently derive status solely from acknowledged tickets."""
        states = dict(self.terminal)
        running = {ticket.index: f'R{ticket.attempt}' for ticket in self.running}
        states.update(running)
        blocked = [index for index, state in states.items() if state in ('F', 'B')]
        while blocked:
            parent = blocked.pop()
            for index in self._dependents[parent]:
                if index not in states:
                    states[index] = 'B'
                    blocked.append(index)
        return tuple(states.get(index, 'P2' if index in self.retried else 'P1')
                     for index in range(len(self.graph)))

    def status(self):
        """Read-only exact native progress; never dispatch or acknowledge work.

        P1/P2 are pending (not necessarily eligible); R1/R2 are running
        attempts, S/F/B are terminal success/failure/blocked. A false or
        unsupported response aborts the session rather than trusting it.
        """
        if self.aborted:
            raise _invalid()
        expected = self._snapshot()
        try:
            if self._exchange('STATUS') != ('STATUS ' + ' '.join(expected)).encode('ascii'):
                raise _invalid()
        except BaseException:
            self.aborted = True
            raise
        return expected

    def run_ready(self, callback, *, cancel=None):
        tickets, _ = self._next()
        if not tickets:
            return {}
        try:
            return run_batch(tickets, callback, cancel=cancel)
        except BaseException:
            self.aborted = True
            raise

    def complete(self, ticket, outcome):
        if self.aborted:
            raise _invalid()
        try:
            if ticket not in self.running or outcome not in ('S', 'F', 'R'):
                raise _invalid()
            self._expect(f'DONE {ticket.index}:{ticket.attempt} {outcome}', b'OK')
            self.running.remove(ticket)
            if outcome == 'R' and ticket.attempt == 1:
                self.retried.add(ticket.index)
            else:
                self.terminal[ticket.index] = 'F' if outcome == 'R' else outcome
        except BaseException:
            # A lost/malformed ACK leaves the peer's completion uncertain.
            # Keep our last confirmed facts and fence further dispatch.
            self.aborted = True
            raise

    def finish(self):
        if self.aborted:
            raise _invalid()
        try:
            # NEXT can grant a new ticket. Only use it to attest terminal
            # state after the independent snapshot says no task remains.
            if any(state not in ('S', 'F', 'B') for state in self._snapshot()):
                raise _invalid()
            _, terminal = self._next()
            if terminal is None:
                raise _invalid()
            return terminal
        except BaseException:
            self.aborted = True
            raise
