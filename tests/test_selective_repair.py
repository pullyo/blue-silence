"""Exercise selective repair through the public command line."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from ownerchef import worker
from ownerchef.controller import Controller
from ownerchef.store import connect, locked, state_root
from test_cli import ROOT, card


class SelectiveRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args, expected=0):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "ownerchef", "--state", str(self.root / "state"), *args],
            cwd=ROOT, capture_output=True, text=True, timeout=25,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def start(self, *cards, run_worker=None):
        spec = self.root / "spec.json"
        spec.write_text(json.dumps({"id": "job", "cards": cards}), encoding="utf-8")
        if run_worker is not None:
            root = state_root(self.root / "state")
            with locked(root), connect(root) as db:
                return Controller(db, root, run_worker=run_worker).start(spec)
        return self.cli("start", str(spec))

    def repair_fixture(self, *, run_worker=None):
        return self.start(
            card("storage", fixture="repair"),
            card("screen", allow_files=["screen.txt"]),
            card("summary", requires=["storage"], allow_files=["summary.txt"]),
            run_worker=run_worker,
        )

    def assert_blocked_without_replay(self, before, reason, *, failed_paths=None):
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["attempt_log"], before["attempt_log"])
        self.assertEqual(result["snapshot_hash"], before["snapshot_hash"])
        self.assertIsNone(result["verification"])
        if failed_paths is not None:
            self.assertEqual(result["last_check"]["failed_paths"], failed_paths)
        self.assertEqual(self.cli("resume", "job")["attempt_log"], before["attempt_log"])

    def exhaust_downstream_receipt(self, counter):
        # The actual trusted fixture worker writes the proposal. An injected
        # adapter reports conservative full consumption of one reserved budget.
        def consume(c, base, wt, link, allowance, deadline, attempt, feedback, call_limit, *, provider):
            result = worker.run(c, base, wt, link, allowance, deadline, attempt, feedback,
                                call_limit, provider=provider)
            if c["id"] == "summary" and result["outcome"] == "PROPOSED":
                return result | {counter: allowance if counter == "tokens" else call_limit}
            return result
        first = self.repair_fixture(run_worker=consume)
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        self.assertEqual(first["attempt_log"][-1][counter], 8000 if counter == "tokens" else 12)
        self.assert_blocked_without_replay(first, "budget exhausted for summary",
                                          failed_paths=["storage.txt"])

    def test_repair_replays_failed_card_and_dependent_only(self):
        first = self.start(
            card("storage", fixture="repair"),
            card("screen", allow_files=["screen.txt"]),
            card("summary", requires=["storage"], allow_files=["summary.txt"]),
        )
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual([x["card"] for x in result["attempt_log"]],
                         ["storage", "screen", "summary", "storage", "summary"])
        self.assertEqual(result["attempt_log"][1], first["attempt_log"][1])
        self.assertNotEqual(result["snapshot_hash"], first["snapshot_hash"])
        self.assertEqual(result["verification"]["snapshot_hash"], result["snapshot_hash"])
        self.assertEqual(self.cli("verify", "job", "--repair-loop")["attempts"], 5)

    def test_exhausted_downstream_budget_blocks_entire_repair_before_replay(self):
        first = self.start(
            card("storage", fixture="repair"),
            card("screen", allow_files=["screen.txt"]),
            card("summary", requires=["storage"], allow_files=["summary.txt"], max_attempts=1),
        )
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "budget exhausted for summary")
        self.assertEqual(result["attempt_log"], first["attempt_log"])
        self.assertEqual(result["snapshot_hash"], first["snapshot_hash"])
        self.assertEqual(result["last_check"]["failed_paths"], ["storage.txt"])
        self.assertIsNone(result["verification"])
        self.assertEqual(self.cli("resume", "job")["attempt_log"], first["attempt_log"])

    def test_exhausted_downstream_tokens_block_before_replay(self):
        self.exhaust_downstream_receipt("tokens")

    def test_exhausted_downstream_calls_block_before_replay(self):
        self.exhaust_downstream_receipt("calls")

    def test_expired_downstream_deadline_blocks_before_replay(self):
        first = self.repair_fixture()
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        # Simulate a persisted job whose downstream deadline has elapsed,
        # without waiting for a real 30-second timeout.
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            intent = json.loads(db.execute("SELECT intent FROM attempts WHERE card='summary'").fetchone()[0])
            intent["start"] -= 30
            intent["deadline"] -= 30
            db.execute("UPDATE attempts SET intent=? WHERE card='summary'", (json.dumps(intent),))
        self.assert_blocked_without_replay(first, "budget exhausted for summary",
                                          failed_paths=["storage.txt"])

    def test_missing_receipt_on_unaffected_card_blocks_before_replay(self):
        first = self.repair_fixture()
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        # Simulate a missing stored receipt after the snapshot was frozen.
        # This corruption must not be treated as a replay authorization.
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            db.execute("UPDATE attempts SET receipt=NULL WHERE card='screen'")
        before = self.cli("status", "job")
        self.assertEqual(before["status"], "BLOCKED")
        self.assertEqual(before["snapshot_hash"], first["snapshot_hash"])
        self.assertIsNone(before["verification"])
        self.assert_blocked_without_replay(before, "unfinished execution intent; no automatic replay")

    def test_missing_receipt_blocks_even_if_the_fixture_would_pass(self):
        first = self.start(card("storage"))
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            db.execute("UPDATE attempts SET receipt=NULL WHERE card='storage'")
        before = self.cli("status", "job")
        self.assertEqual(before["status"], "BLOCKED")
        self.assertEqual(before["snapshot_hash"], first["snapshot_hash"])
        self.assertIsNone(before["verification"])
        self.assert_blocked_without_replay(before, "unfinished execution intent; no automatic replay")

    def test_missing_receipt_revokes_previously_verified_status(self):
        self.start(card("storage"))
        first = self.cli("verify", "job")
        self.assertEqual(first["status"], "VERIFIED")
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            db.execute("UPDATE attempts SET receipt=NULL WHERE card='storage'")
        result = self.cli("status", "job")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "unfinished execution intent; no automatic replay")
        self.assertEqual(result["snapshot_hash"], first["snapshot_hash"])
        self.assertIsNone(result["verification"])

    def test_empty_execution_receipt_cannot_verify_or_replay(self):
        first = self.start(card("storage"))
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            db.execute("UPDATE attempts SET receipt = ? WHERE card = ?", ("", "storage"))
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "unfinished execution intent; no automatic replay")
        self.assertIsNone(result["verification"])
        self.assertEqual(result["attempts"], first["attempts"])
        self.assertEqual(self.cli("resume", "job")["attempt_log"], result["attempt_log"])

    def test_empty_execution_receipt_revokes_verified_status(self):
        self.start(card("storage"))
        first = self.cli("verify", "job")
        self.assertEqual(first["status"], "VERIFIED")
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            db.execute("UPDATE attempts SET receipt = ? WHERE card = ?", ("", "storage"))
        result = self.cli("status", "job")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIsNone(result["verification"])
        self.assertEqual(result["snapshot_hash"], first["snapshot_hash"])

    def test_deleted_execution_receipt_row_cannot_verify(self):
        first = self.start(card("storage"))
        self.assertEqual(first["status"], "READY_TO_VERIFY")
        with closing(sqlite3.connect(self.root / "state" / "chef.sqlite3")) as db, db:
            db.execute("DELETE FROM attempts WHERE card = ?", ("storage",))
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "completed card lacks execution evidence")
        self.assertIsNone(result["verification"])
        self.assertEqual(result["snapshot_hash"], first["snapshot_hash"])
        self.assertEqual(self.cli("resume", "job")["attempts"], 0)

    def test_overlapping_ownership_stops_without_retry(self):
        self.start(card("first"), card("second", requires=["first"], fixture="repair"))
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "AMBIGUOUS_REPAIR_SCOPE")
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(result["verification"])

    def test_consumed_exact_approval_does_not_authorize_retry(self):
        self.start(card("storage", fixture="repair", requires_approval=True))
        request = self.cli("approval-request", "job", "storage")
        token = request["approval_id"]
        self.cli("approve", "job", token)
        self.assertEqual(self.cli("resume", "job", "--approval", token)["status"], "READY_TO_VERIFY")
        waiting = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(waiting["status"], "WAITING_APPROVAL")
        self.assertEqual(waiting["attempts"], 1)
        self.cli("resume", "job", "--approval", token, expected=2)
        new = self.cli("approval-request", "job", "storage")["approval_id"]
        self.cli("approve", "job", new)
        self.assertEqual(self.cli("resume", "job", "--approval", new)["status"], "READY_TO_VERIFY")
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["attempts"], 2)

    def test_second_verification_failure_stops(self):
        self.start(card("storage", fixture="claim-only"))
        result = self.cli("verify", "job", "--repair-loop")
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(result["verification"])
