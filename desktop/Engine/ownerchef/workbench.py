"""Read-only, bounded overview of committed local controller records.

Do not call controller status methods here: some repair state on read.
"""
import argparse
import json
from pathlib import PurePath
import re
import sqlite3
import sys
import time

from .contracts import digest, identifier
from .handoff import read_database
from .real_document import canonical as wire, digest as sha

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


_MODERN = (
    ("dag", "project_dag_runs"),
    ("recovery", "project_dag_recovery_runs"),
    ("worker", "project_worker_runs"),
)
_CATEGORIES=("approval","verified_recorded","copy_only","proposal","blocked","unknown","failed","cancelled","pending")
_MODERN_STATES={"WAITING_APPROVAL","RUNNING","PROPOSALS_READY","PROPOSALS_READY_UNVERIFIED","PROPOSALS_HELD_DEPENDENCY",
                "BLOCKED","CANCELLED","TERMINATION_UNVERIFIED","UNKNOWN","PROPOSED_UNVERIFIED","REJECTED"}
_TICKET_STATES={"PENDING","RUNNING","PROPOSED_UNVERIFIED","FAILED","BLOCKED_DEPENDENCY","CANCELLED","UNKNOWN","RETAINED_PROPOSAL"}
_LIMIT=256*1024


def _category(status):
    if status in {"UNKNOWN","RUNNING","VERIFYING","TEST_RUNNING","TERMINATION_UNVERIFIED","TESTS_UNVERIFIED"}:
        return "unknown"
    if status=="WAITING_APPROVAL":return "approval"
    if status in {"VERIFIED","VERIFIED_STRUCTURE","TESTS_PASSED"}:return "verified_recorded"
    if status=="VERIFIED_COPY":return "copy_only"
    if status in {"PROPOSALS_READY","PROPOSALS_READY_UNVERIFIED","PROPOSED_UNVERIFIED","COMPLETED_READ_ONLY","COMPLETED_UNVERIFIED","READY_TO_VERIFY"}:return "proposal"
    if status in {"BLOCKED","PROPOSALS_HELD_DEPENDENCY","BLOCKED_DEPENDENCY","REJECTED"}:return "blocked"
    if status in {"FAILED","TESTS_FAILED"}:return "failed"
    if status=="CANCELLED":return "cancelled"
    return "pending"


def _next(status,kind,category):
    if category=="unknown":return "review recorded uncertainty; do not replay automatically"
    if category=="approval":return "review exact approval scope and expiry in original command"
    if status=="PROPOSALS_HELD_DEPENDENCY":return "review dependency replan; new approval required"
    if status in {"PROPOSALS_READY","PROPOSALS_READY_UNVERIFIED"}:return "review proposals; separate copy and test approvals"
    if category=="proposal":return "review proposed work; no execution verification implied"
    if category=="copy_only":return "review copy evidence; separate test approval"
    if category=="verified_recorded":return "compare source and artifact before relying on recorded result"
    if category in {"blocked","failed"}:return "review failure and recovery eligibility before new approval"
    if category=="cancelled":return "review cancellation; do not replay automatically"
    return "review pending work"


def _project_ref(plan):
    root=plan.get("root")
    if type(root) is not str or not root or len(root)>4096:return None
    return "project-"+sha(root.encode("utf-8"))[:12]


def _job(kind,job,status,reason,approval,tickets,warning,project=None,evidence="recorded_only"):
    recorded_status=status
    if evidence=="invalid_or_missing":
        status="UNKNOWN"
        warning="stored evidence invalid or missing; no approval or replay"
        approval=None
    cat=_category(status)
    counts={key:0 for key in ("pending","proposal","retained","failed","blocked","cancelled","unknown","verified_recorded")}
    for ticket in tickets:
        state=ticket["status"]
        c={"RETAINED_PROPOSAL":"retained","PREPARED":"proposal","NOT_PREPARED":"pending"}.get(state,_category(state))
        if c not in counts:c="pending"
        counts[c]+=1
    counts["total"]=len(tickets)
    return {"kind":kind,"id":job,"status":status,"reason":reason,"approval":approval,"tickets":tickets,
            "warning":warning,"category":cat,"project":project,"evidence":evidence,"recorded_status":recorded_status,
            "ticket_counts":counts,"next_action":_next(status,kind,cat)}


def _table_exists(db,table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is not None


def _sealed(row,key,seal=None):
    raw=row[key]
    if type(raw) is not str or len(raw.encode("utf-8"))>_LIMIT:raise ValueError("unavailable record")
    value=json.loads(raw)
    if sha(wire(value))!=row[seal or key+"_sha256"]:raise ValueError("record mismatch")
    return value


def _body_sealed(value,key):
    if type(value) is not dict or value.get(key)!=sha(wire({k:v for k,v in value.items() if k!=key})):
        raise ValueError("record mismatch")


def _ticket(task,card_id):
    if set(task)!={"task_id","state","attempts"} or task["task_id"]!=card_id or task["state"] not in _TICKET_STATES-{"RETAINED_PROPOSAL"}:
        raise ValueError("ticket mismatch")
    attempts=task["attempts"]
    if type(attempts) is not list or len(attempts)>2:raise ValueError("ticket attempt limit")
    for n,a in enumerate(attempts,1):
        _body_sealed(a,"receipt_sha256")
        if (set(a)!={"attempt","outcome","proposal","proposal_sha256","reason","termination_confirmed","receipt_sha256"}
            or a["attempt"]!=n or a["outcome"] not in {"PROPOSED","FAILED","RETRY","UNKNOWN","CANCELLED"}
            or type(a["termination_confirmed"]) is not bool
            or (a["outcome"]=="PROPOSED" and (not isinstance(a["proposal"],dict) or a["proposal_sha256"]!=sha(wire(a["proposal"]))))
            or (a["outcome"]!="PROPOSED" and (a["proposal"] is not None or a["proposal_sha256"] is not None))):
            raise ValueError("invalid ticket receipt")
    state=task["state"]
    if state=="PROPOSED_UNVERIFIED" and (not attempts or attempts[-1]["outcome"]!="PROPOSED"):
        raise ValueError("missing proposal receipt")
    if state=="FAILED" and (not attempts or attempts[-1]["outcome"]!="FAILED"):
        raise ValueError("missing failure receipt")
    return {"id":card_id,"status":"UNKNOWN" if state=="RUNNING" else state,"attempts":len(attempts),
            "receipts":len(attempts),"termination":"unknown" if state=="RUNNING" or any(not a["termination_confirmed"] for a in attempts)
               else "recorded" if attempts else "not_started"}


def _modern_rows(db,kind,table,job_id):
    # No approval token or raw source is rendered. Bound large stored text before
    # loading, and select only fields needed to reconstruct metadata.
    def limited(k):return f"CASE WHEN length({k})<={_LIMIT} THEN {k} END AS {k}"
    common=["id","status",limited("plan"),"plan_sha256",limited("result"),"result_sha256"]
    if kind=="dag":fields=common+["expires",limited("progress"),"progress_sha256"]
    elif kind=="recovery":fields=common+["prior_job",limited("recovery"),"recovery_sha256",limited("progress"),"progress_sha256"]
    else:fields=common+["card_id",limited("descriptor"),"descriptor_sha256","request_sha256",
                       "grant_sha256","approval_sha256","expires"]
    query=f"SELECT {','.join(fields)} FROM {table}"
    params=()
    if job_id is not None:query+=" WHERE id=?";params=(job_id,)
    return db.execute(query+" ORDER BY id LIMIT ?",(*params,_MAX_JOBS+1)).fetchall()


def _modern_job(db,kind,row,now):
    from . import project_dynamic,worker_registry
    plan=_sealed(row,"plan")
    project_dynamic.validate_graph(plan)
    ids=[c["card_id"] for c in plan["cards"]]
    status=row["status"]
    if status not in _MODERN_STATES:raise ValueError("invalid stored status")
    project=_project_ref(plan)
    warning=None
    approval="consumed (recorded)"
    tickets=[]
    if status=="WAITING_APPROVAL":
        approval=_approval(row["expires"],now)
    if kind=="worker":
        worker_registry._binding(row)
        card=row["card_id"]
        if card not in ids:raise ValueError("unknown card")
        if status=="WAITING_APPROVAL":tickets=[{"id":card,"status":"PENDING","attempts":0,"receipts":0}]
        elif status=="RUNNING":tickets=[{"id":card,"status":"UNKNOWN","attempts":0,"receipts":0,"termination":"unknown"}]
        else:
            result=_sealed(row,"result")
            if result!=worker_registry._result(row,status,result.get("attempt"),result.get("reason")):
                raise ValueError("worker record mismatch")
            attempt=result.get("attempt")
            task_state="PROPOSED_UNVERIFIED" if status=="PROPOSED_UNVERIFIED" else "UNKNOWN" if status=="UNKNOWN" else "FAILED"
            if attempt is not None:
                # Rejected worker responses may contain a valid retry attempt.
                task_state="FAILED" if attempt["outcome"]=="FAILED" else "PENDING" if attempt["outcome"]=="RETRY" else task_state
                ticket=_ticket({"task_id":card,"state":task_state,"attempts":[attempt]},card)
                if status=="REJECTED":ticket["status"]="FAILED"
                tickets=[ticket]
            elif status=="PROPOSED_UNVERIFIED":raise ValueError("missing worker proposal")
            else:tickets=[{"id":card,"status":task_state,"attempts":0,"receipts":0}]
    else:
        recovery=None
        if kind=="recovery":
            recovery=_sealed(row,"recovery")
            _body_sealed(recovery,"recovery_sha256")
            if (recovery["prior_job"]!=row["prior_job"] or recovery["prior_plan_sha256"]!=plan["preview_sha256"]
                or recovery["snapshot_sha256"]!=plan["snapshot_sha256"]):raise ValueError("recovery identity mismatch")
            retained=recovery["retained"];replayed=recovery["replay_cards"]
            if (type(retained) is not list or type(replayed) is not list
                or len(retained)+len(replayed)!=len(ids) or set(replayed)|{r["card_id"] for r in retained}!=set(ids)
                or len(set(replayed))!=len(replayed) or len({r["card_id"] for r in retained})!=len(retained)):
                raise ValueError("recovery card mismatch")
            # Independently re-read exact recorded parent and validate retained receipts.
            parent_rows=_modern_rows(db,"dag","project_dag_runs",row["prior_job"])
            if len(parent_rows)!=1:raise ValueError("missing parent")
            parent=_sealed(parent_rows[0],"result");_body_sealed(parent,"execution_sha256")
            if (parent["execution_sha256"]!=recovery["prior_execution_sha256"] or parent["job_id"]!=row["prior_job"]
                or parent["plan_sha256"]!=plan["preview_sha256"] or parent["status"]!=parent_rows[0]["status"]):
                raise ValueError("parent identity mismatch")
            previous={t["task_id"]:t for t in parent["tasks"]}
            for r in retained:
                ticket=_ticket(previous[r["card_id"]],r["card_id"])
                if ticket["status"]!="PROPOSED_UNVERIFIED" or previous[r["card_id"]]["attempts"][-1]["receipt_sha256"]!=r["receipt_sha256"] or previous[r["card_id"]]["attempts"][-1]["proposal_sha256"]!=r["proposal_sha256"]:
                    raise ValueError("retained receipt mismatch")
                tickets.append(ticket|{"status":"RETAINED_PROPOSAL"})
            ids=replayed
        if status=="WAITING_APPROVAL":
            tickets.extend({"id":i,"status":"PENDING","attempts":0,"receipts":0} for i in ids)
        else:
            progress=_sealed(row,"progress")
            if type(progress) is not list or len(progress)!=len(ids):raise ValueError("progress mismatch")
            if status!="RUNNING":
                result=_sealed(row,"result")
                _body_sealed(result,"execution_sha256")
                key="prior_plan_sha256" if recovery is not None else "plan_sha256"
                if (result["job_id"]!=row["id"] or result[key]!=plan["preview_sha256"]
                    or result["snapshot_sha256"]!=plan["snapshot_sha256"] or result["status"]!=status
                    or result["tasks"]!=progress or result["execution_authority"] is not False
                    or result["independent_verification"] is not False):raise ValueError("result identity mismatch")
                if recovery is not None and (result["retained"]!=recovery["retained"] or result["recovery_sha256"]!=recovery["recovery_sha256"]):
                    raise ValueError("recovery result mismatch")
            tickets.extend(_ticket(t,i) for t,i in zip(progress,ids,strict=True))
            if status in {"PROPOSALS_READY","PROPOSALS_READY_UNVERIFIED","PROPOSALS_HELD_DEPENDENCY"} and any(
                    t["status"] not in {"PROPOSED_UNVERIFIED","RETAINED_PROPOSAL"} for t in tickets):
                raise ValueError("proposal readiness mismatch")
        if kind=="dag" and _table_exists(db,"project_dynamic_recovery_approvals"):
            grant=db.execute("SELECT expires_at,consumed_at FROM project_dynamic_recovery_approvals WHERE prior_job=?",(row["id"],)).fetchone()
            if grant is not None:approval="recovery "+_approval(grant["expires_at"],now,grant["consumed_at"] is not None)
    recorded_status=status
    if status=="RUNNING":
        status="UNKNOWN";warning="in-flight record; current activity unknown"
    return _job(kind,identifier(row["id"]),status,None,approval,tickets,warning,project,
                "stored_seals_checked")|{"recorded_status":recorded_status}


def _project_metadata(db,row):
    """Stored envelope/receipt checks only; never read or verify artifacts."""
    ref=None
    try:
        plan=_sealed(row,"plan","seal")
        ref=_project_ref(plan)
        changes=plan["changes"]
        paths=[c["path"] for c in changes]
        if (ref is None or type(plan.get("output")) is not str or not PurePath(plan["output"]).is_absolute()
            or type(plan.get("schema")) is not str or type(changes) is not list or len(changes)>8
            or any(type(p) is not str or not p or PurePath(p).is_absolute() or ".." in PurePath(p).parts for p in paths)
            or len(set(paths))!=len(paths)):
            raise ValueError("invalid project plan")
        if row["status"] in {"VERIFIED_COPY","TESTS_PASSED","TESTS_FAILED","TESTS_UNVERIFIED","PAUSED_BEFORE_TEST","TEST_RUNNING"}:
            receipt=json.loads(row["receipt"])
            artifact=PurePath(receipt["artifact"])
            manifest=receipt["manifest_sha256"]
            if (not artifact.is_absolute() or artifact.parent!=PurePath(plan["output"])
                or not artifact.name.startswith("blusil-project-")
                or type(manifest) is not str or re.fullmatch("[0-9a-f]{64}",manifest) is None
                or receipt["changed_paths"]!=paths or not paths
                or receipt.get("original_preserved") is not True or receipt.get("executed") is not False):
                raise ValueError("invalid copy receipt")
            if row["status"] in {"TESTS_PASSED","TESTS_FAILED","TESTS_UNVERIFIED"}:
                from . import project_work
                # The existing helper checks local proof identity and counts,
                # not artifact bytes, source or trusted test execution.
                if type(row["test_receipt"]) is not str or len(row["test_receipt"].encode("utf-8"))>_LIMIT:
                    raise ValueError("missing proof")
                project_work._checked_proof(db,row,plan,receipt)
                return ref,"stored_seals_checked"
            return ref,"stored_copy_structure_checked"
        return ref,"stored_plan_seal_checked"
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,sqlite3.Error,RecursionError):
        return ref,"invalid_or_missing"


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
                fields += f",expires,test_expires,seal,CASE WHEN length(plan)<={_LIMIT} THEN plan END AS plan,CASE WHEN length(test_receipt)<={_LIMIT} THEN test_receipt END AS test_receipt,CASE WHEN length(receipt)<={_LIMIT} THEN receipt END AS receipt"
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
                project,evidence=_project_metadata(db,row) if kind=="project" else (None,"recorded_only")
                jobs.append(_job(kind,job,status,_reason(row["reason"]),approval,tickets,warning,project,evidence))
        for kind,table in _MODERN:
            if not _table_exists(db,table):
                unavailable.append(kind);continue
            rows=_modern_rows(db,kind,table,job_id)
            if len(jobs)+len(rows)>_MAX_JOBS:raise ValueError("too many stored jobs; select a job ID")
            for row in rows:
                job=identifier(row["id"])
                try:jobs.append(_modern_job(db,kind,row,now))
                except (ValueError,TypeError,KeyError,IndexError,AttributeError,UnicodeError,RecursionError,sqlite3.Error):
                    stored=row["status"] if row["status"] in _MODERN_STATES else "UNKNOWN"
                    jobs.append(_job(kind,job,stored,None,None,[],"stored record invalid or missing; no replay",evidence="invalid_or_missing"))
    if job_id is not None and not jobs:
        raise ValueError("unknown job")
    counts=dict.fromkeys(_CATEGORIES,0)
    for job in jobs:counts[job["category"]]+=1
    return {"jobs":jobs,"unavailable":unavailable,"counts":counts|{"total":len(jobs)}}


def render(data):
    lines = ["BLUSIL / WORKBENCH", "Saved state only | read-only | no live verification", ""]
    if "counts" in data:
        lines.append("Jobs: "+str(data["counts"]["total"])+" | "+", ".join(f"{k}: {v}" for k,v in data["counts"].items() if k!="total" and v))
    if not data["jobs"]:
        lines.append("No stored jobs.")
    for job in data["jobs"]:
        lines.append(f"[{job['kind']}] {job['id']}  {job['status']}")
        if job.get("recorded_status")!=job["status"] and job.get("recorded_status"):
            lines.append("  recorded status (not confirmed): "+job["recorded_status"])
        for field in ("reason", "approval", "warning", "project", "evidence"):
            if job.get(field):
                lines.append(f"  {field}: {job[field]}")
        if job.get("next_action"):lines.append("  next: "+job["next_action"])
        for ticket in job["tickets"]:
            suffix = f" ({ticket['attempts']} attempts)" if "attempts" in ticket else ""
            if "receipts" in ticket:suffix+=f" [{ticket['receipts']} recorded receipts]"
            if ticket.get("termination"):suffix+=f" termination: {ticket['termination']}"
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
