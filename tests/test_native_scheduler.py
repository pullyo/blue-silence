"""Native tests run against the release executable built as documented."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import patch


BINARY = Path(__file__).resolve().parents[1] / 'native/blusil-core/target/release/blusil-core'
requires_native = unittest.skipUnless(BINARY.is_file(), 'build the native release executable first')


@requires_native
class NativeProtocolTests(unittest.TestCase):
    def exchange(self, requests, responses, code=0):
        process = subprocess.run([BINARY], input=requests, capture_output=True, timeout=5, env={})
        self.assertEqual(process.returncode, code, process.stderr)
        self.assertEqual(process.stdout, responses)

    def test_dag_order_capacity_and_terminal_states(self):
        self.exchange(
            b'V1 INIT 2 - - 0 0,1 2,3\nV1 NEXT\nV1 NEXT\nV1 DONE 0:1 S\nV1 NEXT\n'
            b'V1 DONE 1:1 F\nV1 NEXT\nV1 DONE 2:1 S\nV1 NEXT\nV1 STOP\n',
            b'V1 OK\nV1 RUN 0:1 1:1\nV1 WAIT\nV1 OK\nV1 RUN 2:1\n'
            b'V1 OK\nV1 WAIT\nV1 OK\nV1 END S F S B B\nV1 BYE\n',
        )

    def test_other_capacities_and_forward_dependency(self):
        self.exchange(b'V1 INIT 1 1 -\nV1 NEXT\nV1 DONE 1:1 S\nV1 NEXT\nV1 STOP\n',
                      b'V1 OK\nV1 RUN 1:1\nV1 OK\nV1 RUN 0:1\nV1 BYE\n')
        self.exchange(b'V1 INIT 8 - - - - - - - - -\nV1 NEXT\nV1 NEXT\nV1 STOP\n',
                      b'V1 OK\nV1 RUN 0:1 1:1 2:1 3:1 4:1 5:1 6:1 7:1\nV1 WAIT\nV1 BYE\n')

    def test_retry_is_explicit_once_and_failure_blocks_dependents(self):
        self.exchange(
            b'V1 INIT 1 - 0 -\nV1 NEXT\nV1 DONE 0:1 R\nV1 NEXT\nV1 DONE 0:2 R\n'
            b'V1 NEXT\nV1 DONE 2:1 F\nV1 NEXT\nV1 STOP\n',
            b'V1 OK\nV1 RUN 0:1\nV1 OK\nV1 RUN 0:2\nV1 OK\n'
            b'V1 RUN 2:1\nV1 OK\nV1 END F B F\nV1 BYE\n',
        )

    def test_reject_invalid_graph_and_frames(self):
        for frame in (b'V1 INIT 1 1 0\n', b'V1 INIT 2 1\n', b'V1 INIT 1 0\n',
                      b'V1 INIT 1 - 0,0\n', b'V1 INIT 1 - - 1,0\n', b'V1 INIT 9 -\n',
                      b'V1 INIT 0 -\n', b'V1 INIT 1' + b' -' * 65 + b'\n',
                      b'V2 INIT 1 -\n', b'V1 INIT 01 -\n', b'V1 INIT 1 -\r\n',
                      b'V1 INIT 1 \xff\n', b'V1  INIT 1 -\n', b'V1 INIT 1 - \n',
                      b'V1 INIT 1 -', b'V1 NEXT\n', b'X' * 2048 + b'\n'):
            with self.subTest(frame=frame[:80]):
                self.exchange(frame, b'V1 ERROR\n', 2)

    def test_reject_repeated_stale_or_undispatched_completions(self):
        start = b'V1 INIT 2 - 0\nV1 NEXT\n'
        ready = b'V1 OK\nV1 RUN 0:1\n'
        self.exchange(start + b'V1 NEXT\n', ready + b'V1 WAIT\nV1 ERROR\n', 2)
        for ticket in (b'1:1', b'0:2', b'2:1', b'00:1'):
            self.exchange(start + b'V1 DONE ' + ticket + b' S\n', ready + b'V1 ERROR\n', 2)
        self.exchange(start + b'V1 DONE 0:1 S\nV1 DONE 0:1 S\n', ready + b'V1 OK\nV1 ERROR\n', 2)
        self.exchange(start + b'V1 DONE 0:1 R\nV1 NEXT\nV1 DONE 0:1 S\n',
                      ready + b'V1 OK\nV1 RUN 0:2\nV1 ERROR\n', 2)

    def test_request_budget(self):
        self.exchange(b'V1 INIT 1 -\nV1 NEXT\n' + b'V1 NEXT\n' * 510,
                      b'V1 OK\nV1 RUN 0:1\n' + b'V1 WAIT\n' * 509 + b'V1 ERROR\n', 2)


@requires_native
class NativeAdapterTests(unittest.TestCase):
    def test_callback_dispatch_follows_dag_and_retries(self):
        from ownerchef.native_scheduler import NativeScheduler, Ticket

        together = Barrier(2)
        first_finished = [Event(), Event()]

        def callback(index):
            if index < 2:
                together.wait(timeout=3)
                first_finished[index].set()
            else:
                self.assertTrue(all(event.is_set() for event in first_finished))
            return index * 10

        with NativeScheduler.local(((), (), (0, 1), (2,)), 2) as scheduler:
            self.assertEqual(scheduler.run_ready(callback), {Ticket(0, 1): 0, Ticket(1, 1): 10})
            scheduler.complete(Ticket(0, 1), 'S')
            self.assertEqual(scheduler.run_ready(callback), {})
            scheduler.complete(Ticket(1, 1), 'S')
            self.assertEqual(scheduler.run_ready(callback), {Ticket(2, 1): 20})
            scheduler.complete(Ticket(2, 1), 'R')
            self.assertEqual(scheduler.run_ready(callback), {Ticket(2, 2): 20})
            scheduler.complete(Ticket(2, 2), 'F')
            self.assertEqual(scheduler.finish(), ('S', 'S', 'F', 'B'))

    def test_worker_exception_preserves_other_completed_result(self):
        from concurrent.futures import ALL_COMPLETED, wait
        from ownerchef import native_scheduler as native

        cancelled = Event()

        def callback(index):
            if index == 0:
                raise RuntimeError('worker failed')
            return 'completed proposal'

        # Make both outcomes available when FIRST_EXCEPTION is inspected.
        def completed(calls, *, timeout, return_when):
            return wait(calls, timeout=timeout, return_when=ALL_COMPLETED)

        scheduler = native.NativeScheduler.local(((), ()), 2)
        with patch.object(native, 'wait', completed):
            with self.assertRaisesRegex(native.SchedulerError, 'WORKER_ERROR') as caught, scheduler:
                scheduler.run_ready(callback, cancel=cancelled.set)
        self.assertEqual(caught.exception.results, {native.Ticket(1, 1): 'completed proposal'})
        self.assertIsInstance(caught.exception.failed[native.Ticket(0, 1)], RuntimeError)
        self.assertEqual(caught.exception.pending, ())
        self.assertTrue(cancelled.is_set())
        self.assertIsNotNone(scheduler.child.poll())

    def test_worker_exception_cancels_pending_ticket_and_keeps_failure(self):
        from ownerchef import native_scheduler as native

        started = Event()
        cancelled = Event()
        exited = Event()

        def callback(index):
            if index == 0:
                self.assertTrue(started.wait(3))
                raise RuntimeError('worker failed')
            started.set()
            cancelled.wait(3)
            exited.set()

        scheduler = native.NativeScheduler.local(((), ()), 2)
        with self.assertRaisesRegex(native.SchedulerError, 'WORKER_ERROR') as caught, scheduler:
            scheduler.run_ready(callback, cancel=cancelled.set)
        self.assertFalse(caught.exception.results)
        self.assertEqual(caught.exception.pending, (native.Ticket(1, 1),))
        self.assertTrue(cancelled.is_set())
        self.assertTrue(exited.wait(3))
        self.assertIsNotNone(scheduler.child.poll())

    def test_cancel_error_does_not_replace_batch_failure(self):
        from ownerchef import native_scheduler as native

        def callback(_):
            raise RuntimeError('worker failed')

        def cancel():
            raise OSError('cancel failed')

        scheduler = native.NativeScheduler.local(((),), 1)
        with self.assertRaisesRegex(native.SchedulerError, 'WORKER_ERROR') as caught, scheduler:
            scheduler.run_ready(callback, cancel=cancel)
        self.assertIsInstance(caught.exception.failed[native.Ticket(0, 1)], RuntimeError)
        self.assertIn('CODEX_SCHEDULER_CANCEL_ERROR', caught.exception.__notes__)
        self.assertIsNotNone(scheduler.child.poll())

    def test_aborted_batch_cannot_dispatch_or_acknowledge_success(self):
        from ownerchef import native_scheduler as native

        def callback(_):
            raise RuntimeError('worker failed')

        scheduler = native.NativeScheduler.local(((),), 1)
        with self.assertRaisesRegex(native.SchedulerError, 'PROTOCOL_ERROR'), scheduler:
            with self.assertRaisesRegex(native.SchedulerError, 'WORKER_ERROR'):
                scheduler.run_ready(callback)
            with self.assertRaisesRegex(native.SchedulerError, 'PROTOCOL_ERROR'):
                scheduler.complete(native.Ticket(0, 1), 'S')
            with self.assertRaisesRegex(native.SchedulerError, 'PROTOCOL_ERROR'):
                scheduler.run_ready(lambda _: self.fail('aborted scheduler dispatched again'))
        self.assertIsNotNone(scheduler.child.poll())

    def test_worker_timeout_cancels_and_reaps_native_process(self):
        from ownerchef import native_scheduler as native

        cancelled = Event()
        exited = Event()

        def callback(_):
            cancelled.wait(3)
            exited.set()

        scheduler = native.NativeScheduler.local(((),), 1)
        with patch.object(native, '_WORKER_SECONDS', 0.05):
            with self.assertRaisesRegex(native.SchedulerError, 'WORKER_TIMEOUT'), scheduler:
                scheduler.run_ready(callback, cancel=cancelled.set)
        self.assertTrue(cancelled.is_set())
        self.assertTrue(exited.wait(3))
        self.assertIsNotNone(scheduler.child.poll())


class NativeAdapterFaultTests(unittest.TestCase):
    def setUp(self):
        from ownerchef import native_scheduler as native

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.binary = Path(temp.name).resolve() / 'blusil-core'
        self.native = native
        self.enterContext(patch.object(native, '_RELEASE', self.binary))

    def write_fake(self, body):
        self.binary.write_text(f'#!{sys.executable} -I\nimport sys, time\n{body}\n')
        self.binary.chmod(0o700)

    def test_rejects_ineligible_or_malformed_dispatch_before_callback(self):
        for reply in ('V1 RUN 1:1', 'V1 RUN 0:2', 'V1 RUN 0:1 0:1', 'V2 RUN 0:1', 'X' * 2048):
            with self.subTest(reply=reply[:80]):
                self.write_fake(f'sys.stdin.readline()\nprint("V1 OK", flush=True)\n'
                                f'sys.stdin.readline()\nprint({reply!r}, flush=True)\n')
                scheduler = self.native.NativeScheduler.local(((), (0,)), 2)
                with self.assertRaisesRegex(self.native.SchedulerError, 'PROTOCOL_ERROR'), scheduler:
                    scheduler.run_ready(lambda _: self.fail('invalid dispatch reached a callback'))
                self.assertIsNotNone(scheduler.child.poll())

    def test_handshake_timeout_reaps_child(self):
        self.write_fake('time.sleep(10)')
        scheduler = self.native.NativeScheduler.local(((),), 1)
        with patch.object(self.native, '_IO_SECONDS', 0.15):
            with self.assertRaisesRegex(self.native.SchedulerError, 'SCHEDULER_TIMEOUT'), scheduler:
                self.fail('unresponsive scheduler was accepted')
        self.assertIsNotNone(scheduler.child.poll())

    def test_invalid_shutdown_blocks_success(self):
        self.write_fake('sys.stdin.readline()\nprint("V1 OK", flush=True)\n'
                        'sys.stdin.readline()\nprint("V1 BYE", flush=True)\nsys.exit(3)')
        scheduler = self.native.NativeScheduler.local(((),), 1)
        with self.assertRaisesRegex(self.native.SchedulerError, 'PROTOCOL_ERROR'), scheduler:
            pass
        self.assertEqual(scheduler.child.poll(), 3)

    def test_clean_shutdown_retries_nonblocking_read(self):
        self.write_fake('sys.stdin.readline()\nprint("V1 OK", flush=True)\n'
                        'sys.stdin.readline()\nprint("V1 BYE", flush=True)')
        scheduler = self.native.NativeScheduler.local(((),), 1)
        real_read = self.native.os.read
        raced = Event()

        def read(fd, size):
            if size == 1 and not raced.is_set():
                raced.set()
                raise BlockingIOError(35, 'try again')
            return real_read(fd, size)

        with patch.object(self.native.os, 'read', read), scheduler:
            pass
        self.assertTrue(raced.is_set())
        self.assertEqual(scheduler.child.poll(), 0)

    def test_shutdown_rejects_delayed_extra_output(self):
        self.write_fake('sys.stdin.readline()\nprint("V1 OK", flush=True)\n'
                        'sys.stdin.readline()\nprint("V1 BYE", flush=True)\n'
                        'time.sleep(0.05)\nprint("extra", flush=True)')
        scheduler = self.native.NativeScheduler.local(((),), 1)
        with self.assertRaisesRegex(self.native.SchedulerError, 'PROTOCOL_ERROR'), scheduler:
            pass

    def test_shutdown_wait_is_bounded_and_reaps_child(self):
        self.write_fake('sys.stdin.readline()\nprint("V1 OK", flush=True)\n'
                        'sys.stdin.readline()\nprint("V1 BYE", flush=True)\n'
                        'time.sleep(10)')
        scheduler = self.native.NativeScheduler.local(((),), 1)
        with self.assertRaisesRegex(self.native.SchedulerError, 'SHUTDOWN_ERROR'), scheduler:
            # The startup handshake gets its normal timeout; bound STOP only.
            self.enterContext(patch.object(self.native, '_IO_SECONDS', 0.5))
        self.assertIsNotNone(scheduler.child.poll())

    def test_dangling_binary_symlink_cannot_select_legacy(self):
        self.binary.symlink_to(self.binary.with_name('missing'))
        with self.assertRaisesRegex(self.native.SchedulerError, 'UNSAFE_PATH'):
            self.native.NativeScheduler.local(((),), 1)
