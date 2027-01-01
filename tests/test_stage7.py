"""Review cost limits, old receipt compatibility and offline delegation controls."""

from dataclasses import replace
import json
import shutil
import unittest
import test_project_delegate as hand
import test_review_v2 as v2
from ownerchef import review_budget as budget, delegation_control as ctl
from ownerchef import project_review_protocol as wire, project_review_trial as trial
from ownerchef.real_document import canonical, digest
from ownerchef.store import connect, locked

CONFIG = dict(
    max_calls=4,
    total_micros=50,
    job_micros=25,
    reserve_micros=15,
    input_per_million=1000000,
    cached_per_million=0,
    output_per_million=2000000,
)


class Budget(unittest.TestCase):
    setUp = v2.TrialTests.setUp
    proposal = v2.TrialTests.proposal
    _tested = v2.TrialTests._tested
    ready = v2.TrialTests.ready

    def play(self, p, transport=None):
        return trial.run(
            self.db,
            p,
            p.key,
            confirm=lambda *_: "YES",
            transport=transport or (lambda *_: v2.response(p, v2.answer(p))),
        )

    def test_cached_reads_and_reasoning(self):
        usage = dict(
            input_tokens=7,
            cached_input_tokens=3,
            output_tokens=4,
            reasoning_output_tokens=2,
        )
        self.assertEqual(budget.price(CONFIG, usage), 12)
        self.assertEqual(budget.price(CONFIG | {"cached_per_million": 1}, usage), 13)
        self.assertIsNone(budget.price(CONFIG, usage | {"cache_write_input_tokens": 5}))

    def test_limits_and_seal(self):
        for p in [
            dict(reserve_micros=-1),
            dict(job_micros=51),
            dict(max_calls=True),
            dict(output_per_million=0),
        ]:
            with self.assertRaises(ValueError):
                budget.install(self.db, CONFIG | p)
        budget.install(self.db, CONFIG)
        with self.assertRaisesRegex(ValueError, "ALREADY_SET"):
            budget.install(self.db, CONFIG)
        with self.db:
            self.db.execute("UPDATE review_budget_v1 SET policy='{}'")
        with self.assertRaisesRegex(ValueError, "SEAL"):
            budget.report(self.db)

    def test_budget_changes_approval_and_call_limit(self):
        old = self.ready()
        budget.install(self.db, CONFIG | dict(max_calls=1))
        p = wire.prepare(self.db, old.jobs)
        self.assertNotEqual(old.key, p.key)
        with self.assertRaisesRegex(ValueError, "CHANGED"):
            self.play(old)
        self.play(p)
        info = budget.report(self.db)
        self.assertEqual(info["charged_micros"], 12)
        self.assertEqual(info["blocking_reasons"], ["CALLS"])
        with self.assertRaisesRegex(ValueError, "CALLS"):
            budget.admit(self.db, p)

    def test_job_total_reservation_and_overrun(self):
        budget.install(self.db, CONFIG | dict(total_micros=25))
        p = self.ready()
        self.play(p)
        self.assertEqual(
            budget.report(self.db, p.jobs)["blocking_reasons"], ["TOTAL", "JOB"]
        )
        with self.assertRaisesRegex(ValueError, "TOTAL"):
            budget.admit(self.db, p)
        with self.db:
            self.db.execute("UPDATE review_v2_runs SET record='{}'")
        with self.assertRaisesRegex(ValueError, "RECORD"):
            budget.report(self.db)

    def test_batch_counts_once_global_each_job_guarded(self):
        budget.install(self.db, CONFIG)
        first = self.ready()
        clone = self.root / "second"
        shutil.copytree(self.repo, clone)
        self.repo = clone
        second = self.ready()
        p = wire.prepare(self.db, first.jobs + second.jobs)
        self.play(p)
        r = budget.report(self.db)
        self.assertEqual((r["calls"], r["charged_micros"]), (1, 12))
        self.assertEqual(r["job_exposure_micros"], dict.fromkeys(p.jobs, 12))
        with self.assertRaisesRegex(ValueError, "BUDGET_JOB"):
            self.play(first, lambda *_: self.fail("overspent"))
        self.assertEqual(budget.report(self.db)["calls"], 1)

    def test_overrun_freezes_dispatch(self):
        budget.install(self.db, CONFIG | dict(reserve_micros=10))
        self.play(self.ready())
        self.assertEqual(budget.report(self.db)["blocking_reasons"], ["OVERRUN"])

    def test_crash_preserves_reservation(self):
        budget.install(self.db, CONFIG)

        def crash(*_):
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.play(self.ready(), crash)
        info = budget.report(self.db)
        self.assertEqual((info["held_micros"], info["unsettled"]), (15, 1))
        self.assertEqual(info["blocking_reasons"], ["UNSETTLED"])

    def test_legacy_prompt_reopens(self):
        p = self.ready()
        self.assertIn("intentionally different", p.prompt)
        legacy = replace(p, prompt=wire.LEGACY_PROMPTS[p.role])
        self.db.executescript(trial.SCHEMA)
        trial._reserve(self.db, legacy)
        msg, receipt = v2.response(legacy, v2.answer(legacy))
        trial._finish(
            self.db, legacy, dict(response=msg, receipt=receipt), receipt["thread_id"]
        )
        check = wire.prepare(self.db, p.jobs)
        self.assertEqual(check.key, legacy.key)
        self.assertFalse(trial.read(self.db, check)["adopted"])
        with self.assertRaisesRegex(ValueError, "EXISTING_RUNS"):
            budget.install(self.db, CONFIG)


class Delegation(unittest.TestCase):
    setUp = hand.DelegateTests.setUp
    cli = hand.DelegateTests.cli
    open = hand.DelegateTests.open
    response = hand.DelegateTests.response
    worker = hand.DelegateTests.worker
    submit = hand.DelegateTests.submit

    def attempt(self, v):
        r = self.cli("delegate-inspect", v["id"])
        self.assertTrue(r["read_only"])
        return v["id"] + "=" + r["attempt_sha256"]

    def test_group_atomic_cancel_and_stale(self):
        a, b = self.open(), self.open()
        left, right = self.attempt(a), self.attempt(b)
        fresh = self.cli("delegate-renew", right)
        self.assertFalse(fresh["dispatched"])
        self.cli("delegate-cancel", left, right, code=2)
        self.assertEqual(self.attempt(a), left)
        self.submit(b, self.worker(b), code=2)
        result = self.cli("delegate-cancel", left, self.attempt(fresh))
        self.assertFalse(result["remote_termination_confirmed"])
        self.assertEqual(len(result["jobs"]), 2)
        self.submit(a, self.worker(a), code=2)
        self.cli("delegate-renew", left, code=2)
        self.assertEqual(self.cli("delegate-inspect", b["id"])["status"], "CANCELLED")

    def test_recover_expired_review_preserves_proposal(self):
        a = self.open()
        review = self.submit(a, self.worker(a))
        token = self.attempt(review)
        with locked(self.state), connect(self.state) as db, db:
            db.execute("UPDATE project_delegations SET expires=0")
        info = self.cli("delegate-inspect", a["id"])
        self.assertTrue(info["expired"])
        self.assertEqual(info["status"], "WAITING_REVIEW")
        self.cli("delegate-status", a["id"], code=2)
        new = self.cli("delegate-renew", token)
        self.assertEqual(new["envelope"]["change"], review["envelope"]["change"])
        result = {
            "candidate_sha256": review["envelope"]["candidate_sha256"],
            "verdict": "PASS",
        }
        self.submit(review, self.response(review, result), code=2)
        self.assertEqual(
            self.submit(new, self.response(new, result))["status"], "WAITING_APPROVAL"
        )
        self.assertEqual(list(self.output.iterdir()), [])

    def test_snapshot_change_prevents_renew_not_cancellation(self):
        a = self.open()
        key = self.attempt(a)
        (self.repo / "calc.py").write_text("def total(a,b): return 1\n")
        self.cli("delegate-renew", key, code=2)
        self.cli("delegate-openclaw-export", a["id"], code=2)
        self.assertEqual(self.cli("delegate-cancel", key)["status"], "CANCELLED")

    def test_gateway_roundtrip_proposal_only(self):
        a = self.open()
        export = self.cli("delegate-openclaw-export", a["id"])
        self.assertFalse(export["dispatched"])
        self.assertNotIn("UNSELECTED_SENTINEL", export["message"])
        self.assertEqual(export["message_sha256"], digest(export["message"].encode()))
        template = json.loads(export["message"].split("\n", 1)[1])["response_template"]
        self.assertEqual(template, a["response_template"])
        data = canonical(
            dict(
                status="ok",
                runId="test-1",
                result=dict(payloads=[dict(text=json.dumps(self.worker(a)))], meta={}),
            )
        )
        result = self.cli("delegate-openclaw-import", a["id"], body=data)
        self.assertEqual(result["status"], "WAITING_REVIEW")
        self.assertFalse(result["execution_authority"])
        self.cli("delegate-openclaw-import", a["id"], body=data, code=2)
        self.cli("delegate-openclaw-export", a["id"], code=2)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_gateway_strict(self):
        valid = dict(text='{"phase":"worker"}')
        outer = dict(status="ok", runId="r", result=dict(payloads=[valid]))
        for change in (
            dict(status="in_flight"),
            dict(error="failed"),
            dict(result=dict(payloads=[valid, valid])),
            dict(result=dict(payloads=[valid | dict(isError=True)])),
            dict(result=dict(payloads=[valid], meta=dict(aborted=True))),
            dict(result=dict(payloads=[valid], acceptedSessionSpawns=[{}])),
            dict(result=dict(payloads=[dict(text='{"phase":"review"}')])),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ctl.decode_openclaw(canonical(outer | change))
        for raw in (b'{"status":"ok","status":"error"}', b"x" * 65537, b"\xff"):
            with self.assertRaises(ValueError):
                ctl.decode_openclaw(raw)

    def test_budget_real_cli(self):
        args = []
        for key, value in CONFIG.items():
            args.extend(["--" + key.replace("_", "-"), str(value)])
        p = self.cli("review-budget-set", *args)
        self.assertTrue(p["enabled"])
        self.assertEqual(self.cli("review-budget"), p)
        self.cli("review-budget-set", *args, code=2)
