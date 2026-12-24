"""Regression coverage for controller receipt, cleanup and console boundaries."""
from contextlib import redirect_stdout
import fcntl
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_cli import ROOT, card
from ownerchef import chef, console, orchestration, ui, verifier, worker, workspace
from ownerchef.contracts import BASE, Budget, Rejected, digest
from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root


class ReviewRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.state = self.base / "state"
        self.spec = self.base / "task.json"

    def start(self, data, run_worker=None):
        self.spec.write_text(json.dumps(data))
        root = state_root(self.state)
        with locked(root), connect(root) as db:
            return Controller(db, root, run_worker=run_worker).start(self.spec)

    def shell(self, *commands):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "ownerchef", "--state", str(self.state), "shell"],
            cwd=ROOT, input="\n".join((*commands, "/exit", "")),
            text=True, capture_output=True, timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def files(self):
        return {p.name: p.read_bytes() for p in self.state.iterdir() if p.is_file()}

    def test_recipe_validates_and_applies_routing(self):
        spec = {"id": "recipe", "goal": "route the fixture", "recipe": "settings-demo"}
        for bad in ({"provider_chain": []}, {"rotate": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                chef.plan(spec | bad)
        result = self.start(spec | {"provider_chain": ["A", "B"], "rotate": True})
        self.assertEqual(result["status"], "READY_TO_VERIFY")
        self.assertEqual([r["provider"] for r in result["attempt_log"]], ["A", "B", "A"])

    def test_missing_or_invalid_budget_is_rejected_and_never_integrated(self):
        valid = {"outcome": "PROPOSED", "tokens": 1, "calls": 1, "patch": {"storage.txt": "ready\n"}}
        cases = (
            {k: v for k, v in valid.items() if k != "tokens"},
            {k: v for k, v in valid.items() if k != "calls"},
            valid | {"tokens": True}, valid | {"calls": -1}, valid | {"calls": 13},
            valid | {"tokens": 10**9}, valid | {"calls": "1"},
            {"outcome": "BLOCKED", "reason": "worker failure", "tokens": 0},
            {"outcome": "PROVIDER_UNAVAILABLE", "failure_kind": "429", "calls": 0},
            None,
        )
        for i, receipt in enumerate(cases):
            with self.subTest(receipt=receipt):
                result = self.start(card(f"case{i}"), lambda *_, **__: receipt)
                self.assertEqual(result["status"], "REJECTED")
                self.assertEqual(result["reason"], "invalid execution budget receipt")
                self.assertIsNone(result["snapshot_hash"])
                self.assertEqual(result["attempts"], 1)

    def test_controller_git_failure_has_explicit_zero_counters(self):
        with patch.object(workspace, "worktree", side_effect=Rejected("worktree metadata changed")):
            result = self.start(card())
        self.assertEqual(result["status"], "BLOCKED")
        receipt = result["attempt_log"][0]
        self.assertEqual((receipt["tokens"], receipt["calls"]), (0, 0))

    def test_worker_subprocess_failure_reports_bounded_counters(self):
        for error, outcome in ((Budget("Git timeout"), "BLOCKED"), (OSError("failed"), "REJECTED")):
            with self.subTest(outcome=outcome), patch.object(worker, "fixture_call", side_effect=error):
                receipt = worker.run({}, {}, self.base, b"", 120, 0, 1, None, 2)
                self.assertEqual((receipt["outcome"], receipt["tokens"], receipt["calls"]),
                                 (outcome, 120, 2))

    def test_trace_contains_fixed_safety_reasons_only(self):
        for reason in ("worktree metadata changed", "fixture deletes are prohibited", "Git timeout"):
            self.assertEqual(orchestration.trace_reason({"outcome": "BLOCKED", "reason": reason}), reason)
        for reason in ("worktree metadata changed\x1b[31m", "unsupported fixture entry: secret.txt"):
            self.assertEqual(orchestration.trace_reason({"outcome": "BLOCKED", "reason": reason}),
                             "Fixture action rejected or blocked")

    def test_verifier_rejects_duplicate_and_unsorted_paths(self):
        actual_hash = digest(BASE)
        receipt = {"snapshot_hash": actual_hash, "runner": "fixed-python-fixture/v1",
                   "verifier": "fixture-ready/v1", "diff_summary": [], "exit_code": 1, "log": "not ready"}
        verifier.validate_receipt(receipt | {"failed_paths": ["screen.txt", "storage.txt"]}, BASE, actual_hash)
        for paths in (["storage.txt", "storage.txt"], ["storage.txt", "screen.txt"]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                verifier.validate_receipt(receipt | {"failed_paths": paths}, BASE, actual_hash)

    def test_handoff_uses_read_only_export_and_escapes_terminal_controls(self):
        self.start(card(goal="한글 목표\x1b[31m\u202e"))
        before = self.files()
        out = self.shell("/help", "/handoff a")
        self.assertEqual(self.files(), before)
        self.assertIn("/handoff <작업 ID>", out)
        self.assertIn('"format": "blusil-handoff/v1"', out)
        self.assertIn('"execution_authority": false', out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\u202e", out)
        lines = out.splitlines()
        opening = next(i for i,line in enumerate(lines) if line.endswith("{") and "kimjang ❯" in line)
        closing = next(i for i in range(opening + 1, len(lines)) if lines[i] == "}")
        report = json.loads("\n".join(["{", *lines[opening + 1:closing + 1]]))
        self.assertEqual(report["job_id"], "a")
        self.assertEqual(report["cards"][0]["goal"], "한글 목표\x1b[31m\u202e")

    def test_handoff_rejects_writer_wal_and_missing_state(self):
        self.shell("/handoff a")
        self.assertFalse(self.state.exists())
        self.start(card())
        with (self.state / ".controller.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("active controller", self.shell("/handoff a"))
        db = sqlite3.connect(self.state / "chef.sqlite3")
        try:
            db.execute("UPDATE jobs SET reason='pending checkpoint'")
            db.commit()
            self.assertIn("checkpointed state", self.shell("/handoff a"))
        finally:
            db.close()

    def test_video_shell_shared_dispatch_does_not_call_ui_invoke_for_handoff(self):
        board = console.ConsoleBoard()
        with (patch.object(ui, "invoke", side_effect=AssertionError("must stay read-only")),
              redirect_stdout(io.StringIO())):
            self.assertEqual(ui.action(self.state, board, "handoff", "a"), 2)
        self.assertFalse(self.state.exists())

    def test_cleanup_only_after_pass_preserves_snapshot_and_receipts(self):
        ready = self.start(card())
        work = self.state / "work-a"
        self.assertEqual(len(list(work.glob("attempt-*"))), 1)
        side = work / "attempt-999"
        side.mkdir()
        (side / "keep").write_text("untracked diagnostic")
        with connect(self.state) as db:
            ctl = Controller(db, self.state.resolve())
            verified = ctl.verify("a")
            self.assertEqual(verified["status"], "VERIFIED")
            self.assertEqual(verified["attempt_log"], ready["attempt_log"])
            self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM checks").fetchone()[0], 1)
            self.assertEqual(ctl.resume("a")["status"], "VERIFIED")
        self.assertFalse((work / "attempt-1").exists())
        self.assertFalse((work / "fixture-git" / ".git" / "worktrees" / "attempt-1").exists())
        self.assertTrue((side / "keep").exists())
        self.assertEqual((Path(verified["result"]) / "storage.txt").read_text(), "ready\n")

    def test_cleanup_refuses_modified_link_and_keeps_retry_attempts_until_verified(self):
        self.start(card(fixture="repair"))
        work = self.state / "work-a"
        attempt = work / "attempt-1"
        external = self.base / "keep"
        external.write_text("untouched")
        (attempt / ".git").write_text(f"gitdir: {external}\n")
        with connect(self.state) as db:
            ctl = Controller(db, self.state.resolve())
            self.assertEqual(ctl.verify("a")["status"], "READY_TO_VERIFY")
            self.assertEqual(len(list(work.glob("attempt-*"))), 2)
            self.assertEqual(ctl.verify("a")["status"], "VERIFIED")
        self.assertTrue(attempt.exists())
        self.assertFalse((work / "attempt-2").exists())
        self.assertEqual(external.read_text(), "untouched")

    def test_unreceipted_crash_fails_closed_and_keeps_the_attempt(self):
        self.spec.write_text(json.dumps(card()))
        process = subprocess.run(
            [sys.executable, "-B", "-m", "ownerchef", "--state", str(self.state),
             "start", str(self.spec)], cwd=ROOT, capture_output=True, timeout=25,
            env={"PATH": "/usr/bin:/bin",
                 "OWNER_CHEF_FIXTURE_CRASH": "after-write"},
        )
        self.assertEqual(process.returncode, 86, process.stderr)
        attempt = self.state / "work-a" / "attempt-1"
        self.assertTrue(attempt.is_dir())
        with connect(self.state) as db:
            ctl = Controller(db, self.state.resolve())
            result = ctl.resume("a")
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["attempts"], 1)
            self.assertEqual(result["attempt_log"][0]["outcome"], "NO_RECEIPT")
            self.assertEqual(ctl.verify("a")["status"], "BLOCKED")
        self.assertTrue(attempt.is_dir())

    def test_cleanup_preserves_checkout_with_protected_content_changes(self):
        self.start(card())
        attempt = self.state / "work-a" / "attempt-1"
        contract = attempt / "tests" / "contract.txt"
        contract.write_text("unexpected content")
        with connect(self.state) as db:
            result = Controller(db, self.state.resolve()).verify("a")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(contract.read_text(), "unexpected content")
        self.assertEqual((Path(result["result"]) / "tests" / "contract.txt").read_text(),
                         BASE["tests/contract.txt"])
