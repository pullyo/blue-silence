import errno
import os
import select
import time
import unittest

from test_logo import start_pty


def _drain_pty(master, *, read_size=65536, timeout=1.0):
    """Drain queued output after its producer has stopped.

    Keep the slave open until after the drain: closing it can discard queued
    output on macOS. An idle descriptor is enough once the producer is
    stopped; EOF (or Linux PTY EIO) also terminates the drain.
    """
    os.set_blocking(master, False)
    deadline = time.monotonic() + timeout
    chunks = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError("PTY drain timed out")
        if not select.select([master], [], [], min(remaining, 0.05))[0]:
            return bytes(chunks)
        try:
            chunk = os.read(master, read_size)
        except BlockingIOError:
            continue
        except OSError as exc:
            if exc.errno == errno.EIO:
                return bytes(chunks)
            raise
        if not chunk:
            return bytes(chunks)
        chunks.extend(chunk)

class LoadingMotionTests(unittest.TestCase):
    def test_real_cli_shows_integrated_card_rows_and_releases_region(self):
        output = start_pty(banner="", commands=b"/demo\n/exit\n")
        for label in ("계획", "저장 로직 [작업 중]", "설정 화면 [작업 중]", "독립 검수 [검사 중]", "검수 통과 (VERIFIED)"):
            self.assertIn(label.encode(), output)
        self.assertIn(b"\x1b[9;30r", output)
        self.assertNotIn(b"\x1b[1;29r", output)
        self.assertIn(b"\x1b[r", output)
        self.assertLess(output.index(b"\x1b[r"), output.index(b"VERIFIED"))

    def test_reduced_motion_keeps_static_state_and_no_reserved_footer(self):
        output = start_pty(banner="", reduced=True, commands=b"/demo\n/exit\n")
        self.assertNotIn(b"\x1b[9;30r", output)
        self.assertIn(b"VERIFIED", output)

    def test_narrow_terminal_keeps_plain_progress(self):
        output = start_pty(banner="", columns=34, rows=12, commands=b"/demo\n/exit\n")
        self.assertNotIn(b"\x1b[9;12r", output)
        self.assertIn(b"VERIFIED", output)

    def test_indeterminate_frames_are_distinct_and_never_invent_percent(self):
        from ownerchef.visual.loading import frame, motion_scene

        frames = {frame("작업", tick) for tick in range(24)}
        self.assertGreater(len(frames), 3)
        self.assertTrue(all(len(value) == 24 and "%" not in value for value in frames))
        for stage in ("계획", "검수"):
            scenes = {motion_scene(stage, tick) for tick in range(24)}
            self.assertGreater(len(scenes), 3)
            self.assertTrue(all(len(scene) == 5 and all(
                len(line) == 24 and "%" not in line and "✓" not in line
                for line in scene) for scene in scenes))

    def test_exception_and_resize_stop_animation(self):
        import fcntl
        import pty
        import struct
        import termios
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from ownerchef.visual.loading import LoadingMotion

        import threading
        for resize in (False, True):
            master, slave = pty.openpty()
            fragments = bytearray()
            stop = threading.Event()
            os.set_blocking(master, False)

            def consume():
                # A real terminal drains the master while the app renders.
                # Dense RGB mascot frames can be larger than a macOS PTY's
                # buffer, so waiting to drain until after writes deadlocks.
                while not stop.is_set():
                    if not select.select([master], [], [], 0.02)[0]:
                        continue
                    try:
                        chunk = os.read(master, 65536)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            return
                        raise
                    if not chunk:
                        return
                    fragments.extend(chunk)

            reader = threading.Thread(target=consume, daemon=True)
            reader.start()
            try:
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
                motion = LoadingMotion()
                with os.fdopen(slave, "w", encoding="utf-8") as stream:
                    with patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=True):
                        with redirect_stdout(stream):
                            with self.assertRaises(KeyboardInterrupt):
                                with motion.running("start"):
                                    self.assertTrue(motion.active)
                                    if resize:
                                        fcntl.ioctl(stream.fileno(), termios.TIOCSWINSZ,
                                                    struct.pack("HHHH", 10, 40, 0, 0))
                                        motion.event("batch", ["storage"])
                                        self.assertFalse(motion.active)
                                    raise KeyboardInterrupt
                    self.assertFalse(motion.active)
                    self.assertIsNone(motion._thread)
                    stop.set()
                    reader.join(1.0)
                    self.assertFalse(reader.is_alive())
                    fragments.extend(_drain_pty(master, read_size=64))
                    self.assertIn(b"\x1b[r", fragments)
            finally:
                stop.set()
                reader.join(1.0)
                os.close(master)

    def test_pty_drain_collects_split_escape_sequence(self):
        import pty

        master, slave = pty.openpty()
        try:
            os.write(slave, b"first frame\x1b[r")
            self.assertEqual(_drain_pty(master, read_size=2), b"first frame\x1b[r")
        finally:
            os.close(slave)
            os.close(master)

    def test_pty_drain_handles_transient_blocking_and_terminal_end(self):
        from unittest.mock import patch

        for terminal in (b"", OSError(errno.EIO, "PTY slave closed")):
            with self.subTest(terminal=terminal):
                with patch.object(os, "set_blocking"), \
                        patch.object(select, "select", return_value=([99], [], [])), \
                        patch.object(os, "read", side_effect=[
                            b"\x1b", BlockingIOError(errno.EAGAIN, "try again"), b"[r", terminal,
                        ]):
                    self.assertEqual(_drain_pty(99), b"\x1b[r")

    def test_pty_drain_is_bounded_if_descriptor_stays_readable(self):
        from unittest.mock import patch

        with patch.object(os, "set_blocking"), \
                patch.object(time, "monotonic", side_effect=[0.0, 0.1, 1.1]), \
                patch.object(select, "select", return_value=([99], [], [])), \
                patch.object(os, "read", side_effect=BlockingIOError(errno.EAGAIN, "try again")):
            with self.assertRaisesRegex(AssertionError, "PTY drain timed out"):
                _drain_pty(99, timeout=1.0)

    def test_pty_drain_propagates_unrelated_io_error(self):
        from unittest.mock import patch

        with patch.object(os, "set_blocking"), \
                patch.object(select, "select", return_value=([99], [], [])), \
                patch.object(os, "read", side_effect=OSError(errno.EBADF, "bad fd")):
            with self.assertRaises(OSError) as caught:
                _drain_pty(99)
            self.assertEqual(caught.exception.errno, errno.EBADF)

    def test_split_board_stays_buffered_without_direct_terminal_controls(self):
        import queue
        from ownerchef.visual.split import BufferedBoard
        board = BufferedBoard(queue.Queue())
        board.event("plan", ([{"id": "storage", "goal": "example"}], []))
        board.event("batch", ["storage"])
        lines = []
        while not board.events.empty():
            lines.append(board.events.get_nowait())
        self.assertIn("작업 중: 저장 로직", "\n".join(lines))
        self.assertNotIn("\x1b", "\n".join(lines))


    def test_card_animation_moves_without_shifting_its_label(self):
        from ownerchef.visual.loading import LoadingMotion

        motion = LoadingMotion()
        motion.stage = "작업"
        motion.cards = {"storage": "작업 중", "screen": "변경안 제출"}
        motion.tick = 0
        first = motion._rows()[3]
        motion.tick = 3
        later = motion._rows()[3]
        self.assertEqual(first[0], later[0])
        self.assertGreater(later[2].index("●"), first[2].index("●"))
        self.assertIn("변경안 제출", motion._rows()[4][0])
        self.assertEqual(motion._rows()[4][2], "")

    def test_rapid_events_do_not_accelerate_motion(self):
        import os
        from unittest.mock import patch
        from ownerchef.visual.loading import LoadingMotion

        motion = LoadingMotion()
        motion.active = True
        motion.stage = "작업"
        motion.cards = {"storage": "작업 중"}
        motion._size = os.terminal_size((100, 30))
        with patch.object(motion, "_terminal_size", return_value=motion._size), \
                patch.object(motion, "_write"):
            motion._draw()
            initial = motion.tick
            for _ in range(10):
                motion.event("card", ("screen", "PROPOSED"))
            self.assertEqual(motion.tick, initial)

    def test_slow_cadence_and_phase_restart(self):
        import os
        from unittest.mock import patch
        from ownerchef.visual.loading import FRAME_SECONDS, LoadingMotion

        self.assertGreaterEqual(FRAME_SECONDS, 0.22)
        motion = LoadingMotion()
        motion.active = True
        motion.stage = "작업"
        motion.tick = 12
        motion._size = os.terminal_size((100, 30))
        with patch.object(motion, "_terminal_size", return_value=motion._size), \
                patch.object(motion, "_write"):
            motion.event("verify")
            self.assertEqual(motion.tick, 0)

    def test_orbit_and_radar_are_distinct_and_bound_to_phase(self):
        from ownerchef.visual.loading import LoadingMotion, motion_scene

        motion = LoadingMotion()
        motion.cards = {"storage": "대기", "screen": "대기", "summary": "대기"}
        motion.stage = "계획"
        orbit = tuple(row[2] for row in motion._rows()[2:7])
        self.assertEqual(orbit, motion_scene("계획", 0))
        self.assertEqual(sum(line.count("●") for line in orbit), 1)
        self.assertEqual(sum(line.count("◉") for line in orbit), 1)
        motion.stage = "검수"
        motion.verification = "검사 중"
        radar = tuple(row[2] for row in motion._rows()[2:7])
        self.assertEqual(radar, motion_scene("검수", 0))
        self.assertNotEqual(radar, orbit)
        self.assertIn("독립 검수 [검사 중]", motion._rows()[6][0])
        self.assertNotIn("✓", "".join(radar))
        motion.final = "일시 중지"
        self.assertTrue(all(not row[2] for row in motion._rows()))

    def test_real_cli_uses_new_motion_glyphs(self):
        out = start_pty(banner="", commands=b"/demo\n/exit\n")
        self.assertIn("◉".encode(), out)
        self.assertIn("▷".encode(), out)
        self.assertIn("●".encode(), out)
        self.assertIn("검수 통과 (VERIFIED)".encode(), out)
