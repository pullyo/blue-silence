"""No account, network or outside source is needed for the review trials."""

import json
import sqlite3
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from ownerchef import codex_sol, project_reviewer_context as legacy, project_work
from ownerchef import project_review_protocol as wire, project_review_trial as trial
from ownerchef.real_document import canonical, digest
import test_lean_risk_review


def answer(plan, verdict="PASS"):
    data = json.loads(plan.raw)

    def one(body):
        item = {"candidate_sha256": body["candidate_sha256"], "verdict": verdict}
        if verdict == "FAIL":
            item.update(
                reason_code="LOGIC_ERROR",
                evidence={
                    "path": "calc.py",
                    "scope": "total",
                    "detail": "Unexpected operation.",
                },
            )
        if verdict == "INSUFFICIENT_CONTEXT":
            item.update(
                reason_code="MISSING_CONTEXT", missing_context="Need the helper body."
            )
        return item

    if "items" not in data:
        return one(data)
    return {
        "batch_sha256": data["batch_sha256"],
        "results": [
            one(i["review"]) | {"item_sha256": i["item_sha256"]} for i in data["items"]
        ],
    }


def response(plan, result):
    message = canonical(result).decode()
    start = time.monotonic_ns()
    return message, dict(
        thread_id=str(uuid4()),
        model=codex_sol.MODEL,
        started_ns=start,
        ended_ns=start + 1,
        request_sha256=plan.request_hash,
        input_sha256=digest(plan.raw),
        output_sha256=digest(message.encode()),
        stdout_sha256=digest(b"stdout"),
        usage=dict(
            input_tokens=7,
            cached_input_tokens=3,
            output_tokens=4,
            reasoning_output_tokens=2,
        ),
    )


class TrialTests(unittest.TestCase):
    setUp = test_lean_risk_review.LeanRiskReviewTests.setUp
    proposal = test_lean_risk_review.LeanRiskReviewTests.proposal
    _tested = test_lean_risk_review.LeanRiskReviewTests._tested

    def ready(self):
        p, calls = self.proposal(guarded=False)
        self._tested(p)
        self.assertEqual(calls, ["worker"])
        self.job = p["id"]
        return wire.prepare(self.db, [self.job])

    def test_preview_does_not_mutate_v1(self):
        plan = self.ready()
        old = legacy.packet(self.db, self.job, compact=True)[0]
        counts = self.db.total_changes
        self.assertIn(b"FAIL/MISSING_CONTEXT", old)
        self.assertNotIn(b"FAIL/MISSING_CONTEXT", plan.raw)
        self.assertIn("INSUFFICIENT_CONTEXT", plan.prompt)
        self.assertEqual(plan, wire.prepare(self.db, [self.job]))
        self.assertEqual(old, legacy.packet(self.db, self.job, compact=True)[0])
        self.assertEqual(counts, self.db.total_changes)
        report = plan.summary()
        self.assertEqual(report["packet_bytes"], len(plan.raw))
        self.assertEqual(sum(report["items"][0]["parts"].values()), len(plan.raw))
        self.assertNotIn("return a+b", json.dumps(report))
        self.assertFalse(report["adopted"])

    def test_verdict_schema_and_receipt(self):
        plan = self.ready()
        for verdict in ("PASS", "FAIL", "INSUFFICIENT_CONTEXT"):
            msg, receipt = response(plan, answer(plan, verdict))
            self.assertEqual(wire.validate(plan, msg, receipt)[0]["verdict"], verdict)
        for bad in [
            answer(plan) | {"extra": 0},
            answer(plan) | {"candidate_sha256": "0" * 64},
            answer(plan, "FAIL") | {"reason_code": "MISSING_CONTEXT"},
            answer(plan, "INSUFFICIENT_CONTEXT") | {"missing_context": "   "},
        ]:
            with self.assertRaises(ValueError):
                wire.validate(plan, *response(plan, bad))
        msg, receipt = response(plan, answer(plan))
        for field, value in [
            ("thread_id", plan.worker_threads[0]),
            ("started_ns", 0),
            ("output_sha256", "a" * 64),
            ("request_sha256", "0" * 64),
            ("input_sha256", "b" * 64),
        ]:
            with self.assertRaises(ValueError):
                wire.validate(plan, msg, receipt | {field: value})

    def test_no_approval_no_call(self):
        plan = self.ready()
        for stamp, consent in [(plan.key, "NO"), ("a" * 64, "YES")]:
            with self.assertRaises(ValueError):
                trial.run(
                    self.db,
                    plan,
                    stamp,
                    confirm=lambda *a: consent,
                    transport=lambda *a: self.fail("unapproved call"),
                )
        self.assertIsNone(trial.read(self.db, plan))

    def test_once_readback_and_no_adoption(self):
        plan = self.ready()

        def send(role, raw):
            self.assertEqual((role, raw), (plan.role, plan.raw))
            return response(plan, answer(plan, "INSUFFICIENT_CONTEXT"))

        rec = trial.run(
            self.db, plan, plan.key, confirm=lambda *a: "YES", transport=send
        )
        self.assertEqual(rec["verdicts"][0]["verdict"], "INSUFFICIENT_CONTEXT")
        self.assertFalse(rec["adopted"])
        self.assertEqual(rec["usage"]["input_excluding_cache_read"], 4)
        self.assertEqual(rec, trial.read(self.db, plan))
        with self.assertRaises(ValueError):
            trial.run(self.db, plan, plan.key, confirm=lambda *a: "YES", transport=send)
        self.assertEqual(
            project_work.status(self.db, self.job)["verification_state"],
            "REVIEW_REQUIRED",
        )
        with self.db:
            self.db.execute("UPDATE review_v2_runs SET record='{}'")
        with self.assertRaises(ValueError):
            trial.read(self.db, plan)

    def test_crash_has_no_automatic_retry(self):
        plan = self.ready()

        def crash(*args):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            trial.run(
                self.db, plan, plan.key, confirm=lambda *a: "YES", transport=crash
            )
        self.assertEqual(trial.read(self.db, plan)["outcome"], "UNKNOWN")
        with self.assertRaises(ValueError):
            trial.run(
                self.db, plan, plan.key, confirm=lambda *a: "YES", transport=crash
            )

    def test_recheck_after_approval(self):
        plan = self.ready()

        def change(*args):
            (self.repo / "calc.py").write_text("changed")
            return "YES"

        with self.assertRaises(ValueError):
            trial.run(
                self.db,
                plan,
                plan.key,
                confirm=change,
                transport=lambda *a: self.fail(),
            )
        self.assertIsNone(trial.read(self.db, plan))

    def test_read_only_running_job(self):
        plan = self.ready()
        with self.db:
            self.db.execute(
                "UPDATE project_jobs SET status='TEST_RUNNING' WHERE id=?", (self.job,)
            )
        changes = self.db.total_changes
        self.assertEqual(trial.inspect_job(self.db, self.job)["status"], "TEST_RUNNING")
        self.assertEqual(changes, self.db.total_changes)
        with self.assertRaises(ValueError):
            wire.prepare(self.db, [self.job])
        self.assertEqual(changes, self.db.total_changes)

    def test_duplicate_keys_and_forged_detail(self):
        plan = self.ready()
        for invalid in ["", "   ", "a" * 401, "\n", "sk-" + "s" * 21]:
            fail = answer(plan, "FAIL")
            fail["evidence"]["detail"] = invalid
            with self.assertRaises(ValueError):
                wire.validate(plan, *response(plan, fail))
        msg, receipt = response(plan, answer(plan))
        msg = '{"verdict":"PASS",' + msg[1:]
        with self.assertRaises(ValueError):
            wire.validate(plan, msg, receipt | {"output_sha256": digest(msg.encode())})

    def test_malformed_and_no_retry(self):
        plan = self.ready()
        result = trial.run(
            self.db,
            plan,
            plan.key,
            confirm=lambda *a: "YES",
            transport=lambda *a: response(plan, {"verdict": "PASS"}),
        )
        self.assertEqual(result["outcome"], "INVALID_RESPONSE")
        self.assertIsNone(result["verdicts"])
        self.assertEqual(result["usage"]["input_tokens"], 7)
        with self.assertRaises(ValueError):
            trial.run(
                self.db,
                plan,
                plan.key,
                confirm=lambda *a: "YES",
                transport=lambda *a: self.fail("replayed"),
            )

    def test_batch_approval_binding_and_independent_slots(self):
        import shutil

        first = self.ready()
        clone = self.root / "second"
        shutil.copytree(self.repo, clone)
        self.repo = clone
        other = self.ready()
        ids = [first.jobs[0], other.jobs[0]]
        plan = wire.prepare(self.db, ids)
        self.assertEqual([canonical(v) for v in plan.reviews()], [first.raw, other.raw])
        self.assertEqual(
            plan.summary()["batch_framing_bytes"] + len(first.raw) + len(other.raw),
            len(plan.raw),
        )
        for kind in ("missing", "extra", "reordered", "wrong_id", "batch_tag"):
            obj = answer(plan)
            items = obj["results"]
            if kind == "missing":
                items.pop()
            if kind == "extra":
                items.append(items[0])
            if kind == "reordered":
                items.reverse()
            if kind == "wrong_id":
                items[0]["item_sha256"] = items[1]["item_sha256"]
            if kind == "batch_tag":
                obj["batch_sha256"] = "a" * 64
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                wire.validate(plan, *response(plan, obj))
        with self.assertRaises(ValueError):
            trial.run(
                self.db,
                plan,
                plan.key,
                confirm=lambda label, raw: "NO" if label == wire.BATCH else "YES",
                transport=lambda *a: self.fail("batch not approved"),
            )
        seen = []
        msg, receipt = response(plan, answer(plan))
        rec = trial.run(
            self.db,
            plan,
            plan.key,
            confirm=lambda label, raw: seen.append(label) or "YES",
            transport=lambda *a: (msg, receipt),
        )
        self.assertEqual(seen, ids + [wire.BATCH])
        self.assertEqual(len(rec["verdicts"]), 2)
        self.assertFalse(rec["adopted"])
        reversed_plan = wire.prepare(self.db, ids[::-1])
        with self.assertRaises(ValueError):
            trial.run(
                self.db,
                reversed_plan,
                reversed_plan.key,
                confirm=lambda *a: "YES",
                transport=lambda *a: self.fail("already used"),
            )
        # A separate single-item slot exists, but a shared reviewer thread is refused.
        msg2, rec2 = response(first, answer(first))
        result = trial.run(
            self.db,
            first,
            first.key,
            confirm=lambda *a: "YES",
            transport=lambda *a: (msg2, rec2 | {"thread_id": receipt["thread_id"]}),
        )
        self.assertEqual(result["outcome"], "THREAD_REUSE")

    def test_real_cli_preview_and_trial_decline(self):
        import os
        import subprocess
        import sys
        from pathlib import Path

        plan = self.ready()
        # Copy the closed, checkpointed database, leaving the fixture lock undisturbed.
        from ownerchef.store import state_root

        state = state_root(self.root / "readonly")
        (state / ".controller.lock").touch()
        copy = sqlite3.connect(state / "chef.sqlite3")
        self.db.backup(copy)
        copy.close()
        command = [
            sys.executable,
            "-B",
            "-m",
            "ownerchef",
            "--state",
            str(state),
            "project",
        ]

        def invoke(*args):
            return subprocess.run(
                [*command, *args],
                input="NO\n",
                text=True,
                capture_output=True,
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=30,
            )

        def files():
            return {
                p.name: digest(p.read_bytes()) for p in state.iterdir() if p.is_file()
            }

        before = files()
        check = invoke("inspect-job", self.job)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertTrue(json.loads(check.stdout)["read_only"])
        preview = invoke("review-preview", self.job)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["plan_sha256"], plan.key)
        self.assertEqual(files(), before)
        denied = invoke("review-trial", self.job, "--plan-sha256", plan.key)
        self.assertEqual(denied.returncode, 2)
        self.assertIn("REVIEW_V2_DECLINED", denied.stderr)

    def test_cli_approved_once_under_contention_and_reopen(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from ownerchef.store import state_root

        plan = self.ready()
        state = state_root(self.root / "cli-state")
        (state / ".controller.lock").touch()
        copy = sqlite3.connect(state / "chef.sqlite3")
        try:
            self.db.backup(copy)
        finally:
            copy.close()

        def invoke(action):
            return trial.cli(
                SimpleNamespace(
                    project_action=action,
                    state=str(state),
                    jobs=list(plan.jobs),
                    helper=[],
                    plan_sha256=plan.key,
                    id=self.job,
                )
            )

        def send(role, raw):
            # A second controller opening the state during dispatch cannot submit.
            with self.assertRaisesRegex(ValueError, "active controller"):
                invoke("review-trial")
            return response(plan, answer(plan))

        before = invoke("inspect-job")
        self.assertIsNone(invoke("review-preview")["trial"])
        with (
            patch(
                "ownerchef.model_connections.require_codex_profile",
                return_value="/tmp/mock",
            ),
            patch("ownerchef.codex_sol.CodexTransport") as provider,
            patch("sys.stdin", io.StringIO("YES\n")),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            provider.return_value.side_effect = send
            result = invoke("review-trial")
            self.assertEqual(result["outcome"], "RECEIPTED")
            self.assertFalse(result["adopted"])
            self.assertEqual(invoke("review-preview")["trial"], result)
            self.assertEqual(invoke("inspect-job"), before)
            with self.assertRaisesRegex(ValueError, "ATTEMPT_USED"):
                invoke("review-trial")
            provider.return_value.authenticate.assert_called_once()
            provider.return_value.assert_called_once_with(plan.role, plan.raw)

    def test_stale_response_is_not_adopted(self):
        plan = self.ready()

        def change(*args):
            (self.repo / "calc.py").write_text("updated")
            return response(plan, answer(plan))

        result = trial.run(
            self.db, plan, plan.key, confirm=lambda *a: "YES", transport=change
        )
        self.assertEqual(result["outcome"], "STALE")
        self.assertFalse(result["adopted"])

    def test_exact_utf8_limit(self):
        from dataclasses import replace
        from ownerchef.project_sol import _check_packet

        plan = self.ready()
        body = json.loads(plan.raw)
        body["goal"] = "테스트🦭"
        for size in [11999, 12000, 12001]:
            raw = canonical(
                body | {"goal": body["goal"] + "x" * (size - len(canonical(body)))}
            )
            self.assertEqual(len(raw), size)
            sample = replace(plan, raw=raw)
            self.assertEqual(sample.summary()["remaining_bytes"], 12000 - size)
            if size <= 12000:
                _check_packet(raw)
            else:
                with self.assertRaisesRegex(ValueError, "CODEX_INPUT_LIMIT"):
                    trial.run(
                        self.db, sample, sample.key, confirm=lambda *a: self.fail()
                    )

    def test_prompt_sent_matches_bound_role(self):
        plan = self.ready()
        from unittest.mock import MagicMock

        sender = object.__new__(codex_sol.CodexTransport)
        sender.executable, sender.env, sender.cancelled = "/tmp/mock", {}, None
        with (
            patch.object(codex_sol, "_process", return_value=(0, b"", b"")) as process,
            patch.object(
                codex_sol, "EventStream", return_value=MagicMock(finish=lambda: "ok")
            ),
        ):
            with patch.object(sender, "_receipt", return_value={}):
                _, receipt = sender(plan.role, plan.raw)
                self.assertEqual(receipt["request_sha256"], plan.request_hash)
        self.assertEqual(
            process.call_args.kwargs["payload"],
            plan.prompt.encode() + b"\n\n" + plan.raw,
        )


class HelperTests(unittest.TestCase):
    def closure(self, src, candidate=None, *, missing=False, stale=False):
        from ownerchef.project_review_helpers import extract
        import ast

        call = b"from .helpers import check\ndef use(x): return check(x)\n"
        helper = src.encode()
        decl = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef))
        row = {
            "path": "pkg/helpers.py",
            "kind": "related_export",
            "line": decl.lineno,
            "text": "def check(x)",
            "source_sha256": digest(helper),
        }
        ctx = {
            "path": "pkg/user.py",
            "function": "use",
            "dependency_context": {
                "version": "v1",
                "declarations": [] if missing else [row],
            },
        }
        files = {"pkg/helpers.py": helper}
        return extract(
            "check", ctx, call, candidate or call, files, {} if stale else files
        )

    def test_direct_helper_and_generator_dependencies(self):
        src = "import re\ndef check(x): return any(re.match('a', y) for y in x)\n"
        h = self.closure(src)
        self.assertEqual(h["imports"], ["import re"])
        self.assertEqual(h["builtin_leaves"], ["any"])
        self.assertEqual(h["body_sha256"], digest(h["body"].encode()))

    def test_ambiguous_dynamic_unknown_or_stale_refused(self):
        src = "def check(x): return len(x)\n"
        for prefix in (
            "len = 2\n",
            "flag = unknown()\n",
            "from y import *\n",
            "def check(x): return 0\n",
            "@decorated\n",
        ):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                self.closure(prefix + src)
        for opts in (
            {"missing": True},
            {"stale": True},
            {
                "candidate": b"from .helpers import check\ndef use(check): return check(1)"
            },
        ):
            with self.assertRaises(ValueError):
                self.closure(src, **opts)
        with self.assertRaises(ValueError):
            self.closure("def check(x): return any(other(a) for a in x)")

    def test_cache_fields(self):
        fields = dict(
            input_tokens=10,
            cached_input_tokens=7,
            cache_write_input_tokens=5,
            output_tokens=3,
        )
        self.assertIsNone(wire.usage_summary(fields)["input_excluding_cache_read"])
        self.assertEqual(
            wire.usage_summary(fields | {"cache_write_input_tokens": 1})[
                "output_tokens"
            ],
            3,
        )
