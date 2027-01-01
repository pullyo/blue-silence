"""Read-only, bounded overview of committed local controller records.

Do not call controller status methods here: some repair state on read.
"""
import argparse
import json
import sqlite3
import sys
import time

from .contracts import digest, identifier
from .handoff import read_database

# Never echo arbitrary reasons: exception messages can contain paths or secrets.
_REASONS = {
    "NO_CHANNEL", "OPERATOR_PAUSED", "STALE_OBSERVATION", "APPROVAL_EXPIRED",
    "PLAN_MISMATCH", "RECEIPT_MISMATCH", "ARTIFACT_MISMATCH",
    "UNRECEIPTED_EXECUTION", "USER_CANCELLED", "MCP_CALL_FAILED",
    "ARTIFACT_OR_SOURCE_MISMATCH", "SKILL_CHANGED", "STALE_PROJECT_SNAPSHOT",
    "COPY_VERIFICATION_FAILED", "TEST_PREFLIGHT_FAILED",
    "TEST_INTERRUPTED", "TEST_RECEIPT_MISMATCH", "TEST_EXECUTION_OR_ARTIFACT_FAILED", "INVALID_CARD_RECEIPT",
    "DOCUMENT_EXECUTION_FAILED", "AGENT_EXECUTION_FAILED", "PREFLIGHT_FAILED",
    "MCP_CONFIG_CHANGED", "MCP_DESCRIPTOR_CHANGED", "TOOL_BINDING_MISMATCH",
    "PRIOR_CHANGED", "INDEPENDENT_VERIFICATION_FAILED",
    "DOCUMENT_VERIFICATION_FAILED", "DOCUMENT_BINDING_MISMATCH",
    "exact-call approval required", "no dependency-ready card",
    "unfinished execution intent; no automatic replay",
    "verification failed after one repair",
    "all mock providers cooling down; run resume later",
    "frozen snapshot missing", "frozen snapshot does not match the current artifact",
    "existing result differs from snapshot",
    "CODEX_SCHEDULER_PROTOCOL_ERROR", "CODEX_SCHEDULER_UNAVAILABLE",
    "CODEX_SCHEDULER_UNSAFE_PATH", "CODEX_SCHEDULER_WORKER_ERROR",
    "CODEX_SCHEDULER_WORKER_INCOMPLETE", "CODEX_MALFORMED_PROPOSAL",
    "CODEX_CLARIFICATION_REQUIRED", "CODEX_ONE_REPLACEMENT_REQUIRED",
    "CODEX_SCOPE_DENIED", "CODEX_INVALID_REPLACEMENT", "CODEX_POTENTIAL_SECRET", "CODEX_UNRESOLVED_GLOBAL", "CODEX_PREFLIGHT_REVIEW_REQUIRED",
}
_STATUS = {
    "QUEUED", "RUNNING", "WAITING_APPROVAL", "PAUSED", "BLOCKED",
    "FAILED", "VERIFIED", "CANCELLED", "REJECTED", "READY_TO_VERIFY",
    "VERIFYING", "VERIFIED_STRUCTURE", "COMPLETED_READ_ONLY",
    "COMPLETED_UNVERIFIED", "VERIFIED_COPY", "TEST_RUNNING", "TESTS_PASSED",
    "TESTS_FAILED", "TESTS_UNVERIFIED", "PAUSED_BEFORE_EDIT", "PAUSED_BEFORE_TEST",
}
_IN_FLIGHT = {"RUNNING", "VERIFYING", "TEST_RUNNING"}
_TABLES = (
    ("synthetic", "jobs"), ("document", "document_jobs"),
    ("agent", "agent_jobs"), ("project", "project_jobs"), ("mcp", "mcp_calls"),
)
_MAX_JOBS = 200
_MAX_TICKETS = 64


def _status(value):
    if not isinstance(value, str) or value not in _STATUS:
        raise ValueError("unrecognized stored status")
    return value


def _reason(value):
    if value is None:
        return None
    if isinstance(value, str) and value in _REASONS:
        return value
    return "Detail omitted (unclassified or potentially sensitive)"


def _approval(expiry, now, consumed=False):
    if consumed:
        return "consumed (recorded)"
    if type(expiry) not in (int, float) or not 0 <= expiry < float("inf"):
        raise ValueError("invalid approval expiry")
    return "expired (recorded)" if expiry <= now else "pending (recorded)"


def _synthetic(db, row, now):
    # The contract owns the card list. Only IDs and progress are displayed.
    contract = json.loads(row["spec"])
    if digest(contract) != row["spec_hash"] or contract["id"] != row["id"]:
        raise ValueError("contract mismatch")
    cards = contract["cards"]
    ids = [identifier(card["id"]) for card in cards]
    done = json.loads(row["done"])
    if (len(ids) > _MAX_TICKETS or len(ids) != len(set(ids)) or
            not isinstance(done, list) or len(done) != len(set(done)) or not set(done) <= set(ids)):
        raise ValueError("invalid card progress")
    attempts = {}
    unresolved = False
    for a in db.execute("SELECT card,receipt IS NULL AS missing FROM attempts WHERE job=? ORDER BY seq",
                        (row["id"],)):
        if a["card"] not in ids:
            raise ValueError("unknown attempt card")
        attempts[a["card"]] = attempts.get(a["card"], 0) + 1
        unresolved |= bool(a["missing"])
    tickets = [{"id": c, "status": "PREPARED" if c in done else "NOT_PREPARED",
                "attempts": attempts.get(c, 0)} for c in ids]
    approval = None
    if row["status"] == "WAITING_APPROVAL":
        records = db.execute("""SELECT a.approved_at IS NOT NULL AS approved,
            a.consumed_at IS NOT NULL AS consumed, l.status AS lease_status, l.expires_at
            FROM exact_approvals a LEFT JOIN notification_leases l ON a.id=l.id AND a.job=l.job
            WHERE a.job=? AND a.consumed_at IS NULL""", (row["id"],)).fetchall()
        states = []
        for grant in records:
            if grant["lease_status"] not in {"PENDING", "DELIVERED", "CANCELLED", None}:
                raise ValueError("unknown lease status")
            if grant["lease_status"] in {"PENDING", "DELIVERED"}:
                state = _approval(grant["expires_at"], now)
                states.append("approved (recorded)" if grant["approved"] and state.startswith("pending") else state)
        approval = ", ".join(sorted(set(states))) or "preview required (recorded)"
    return tickets, approval, unresolved


def _other(db, kind, row, now):
    tickets = []
    table = {"agent": "agent_steps", "document": "document_cards"}.get(kind)
    if table:
        records = db.execute(f"SELECT ordinal,status FROM {table} WHERE job=? ORDER BY ordinal LIMIT ?",
                             (row["id"], _MAX_TICKETS + 1)).fetchall()
        if len(records) > _MAX_TICKETS or [r["ordinal"] for r in records] != list(range(len(records))):
            raise ValueError("invalid stored ticket order")
        tickets = [{"id": str(r["ordinal"] + 1), "status": _status(r["status"])} for r in records]
    approval = None
    if row["status"] == "WAITING_APPROVAL":
        if kind == "project":
            approval = _approval(row["expires"], now)
        else:
            approval = _approval(row["expires_at"], now, row["consumed_at"] is not None)
    elif kind == "project" and row["status"] == "VERIFIED_COPY":
        approval = "test " + _approval(row["test_expires"], now)
    return tickets, approval, False


def overview(state, job_id=None):
    """Return stored data only; no artifact verification, approval or execution."""
    if job_id is not None:
        identifier(job_id)
    now = time.time()
    jobs = []
    unavailable = []
    with read_database(state) as (db, _):
        # Read projection is explicit: no plan/receipt/approval tokens are loaded
        # for real tasks. Synthetic spec is needed for its card identity digest.
        for kind, table in _TABLES:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                unavailable.append(kind)
                continue
            fields = "id,status,reason"
            if kind == "synthetic":
                fields += ",spec,spec_hash,done"
            elif kind == "project":
                fields += ",expires,test_expires"
            else:
                fields += ",expires_at,consumed_at"
            query = f"SELECT {fields} FROM {table}"
            params = ()
            if job_id is not None:
                query += " WHERE id=?"
                params = (job_id,)
            rows = db.execute(query + " ORDER BY id LIMIT ?", (*params, _MAX_JOBS + 1)).fetchall()
            if len(jobs) + len(rows) > _MAX_JOBS:
                raise ValueError("too many stored jobs; select a job ID")
            for row in rows:
                job = identifier(row["id"])
                status = _status(row["status"])
                tickets, approval, unresolved = (_synthetic(db, row, now) if kind == "synthetic"
                                                 else _other(db, kind, row, now))
                warning = ("unreceipted attempt; controller review required" if unresolved else
                           "in-flight record; current activity unknown" if status in _IN_FLIGHT else None)
                jobs.append({"kind": kind, "id": job, "status": status, "reason": _reason(row["reason"]),
                             "approval": approval, "tickets": tickets, "warning": warning})
    if job_id is not None and not jobs:
        raise ValueError("unknown job")
    return {"jobs": jobs, "unavailable": unavailable}


def render(data):
    lines = ["BLUSIL / WORKBENCH", "Saved state only | read-only | no live verification", ""]
    if not data["jobs"]:
        lines.append("No stored jobs.")
    for job in data["jobs"]:
        lines.append(f"[{job['kind']}] {job['id']}  {job['status']}")
        for field in ("reason", "approval", "warning"):
            if job[field]:
                lines.append(f"  {field}: {job[field]}")
        for ticket in job["tickets"]:
            suffix = f" ({ticket['attempts']} attempts)" if "attempts" in ticket else ""
            lines.append(f"  - {ticket['id']}: {ticket['status']}{suffix}")
        lines.append("")
    if data["unavailable"]:
        lines.append("Unavailable record types: " + ", ".join(data["unavailable"]))
    lines.append("Approval labels are informational, not usable grants. Artifacts and scheduler activity not checked.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect committed BluSil work records without writing")
    parser.add_argument("--state", default=".owner-chef-state")
    parser.add_argument("id", nargs="?")
    args = parser.parse_args(argv)
    try:
        print(render(overview(args.state, args.id)))
        return 0
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, AttributeError):
        # Do not print exception strings (often include private paths).
        print("Workbench unavailable: missing, busy, uncheckpointed, invalid or unsupported state. No changes made.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
