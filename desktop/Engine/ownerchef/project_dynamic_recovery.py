"""Explicit, one-shot planning for a bounded failed project DAG.

A retained proposal is evidence, not a tested project or permission to execute.
Only the local trusted executor ledger can authorize this planning workflow.
Hashes identify exact content, not cryptographic signatures. A writer of the
state DB can forge state. No model call, filesystem write, or retry is performed.
"""
import re
import secrets
import sqlite3
import time

from . import project_work
from .approval_gate import APPROVAL_TTL, approval_matches
from .real_document import canonical, digest


_EXEC_KEYS = {"schema","job_id","plan_sha256","snapshot_sha256","backend","status","tasks",
              "execution_authority","independent_verification","execution_sha256"}
_TASK_KEYS = {"task_id","state","attempts"}
_ATTEMPT_KEYS = {"attempt","outcome","proposal","proposal_sha256","reason","termination_confirmed",
                 "receipt_sha256"}
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_REASON = re.compile(r"[A-Z0-9_:-]{1,120}\Z")
_LIMIT = 256 * 1024
VERSION = "project-dynamic-recovery/v1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS project_dynamic_recovery_approvals (
 prior_job TEXT PRIMARY KEY,
 prior_execution_sha256 TEXT NOT NULL UNIQUE,
 plan_sha256 TEXT NOT NULL,
 preview_sha256 TEXT NOT NULL,
 approval_sha256 TEXT NOT NULL UNIQUE,
 expires_at REAL NOT NULL,
 consumed_at REAL
)
"""


def _sha(record, field):
    if type(record) is not dict or type(record.get(field)) is not str or not _HEX.fullmatch(record[field]):
        raise ValueError("RECOVERY_EVIDENCE_BINDING")
    try:
        encoded = canonical({k:v for k,v in record.items() if k!=field})
    except (TypeError,ValueError,RecursionError,UnicodeError) as exc:
        raise ValueError("RECOVERY_EVIDENCE_BINDING") from exc
    if len(encoded)>_LIMIT or not approval_matches(record[field],digest(encoded)):
        raise ValueError("RECOVERY_EVIDENCE_BINDING")
    return record[field]


def _validated_graph(plan, project):
    from . import project_dynamic, project_cake
    graph = project_dynamic.validate_graph(plan, require_ready=True)
    project_dynamic.validate_current(plan, project)
    fresh = project_cake.load_project(plan["root"])
    project_dynamic.validate_current(plan, fresh)
    return graph, fresh


def _persisted_execution(db, execution):
    from . import project_dag_executor
    # Read from the local executor's independently bound persisted journal,
    # never trust a caller-supplied envelope alone at the approval boundary.
    try:
        saved = project_dag_executor.status(db, execution["job_id"])
    except (ValueError, sqlite3.Error) as exc:
        raise ValueError("RECOVERY_PERSISTED_EXECUTION_REQUIRED") from exc
    if saved != execution:
        raise ValueError("RECOVERY_PERSISTED_EXECUTION_MISMATCH")


def _proposal(card, proposal, project):
    if (type(proposal) is not dict or proposal.get("path")!=card["path"]
            or proposal.get("source_sha256")!=card["source_sha256"]
            or proposal.get("scope")!=card["scope"]):
        raise ValueError("RECOVERY_PROPOSAL_SCOPE")
    try:
        args={k:proposal[k] for k in ("path","before","after")}
        expected=project_work._change(project.files,args,card["scope"])
        if canonical(expected)!=canonical(proposal):
            raise ValueError("RECOVERY_PROPOSAL_MISMATCH")
    except (ValueError,KeyError,TypeError,UnicodeError) as exc:
        raise ValueError("RECOVERY_PROPOSAL_MISMATCH") from exc


def _attempts(task,card,project):
    state=task["state"]
    attempts=task["attempts"]
    if state=="BLOCKED_DEPENDENCY":
        if attempts!=[]:
            raise ValueError("RECOVERY_DISPATCH_UNCERTAIN")
        return None
    if state not in {"FAILED","PROPOSED_UNVERIFIED"} or type(attempts) is not list or not 1<=len(attempts)<=2:
        raise ValueError("RECOVERY_UNCERTAIN_OR_CANCELLED")
    for number,attempt in enumerate(attempts,1):
        if (type(attempt) is not dict or set(attempt)!=_ATTEMPT_KEYS
                or type(attempt["attempt"]) is not int or attempt["attempt"]!=number
                or attempt["termination_confirmed"] is not True):
            raise ValueError("RECOVERY_DISPATCH_UNCERTAIN")
        _sha(attempt,"receipt_sha256")
        outcome=attempt["outcome"]
        expected = "RETRY" if number<len(attempts) else "FAILED" if state=="FAILED" else "PROPOSED"
        if outcome!=expected:
            raise ValueError("RECOVERY_OUTCOME_MISMATCH")
        if outcome=="PROPOSED":
            if (attempt["reason"] is not None or type(attempt["proposal_sha256"]) is not str
                    or not _HEX.fullmatch(attempt["proposal_sha256"])):
                raise ValueError("RECOVERY_PROPOSAL_BINDING")
            _proposal(card,attempt["proposal"],project)
            if digest(canonical(attempt["proposal"]))!=attempt["proposal_sha256"]:
                raise ValueError("RECOVERY_PROPOSAL_BINDING")
        else:
            if (attempt["proposal"] is not None or attempt["proposal_sha256"] is not None
                    or type(attempt["reason"]) is not str or not _REASON.fullmatch(attempt["reason"])):
                raise ValueError("RECOVERY_FAILURE_RECEIPT")
    return attempts[-1]


def preview(plan,execution,project):
    """Compute exact replay scope, with no approval and no execution authority."""
    plan_sha = _sha(plan,"preview_sha256")
    graph,project = _validated_graph(plan,project)
    cards=plan["cards"]
    if not 3<=len(cards)<=8 or len(graph)!=len(cards):
        raise ValueError("RECOVERY_GRAPH_SCOPE")
    execution_sha=_sha(execution,"execution_sha256")
    if (set(execution)!=_EXEC_KEYS or execution["schema"]!="project-dag-execution/v1"
            or execution["plan_sha256"]!=plan_sha
            or execution["snapshot_sha256"]!=plan["snapshot_sha256"]
            or execution["status"]!="BLOCKED"
            or execution["execution_authority"] is not False
            or execution["independent_verification"] is not False
            or type(execution["job_id"]) is not str or not _ID.fullmatch(execution["job_id"])
            or type(execution["backend"]) is not str or not 1<=len(execution["backend"])<=80
            or type(execution["tasks"]) is not list or len(execution["tasks"])!=len(cards)):
        raise ValueError("RECOVERY_PRIOR_EXECUTION_SCOPE")
    tasks=execution["tasks"]
    states=[]
    tails=[]
    for card,task in zip(cards,tasks):
        if type(task) is not dict or set(task)!=_TASK_KEYS or task["task_id"]!=card["card_id"]:
            raise ValueError("RECOVERY_TASK_BINDING")
        tails.append(_attempts(task,card,project))
        states.append(task["state"])
    failed={i for i,state in enumerate(states) if state=="FAILED"}
    if not failed:
        raise ValueError("RECOVERY_NO_CONFIRMED_FAILURE")
    affected=set(failed)
    while next_nodes:={i for i,deps in enumerate(graph) if set(deps)&affected} - affected:
        affected.update(next_nodes)
    # The executor must never dispatch further work after a failed prerequisite.
    # A dependency-blocked node must be a true descendant of a known failure.
    for i,state in enumerate(states):
        if state=="BLOCKED_DEPENDENCY":
            if i not in affected or not any(states[d] in {"FAILED","BLOCKED_DEPENDENCY"} for d in graph[i]):
                raise ValueError("RECOVERY_UNEXPLAINED_BLOCK")
        elif any(states[d]!="PROPOSED_UNVERIFIED" for d in graph[i]):
            raise ValueError("RECOVERY_DEPENDENCY_PROVENANCE")
    if any(states[i]=="PROPOSED_UNVERIFIED" for i in affected):
        raise ValueError("RECOVERY_DEPENDENCY_PROVENANCE")
    ids=[card["card_id"] for card in cards]
    retained=[{"card_id":ids[i],"receipt_sha256":tails[i]["receipt_sha256"],
               "proposal_sha256":tails[i]["proposal_sha256"],"state":"PROPOSED_UNVERIFIED"}
              for i in range(len(cards)) if i not in affected]
    boundary={ids[i]:[ids[d] for d in graph[i] if d not in affected]
              for i in sorted(affected) if any(d not in affected for d in graph[i])}
    value={"schema":VERSION,"prior_job":execution["job_id"],"prior_execution_sha256":execution_sha,
           "prior_plan_sha256":plan_sha,"snapshot_sha256":plan["snapshot_sha256"],
           "failed_roots":[ids[i] for i in sorted(failed)],"replay_cards":[ids[i] for i in sorted(affected)],
           "retained":retained,"dependency_boundary":boundary,
           "replay_graph":{ids[i]:[ids[d] for d in graph[i] if d in affected] for i in sorted(affected)},
           "status":"RECOVERY_APPROVAL_REQUIRED","execution_authority":False,
           "independent_verification":False,"round":2}
    return value|{"recovery_sha256":digest(canonical(value))}


def issue(db,plan,execution,project):
    """Persist one new approval bound to an exact terminal executor receipt."""
    if db.in_transaction:
        raise ValueError("RECOVERY_TRANSACTION_REQUIRED")
    db.execute(_SCHEMA)
    db.execute("BEGIN IMMEDIATE")
    try:
        value=preview(plan,execution,project)
        _persisted_execution(db,execution)
        token=secrets.token_hex(32)
        expires=time.time()+APPROVAL_TTL
        try:
            db.execute("INSERT INTO project_dynamic_recovery_approvals VALUES(?,?,?,?,?,?,NULL)",
                       (value["prior_job"],value["prior_execution_sha256"],value["prior_plan_sha256"],
                        value["recovery_sha256"],digest(token.encode("ascii")),expires))
        except sqlite3.IntegrityError as exc:
            raise ValueError("RECOVERY_APPROVAL_ALREADY_ISSUED") from exc
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"preview":value,"approval":token,"expires_at":expires}


def _consume_locked(db,plan,execution,project,approval):
    """Consume within a caller-owned immediate transaction, without committing."""
    if not db.in_transaction:
        raise ValueError("RECOVERY_TRANSACTION_REQUIRED")
    if type(approval) is not str or not _HEX.fullmatch(approval):
        raise ValueError("RECOVERY_APPROVAL_MISMATCH")
    value=preview(plan,execution,project)
    _persisted_execution(db,execution)
    try:
        row=db.execute("SELECT prior_execution_sha256,plan_sha256,preview_sha256,approval_sha256,expires_at,consumed_at "
                       "FROM project_dynamic_recovery_approvals WHERE prior_job=?",(value["prior_job"],)).fetchone()
    except sqlite3.OperationalError as exc:
        raise ValueError("RECOVERY_APPROVAL_MISSING") from exc
    now=time.time()
    if (row is None or row[0:3]!=(value["prior_execution_sha256"],value["prior_plan_sha256"],value["recovery_sha256"])
            or not approval_matches(digest(approval.encode("ascii")),row[3])
            or row[5] is not None or now>=row[4]):
        raise ValueError("RECOVERY_APPROVAL_MISMATCH_OR_CONSUMED")
    changed=db.execute("UPDATE project_dynamic_recovery_approvals SET consumed_at=? WHERE prior_job=? "
                       "AND consumed_at IS NULL AND expires_at>?",(now,value["prior_job"],now)).rowcount
    if changed!=1:
        raise ValueError("RECOVERY_APPROVAL_CONSUMED")
    return value


def consume(db,plan,execution,project,approval):
    """Consume exactly one grant; the returned plan still has no execution authority."""
    if db.in_transaction:
        raise ValueError("RECOVERY_TRANSACTION_REQUIRED")
    db.execute("BEGIN IMMEDIATE")
    try:
        value=_consume_locked(db,plan,execution,project,approval)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return value|{"status":"RECOVERY_APPROVED_PLAN_ONLY","approval_consumed":True}
