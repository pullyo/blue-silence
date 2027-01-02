"""Bounded lifecycle for trusted POSIX child sessions, not OS isolation.

The leader remains unreaped until the last group signal, avoiding recycled
PID targeting. Quiescence is confirmed for the original process group only;
a process that leaves the group is outside this guarantee.
"""
from dataclasses import dataclass
from contextlib import contextmanager
import os
import select
import signal
import subprocess
import time


class TerminationUnverified(ValueError):
    pass


class Cancelled(ValueError):
    pass


@dataclass(frozen=True)
class Termination:
    pid: int
    process_group: int
    state: str
    returncode: int


def wait_leader(child, *, deadline, cancelled=None):
    """Observe exit without reaping the group leader before cleanup."""
    # Darwin Python 3.11 lacks os.waitid, but a kqueue PROC NOTE_EXIT
    # notification observes both live and already exited unreaped children.
    queue = None
    if not hasattr(os, 'waitid'):
        if not hasattr(select, 'kqueue'):
            raise TerminationUnverified('non-reaping exit observation unavailable')
        queue = select.kqueue()
        registration = select.kevent(child.pid, filter=select.KQ_FILTER_PROC,
                                     flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                     fflags=select.KQ_NOTE_EXIT)
    try:
        while True:
            if os.environ.get("BLUSIL_STOP_FILE") and os.path.exists(os.environ["BLUSIL_STOP_FILE"]):
                raise Cancelled("Studio stop requested")
            if cancelled is not None and cancelled.is_set():
                raise Cancelled('cancelled before accepted completion')
            remaining = deadline - time.monotonic()
            if queue is None:
                exited = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None
                if not exited and remaining > 0:
                    time.sleep(min(0.01, remaining))
            else:
                events = queue.control([registration] if registration else None, 1,
                                       max(0, min(.05, remaining)))
                registration = None
                exited = any(event.fflags & select.KQ_NOTE_EXIT for event in events)
            if exited:
                if cancelled is not None and cancelled.is_set():
                    raise Cancelled('cancelled before accepted completion')
                return
            if remaining <= 0:
                raise subprocess.TimeoutExpired('managed child', 0)
    except OSError as exc:
        raise TerminationUnverified('managed leader exit observation failed') from exc
    finally:
        if queue is not None:
            queue.close()


def terminate_group(child, *, normal=False, grace=0.15, confirm=1.0):
    """Terminate and verify original group, then return a typed result.

    Normal completion means the leader already exited; clean residual group
    members immediately. Aborted sessions first request TERM, then KILL.
    Never send a signal to a group whose leader we have already reaped.
    """
    pgid = child.pid
    if child.returncode is not None:
        raise TerminationUnverified('managed leader was already reaped')
    deadline = time.monotonic() + grace + confirm
    signal_error = None
    try:
        if not normal:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                signal_error = exc
            # Wait for a finite grace period, retaining the leader PID.
            time.sleep(grace)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            # Darwin can report EPERM for an exited-but-unreaped leader.
            # Verify that the group really disappears after the bounded reap.
            signal_error = exc
        try:
            code = child.wait(timeout=max(0, deadline-time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise TerminationUnverified('managed leader did not exit') from exc
        while True:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return Termination(child.pid, pgid, 'normal' if normal else
                                   ('forced' if code == -signal.SIGKILL else 'terminated'), code)
            except PermissionError:
                pass
            if time.monotonic() >= deadline:
                raise TerminationUnverified('managed process group still exists') from signal_error
            time.sleep(0.01)
    except OSError as exc:
        raise TerminationUnverified('managed process group cleanup failed') from exc

@contextmanager
def managed_child(*args, **kwargs):
    """Close streams without Popen.__exit__'s potentially unbounded wait.

    Each caller must run terminate_group exactly once before leaving.
    """
    child = subprocess.Popen(*args, start_new_session=True, **kwargs)
    try:
        yield child
    finally:
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream is not None:
                stream.close()
