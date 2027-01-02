"""Explicit, one-shot review experiment. The project verdict never changes."""

import json
from pathlib import Path
import sqlite3
import sys

from . import codex_sol, project_sol, project_work, project_review_protocol as wire
from .real_document import canonical, digest
from . import review_budget as budget
from .project_review_protocol import require

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_v2_runs(
 plan TEXT PRIMARY KEY, packet TEXT NOT NULL, prompt TEXT NOT NULL,
 thread TEXT UNIQUE, record TEXT, record_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS review_v2_slots(
 job TEXT NOT NULL REFERENCES project_jobs(id), role TEXT NOT NULL, position INTEGER NOT NULL,
 plan TEXT NOT NULL REFERENCES review_v2_runs(plan), item TEXT NOT NULL,
 PRIMARY KEY(job,role), UNIQUE(plan,position)
);
"""


def inspect_job(db, job):
    row = project_work._row(db, job)
    project_work._plan(row)
    return {
        "id": job,
        "status": row["status"],
        "reason": row["reason"],
        "copy_receipt_present": row["receipt"] is not None,
        "test_receipt_present": row["test_receipt"] is not None,
        "execution_authority": False,
        "read_only": True,
    }


def _slots(plan):
    return [
        (job, plan.role, pos, plan.key, digest(canonical(body)))
        for pos, (job, body) in enumerate(zip(plan.jobs, plan.reviews(), strict=True))
    ]


def _ensure_current(db, plan):
    require(wire.prepare(db, plan.jobs, plan.helpers, deterministic=plan.guard is not None) == plan, "CHANGED")


def _reserve(db, plan):
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            budget.admit(db, plan)
            db.execute(
                "INSERT INTO review_v2_runs(plan,packet,prompt) VALUES(?,?,?)",
                (plan.key, digest(plan.raw), digest(plan.prompt.encode())),
            )
            db.executemany(
                "INSERT INTO review_v2_slots VALUES(?,?,?,?,?)", _slots(plan)
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("REVIEW_V2_ATTEMPT_USED") from exc


def _failure(plan, reason):
    return {
        "status": "BLOCKED",
        "outcome": reason,
        "plan_sha256": plan.key,
        "adopted": False,
        "execution_authority": False,
        "verdicts": None,
    }


def read(db, plan):
    if plan.local_hold() is not None:
        _ensure_current(db,plan)
        return plan.local_hold()
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_v2_runs'"
    ).fetchone()
    if not exists:
        return None
    row = db.execute(
        "SELECT packet,prompt,thread,record,record_sha256 FROM review_v2_runs WHERE plan=?",
        (plan.key,),
    ).fetchone()
    if row is None:
        for job in plan.jobs:
            prior = db.execute(
                "SELECT plan FROM review_v2_slots WHERE job=? AND role=?",
                (job, plan.role),
            ).fetchone()
            if prior is not None:
                return _failure(plan, "ATTEMPT_USED")
        return None
    slots = db.execute(
        "SELECT job,role,position,plan,item FROM review_v2_slots WHERE plan=? ORDER BY position",
        (plan.key,),
    ).fetchall()
    packet, prompt, thread, encoded, seal = row
    require(
        [tuple(s) for s in slots] == _slots(plan)
        and packet == digest(plan.raw)
        and prompt == digest(plan.prompt.encode()),
        "LEDGER",
    )
    if encoded is None:
        require(thread is None and seal is None, "LEDGER")
        return _failure(plan, "UNKNOWN")
    require(type(encoded) is str and digest(encoded.encode()) == seal, "LEDGER")
    record = project_sol._decode(encoded)
    require(type(record) is dict and record.get("plan") == plan.key, "LEDGER")
    if "error" in record:
        require(
            record["error"] in ("UNKNOWN", "INVALID_RESPONSE", "STALE", "THREAD_REUSE"),
            "LEDGER",
        )
        failure = _failure(plan, record["error"])
        if "receipt" in record:
            require(set(record) == {"plan", "error", "receipt"}, "LEDGER")
            wire.check_receipt(plan, record["receipt"])
            require(record["receipt"]["thread_id"] == thread, "LEDGER")
            failure["usage"] = wire.usage_summary(record["receipt"]["usage"])
        else:
            require(set(record) == {"plan", "error"} and thread is None, "LEDGER")
        return failure
    require(set(record) == {"plan", "receipt", "response"}, "LEDGER")
    _ensure_current(db, plan)
    receipt = record["receipt"]
    verdicts = wire.validate(plan, record["response"], receipt)
    require(receipt["thread_id"] == thread, "LEDGER")
    return {
        "status": "EXPERIMENT_ONLY",
        "outcome": "RECEIPTED",
        "plan_sha256": plan.key,
        "adopted": False,
        "execution_authority": False,
        "verdicts": verdicts,
        "elapsed_ns": receipt["ended_ns"] - receipt["started_ns"],
        "usage": wire.usage_summary(receipt["usage"]),
    }


def _finish(db, plan, fields, thread=None):
    data = canonical({"plan": plan.key, **fields})
    with db:
        result = db.execute(
            "UPDATE review_v2_runs SET thread=?,record=?,record_sha256=? "
            "WHERE plan=? AND record IS NULL AND packet=? AND prompt=?",
            (
                thread,
                data.decode(),
                digest(data),
                plan.key,
                digest(plan.raw),
                digest(plan.prompt.encode()),
            ),
        )
        require(result.rowcount == 1, "STALE_RESERVATION")


def run(db, plan, stamp, *, confirm, transport=None, state=None):
    require(stamp == plan.key, "APPROVAL_SCOPE")
    if plan.guard is None:
        # Preserve legacy exception precedence and receipt semantics.
        project_sol._check_packet(plan.raw)
    _ensure_current(db, plan)
    if plan.local_hold() is not None:
        # Local deterministic receipt: no budget, consent, model attempt or slot.
        return plan.local_hold()
    if plan.guard is not None:
        project_sol._check_packet(plan.raw)
    require(read(db, plan) is None, "ATTEMPT_USED")
    budget.admit(db, plan)
    if plan.role == wire.BATCH:
        for job, body in zip(plan.jobs, plan.reviews(), strict=True):
            require(confirm(job, canonical(body)) == "YES", "DECLINED")
    require(confirm(plan.role, plan.raw) == "YES", "DECLINED")
    _ensure_current(db, plan)
    require(not db.in_transaction, "OPEN_TRANSACTION")
    db.executescript(SCHEMA)
    _reserve(db, plan)
    # A crash after reservation intentionally leaves UNKNOWN. Never auto-resend.
    error = "UNKNOWN"
    thread = None
    try:
        if transport is None:
            from .model_connections import require_codex_profile

            executable = require_codex_profile(state)
            require(
                not any(
                    Path(root) in Path(executable).resolve().parents
                    for root in plan.roots
                ),
                "EXECUTABLE",
            )
            transport = codex_sol.CodexTransport(executable, source=Path(plan.roots[0]))
            transport.authenticate()
            require(require_codex_profile(state) == executable, "PROFILE_CHANGED")
        error = "STALE"
        _ensure_current(db, plan)
        error = "UNKNOWN"
        message, receipt = transport(plan.role, plan.raw)
        error = "INVALID_RESPONSE"
        wire.check_receipt(plan, receipt)
        thread = receipt["thread_id"]
        wire.validate(plan, message, receipt)
        error = "STALE"
        _ensure_current(db, plan)
        fields = {"receipt": receipt, "response": message}
    except (ValueError, OSError, RecursionError, TypeError):
        fields = {"error": error}
        if thread is not None:
            fields["receipt"] = receipt
    try:
        _finish(db, plan, fields, thread)
    except sqlite3.IntegrityError:
        _finish(db, plan, {"error": "THREAD_REUSE"})
    return read(db, plan)


def configure(sub):
    budget.configure(sub)
    p = sub.add_parser(
        "inspect-job", help="read stored project state without recovery or execution"
    )
    p.add_argument("id")
    for cmd, help_text in (
        ("review-preview", "offline v2 packet budget and trial status"),
        ("review-trial", "explicit one-call non-adopting Codex v2 trial"),
    ):
        p = sub.add_parser(cmd, help=help_text)
        p.add_argument("jobs", nargs="+", metavar="JOB")
        p.add_argument("--deterministic",action="store_true",help="hold incomplete context before any model call")
        p.add_argument(
            "--helper",
            action="append",
            default=[],
            metavar="JOB=NAME",
            help="one explicitly selected directly imported helper per job",
        )
        if cmd == "review-trial":
            p.add_argument("--plan-sha256", required=True)


def cli(args):
    from . import handoff, store

    try:
        if args.project_action == "review-budget":
            with handoff.read_database(args.state) as (db, _):
                return budget.report(db)
        if args.project_action == "review-budget-set":
            root = store.state_root(args.state, create=True)
            with store.locked(root), store.connect(root) as db:
                return budget.install(db, {k: getattr(args, k) for k in budget.FIELDS})
        if args.project_action == "inspect-job":
            with handoff.read_database(args.state) as (db, _):
                return inspect_job(db, args.id)
        helpers = {}
        for pair in args.helper:
            job, _, name = pair.partition("=")
            require(
                job in args.jobs and job not in helpers and name.isidentifier(),
                "HELPER",
            )
            helpers[job] = name
        selected = [helpers.get(job) for job in args.jobs]
        if args.project_action == "review-preview":
            with handoff.read_database(args.state) as (db, _):
                plan = wire.prepare(db, args.jobs, selected, deterministic=getattr(args,"deterministic",False))
                summary = plan.summary() | {"trial": read(db, plan)}
                if plan.budget_sha256:
                    summary["budget"] = budget.report(db, plan.jobs)
                    reasons = summary["budget"]["blocking_reasons"]
                    if reasons and summary["trial"] is None and not summary["reason"]:
                        summary.update(
                            status="BLOCKED", reason="REVIEW_BUDGET_" + reasons[0]
                        )
                return summary
        require(args.project_action == "review-trial", "ACTION")
        if getattr(args,"deterministic",False):
            # Held trials are pure read-only operations; avoid schema changes.
            with handoff.read_database(args.state) as (db,_):
                plan=wire.prepare(db,args.jobs,selected,deterministic=True)
                require(plan.key==args.plan_sha256,"APPROVAL_SCOPE")
                if plan.local_hold() is not None:
                    return plan.local_hold()
        root = store.state_root(args.state, create=False)
        with store.locked(root), store.connect(root) as db:
            plan = wire.prepare(db, args.jobs, selected, deterministic=getattr(args,"deterministic",False))
            require(plan.key == args.plan_sha256, "APPROVAL_SCOPE")
            print(
                "One external Codex call, "
                + codex_sol.MODEL
                + ", medium. No retry or adoption. "
                "All listed items will share one model context. Approve only if sharing is permitted. "
                "Review the exact data and role instructions below.",
                file=sys.stderr,
            )
            if plan.budget_sha256:
                print(
                    json.dumps(budget.report(db, plan.jobs)["policy"]), file=sys.stderr
                )
            print(plan.prompt, file=sys.stderr)

            def confirm(label, raw):
                print(label, digest(raw), file=sys.stderr)
                for line in list(project_sol.consent_lines((raw,)))[1:]:
                    print(line, file=sys.stderr)
                print("Type YES: ", end="", flush=True, file=sys.stderr)
                return sys.stdin.readline(16).removesuffix("\n")

            return run(db, plan, args.plan_sha256, confirm=confirm, state=args.state)
    except (
        sqlite3.Error,
        KeyError,
        IndexError,
        TypeError,
        RecursionError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("REVIEW_V2_INVALID_STATE") from exc
