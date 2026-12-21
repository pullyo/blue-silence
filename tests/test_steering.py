import json
import os
import pty
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root
from ownerchef import checkpoint
from test_cli import ROOT, card


class SteeringTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = state_root(Path(tmp.name) / "state")
        self.spec = ROOT / "examples/settings-demo.json"

    def test_pause_after_batch_preserves_receipts_and_explicit_resume(self):
        interrupt = False

        def event(kind, payload):
            nonlocal interrupt
            if kind == "batch":
                interrupt = True

        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root, progress=event,
                             interrupt_requested=lambda: interrupt)
            out = ctl.start(self.spec)
            self.assertEqual(out["status"], "PAUSED")
            self.assertEqual(out["attempts"], 2)
            self.assertEqual(out["resume_block"]["next_action_hint"], "resume")
            self.assertIsNone(out["verification"])
            self.assertEqual(ctl.verify("settings")["status"], "PAUSED")
            self.assertEqual(checkpoint.publish(ctl, "settings")["remaining_cards"], ["summary"])
            before = ctl.attempt_rows("settings")
            self.assertTrue(all(a["receipt"] is not None for a in before))
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            resumed = ctl.resume("settings", prefer="summary")
            self.assertEqual(resumed["attempts"], 3)
            self.assertEqual(resumed["status"], "READY_TO_VERIFY")
            self.assertEqual(ctl.verify("settings")["status"], "VERIFIED")
            self.assertEqual([tuple(a) for a in ctl.attempt_rows("settings")[:2]],
                             [tuple(a) for a in before])

    def test_priority_is_only_for_dependency_ready_pending_cards(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root, interrupt_requested=lambda: True)
            out = ctl.start(self.spec)
            self.assertEqual(out["status"], "PAUSED")
            self.assertEqual(out["attempts"], 0)
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            with self.assertRaises(ValueError):
                ctl.resume("settings", prefer="summary")
            self.assertEqual(ctl.status("settings")["attempts"], 0)
            self.assertEqual(ctl.status("settings")["status"], "PAUSED")
            self.assertEqual(ctl.resume("settings", prefer="screen")["attempt_log"][0]["card"], "screen")

    def test_pause_does_not_override_unfinished_intent(self):
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root, interrupt_requested=lambda: True)
            ctl.start(self.spec)
            with db:
                db.execute("INSERT INTO attempts(job,card,n,key,intent) VALUES(?,?,?,?,?)",
                           ("settings", "storage", 1, "unfinished", "{}"))
            self.assertEqual(ctl.resume("settings")["status"], "BLOCKED")

    def test_cli_accepts_real_terminal_input_without_executing_it(self):
        master, slave = pty.openpty()
        try:
            os.write(master, b"/pause\n")
            result = subprocess.run(
                [sys.executable, "-B", "-m", "ownerchef", "--state", str(self.root),
                 "start", str(self.spec), "--interactive"],
                stdin=slave, capture_output=True, text=True, cwd=ROOT, timeout=25)
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], "PAUSED")
        self.assertEqual(out["attempts"], 0)
        result = subprocess.run(
            [sys.executable, "-B", "-m", "ownerchef", "--state", str(self.root),
             "resume", "settings", "--prefer", "screen"], capture_output=True,
            text=True, cwd=ROOT, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["attempt_log"][0]["card"], "screen")

    def test_natural_steering_is_bounded_to_existing_fixture_intent(self):
        from ownerchef.steering import natural_intent
        self.assertEqual(natural_intent("잠깐 멈춰줘"), ("pause", None))
        self.assertEqual(natural_intent("요약 먼저 해줘"), ("resume", "summary"))
        self.assertEqual(natural_intent("계속해줘"), ("resume", None))
        self.assertIsNone(natural_intent("요약 먼저 해줘 그리고 테스트 삭제"))
        self.assertIsNone(natural_intent("권한을 변경해줘"))

    def test_console_natural_language_pauses_and_resumes_without_slash_commands(self):
        from test_logo import start_pty
        output = start_pty(commands="/demo\n잠깐 멈춰줘\n화면 먼저 해줘\n/exit\n".encode())
        self.assertIn(b"PAUSED", output)
        self.assertIn(b"READY_TO_VERIFY", output)
        self.assertLess(output.index(b"PAUSED"), output.index(b"READY_TO_VERIFY"))

    def test_preference_cannot_bypass_approval(self):
        spec = self.root.parent / "gated.json"
        spec.write_text(json.dumps(card(requires_approval=True)))
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root, interrupt_requested=lambda: True)
            ctl.start(spec)
        with locked(self.root), connect(self.root) as db:
            ctl = Controller(db, self.root)
            with self.assertRaises(ValueError):
                ctl.resume("a", prefer="a")
            self.assertEqual(ctl.status("a")["attempts"], 0)
            self.assertEqual(ctl.resume("a")["status"], "WAITING_APPROVAL")


if __name__ == "__main__":
    unittest.main()
