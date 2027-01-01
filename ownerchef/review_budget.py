"""Local, optional limits for the v2 review experiment, in integer micro-units."""

from . import codex_sol, project_sol
from .real_document import canonical, digest

FIELDS = (
    "max_calls",
    "total_micros",
    "job_micros",
    "reserve_micros",
    "input_per_million",
    "cached_per_million",
    "output_per_million",
)
TABLE = "CREATE TABLE review_budget_v1 (id INTEGER PRIMARY KEY CHECK(id=1), policy TEXT NOT NULL, seal TEXT NOT NULL)"


def check(ok, reason="INVALID"):
    if not ok:
        raise ValueError("REVIEW_BUDGET_" + reason)


def _exists(db, name):
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def _valid(p):
    check(type(p) is dict and set(p) == set(FIELDS))
    check(all(type(p[k]) is int and 0 <= p[k] <= 10**15 for k in FIELDS))
    check(0 < p["reserve_micros"] <= p["job_micros"] <= p["total_micros"])
    check(
        0 < p["max_calls"] <= 100000
        and p["input_per_million"]
        and p["output_per_million"]
    )


def policy(db):
    if not _exists(db, "review_budget_v1"):
        return None
    row = db.execute("SELECT policy,seal FROM review_budget_v1 WHERE id=1").fetchone()
    check(row and digest(row[0].encode()) == row[1], "SEAL")
    p = project_sol._decode(row[0])
    _valid(p)
    return p


def tag(db):
    p = policy(db)
    return digest(canonical(p)) if p else None


def install(db, p):
    _valid(p)
    with db:
        db.execute("BEGIN IMMEDIATE")
        check(not _exists(db, "review_budget_v1"), "ALREADY_SET")
        check(
            not _exists(db, "review_v2_runs")
            or not db.execute("SELECT 1 FROM review_v2_runs LIMIT 1").fetchone(),
            "EXISTING_RUNS",
        )
        db.execute(TABLE)
        data = canonical(p)
        db.execute(
            "INSERT INTO review_budget_v1 VALUES(1,?,?)", (data.decode(), digest(data))
        )
    return report(db)


def price(p, usage):
    check(codex_sol.valid_usage(usage), "USAGE")
    cached = usage["cached_input_tokens"]
    if cached + usage.get("cache_write_input_tokens", 0) > usage["input_tokens"]:
        return None
    # Cached reads already belong to input. Cache writes use the regular input rate.
    cost = (
        (usage["input_tokens"] - cached) * p["input_per_million"]
        + cached * p["cached_per_million"]
        + usage["output_tokens"] * p["output_per_million"]
    )
    return (cost + 999999) // 1000000


def report(db, jobs=()):
    p = policy(db)
    if p is None:
        return {"enabled": False}
    charges = {}
    used = held = calls = unsettled = overruns = 0
    if _exists(db, "review_v2_runs"):
        slots = {}
        for plan, job in db.execute("SELECT plan,job FROM review_v2_slots"):
            slots.setdefault(plan, []).append(job)
        for plan, packet, thread, data, seal in db.execute(
            "SELECT plan,packet,thread,record,record_sha256 FROM review_v2_runs"
        ):
            members = slots.pop(plan, [])
            check(1 <= len(members) <= 4 and len(members) == len(set(members)), "SLOTS")
            calls += 1
            amount = None
            if data is not None:
                check(digest(data.encode()) == seal, "RECORD")
                record = project_sol._decode(data)
                check(type(record) is dict and record.get("plan") == plan, "RECORD")
                if "receipt" in record:
                    receipt = record["receipt"]
                    check(
                        project_sol._receipt_ok(receipt, packet, complete=True)
                        and receipt["thread_id"] == thread,
                        "RECEIPT",
                    )
                    amount = price(p, receipt["usage"])
            if amount is None:
                held += p["reserve_micros"]
                amount = p["reserve_micros"]
                unsettled += 1
            else:
                used += amount
                overruns += int(amount > p["reserve_micros"])
            # One global charge. Each participating job must independently cover the call.
            for job in members:
                charges[job] = charges.get(job, 0) + amount
        check(not slots, "SLOTS")
    remaining = p["total_micros"] - used - held
    reasons = []
    if calls >= p["max_calls"]:
        reasons.append("CALLS")
    if unsettled:
        reasons.append("UNSETTLED")
    if overruns:
        reasons.append("OVERRUN")
    if remaining < p["reserve_micros"]:
        reasons.append("TOTAL")
    if any(charges.get(j, 0) + p["reserve_micros"] > p["job_micros"] for j in jobs):
        reasons.append("JOB")
    return dict(
        enabled=True,
        policy=p,
        policy_sha256=digest(canonical(p)),
        calls=calls,
        charged_micros=used,
        held_micros=held,
        remaining_micros=remaining,
        job_exposure_micros=charges,
        unsettled=unsettled,
        overruns=overruns,
        blocking_reasons=reasons,
    )


def admit(db, plan):
    check(plan.budget_sha256 == tag(db), "CHANGED")
    reasons = report(db, plan.jobs).get("blocking_reasons", [])
    if reasons:
        check(False, reasons[0])


def configure(sub):
    sub.add_parser("review-budget", help="read v2 limits and receipt-based exposure")
    cmd = sub.add_parser(
        "review-budget-set",
        help="set fixed limits before the first v2 trial in this state",
    )
    for key in FIELDS:
        cmd.add_argument("--" + key.replace("_", "-"), type=int, required=True)
