"""Explicit selective child DAG, trusted local proposal callbacks only.

One recovery grant and one child intent are committed atomically. Parent results
are never rewritten. The retained boundary is revalidated before every wave,
and only actual selected callbacks may add child receipts. No model calls,
arbitrary commands, automatic replay, or verification claims.
"""
import json
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from threading import Event

from . import project_dynamic_recovery as repair, project_dag_executor as dag
from . import project_cake as cake, project_scope, project_work as work
from .native_scheduler import Ticket
from .real_document import canonical,digest

VERSION="project-recovery-execution/v1"
BACKEND="python-selective-dag-v1"
_SCHEMA="""CREATE TABLE IF NOT EXISTS project_dag_recovery_runs (
 id TEXT PRIMARY KEY, prior_job TEXT NOT NULL UNIQUE,
 plan TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
 recovery TEXT NOT NULL, recovery_sha256 TEXT NOT NULL,
 status TEXT NOT NULL, progress TEXT NOT NULL, progress_sha256 TEXT NOT NULL,
 result TEXT, result_sha256 TEXT
)"""


def _json(value):
    return canonical(value).decode("utf-8")


def _row(db,job):
    if type(job) is not str or re.fullmatch(r"recovery-[0-9a-f]{24}",job) is None:
        raise ValueError("RECOVERY_JOB_INVALID")
    try:
        row=db.execute("SELECT * FROM project_dag_recovery_runs WHERE id=?",(job,)).fetchone()
    except sqlite3.OperationalError as exc:
        raise ValueError("RECOVERY_JOB_UNKNOWN") from exc
    if row is None:
        raise ValueError("RECOVERY_JOB_UNKNOWN")
    return row


def _read_sealed(row,key):
    try:
        data=json.loads(row[key])
        if digest(canonical(data))!=row[key+"_sha256"]:
            raise ValueError("RECOVERY_LEDGER_MISMATCH")
        return data
    except (ValueError,TypeError,KeyError) as exc:
        raise ValueError("RECOVERY_LEDGER_MISMATCH") from exc


def _basis(db,plan,recovery):
    """Fresh actual snapshot, exact parent ledger, retained proposals and graph."""
    parent=dag.status(db,recovery["prior_job"])
    current=cake.load_project(plan["root"])
    if repair.preview(plan,parent,current)!=recovery:
        raise ValueError("RECOVERY_PRIOR_EVIDENCE_CHANGED")
    return current,parent


def _journal_basis(db,row):
    plan=_read_sealed(row,"plan")
    recovery=_read_sealed(row,"recovery")
    if (recovery["prior_job"]!=row["prior_job"]
            or recovery["prior_plan_sha256"]!=plan["preview_sha256"]):
        raise ValueError("RECOVERY_LEDGER_MISMATCH")
    # Verify parent exact persisted envelope without granting it any new action.
    parent=dag.status(db,recovery["prior_job"])
    if parent.get("execution_sha256")!=recovery["prior_execution_sha256"]:
        raise ValueError("RECOVERY_PRIOR_EVIDENCE_CHANGED")
    return plan,recovery


def _envelope(job,recovery,state,tasks):
    value={"schema":VERSION,"job_id":job,"prior_job":recovery["prior_job"],
           "prior_execution_sha256":recovery["prior_execution_sha256"],
           "prior_plan_sha256":recovery["prior_plan_sha256"],
           "recovery_sha256":recovery["recovery_sha256"],
           "snapshot_sha256":recovery["snapshot_sha256"],"round":2,
           "backend":BACKEND,"status":state,"tasks":tasks,"retained":recovery["retained"],
           "execution_authority":False,"independent_verification":False}
    return value|{"execution_sha256":digest(canonical(value))}


def _record(db,job,tasks):
    raw=_json(tasks)
    with db:
        change=db.execute("UPDATE project_dag_recovery_runs SET progress=?,progress_sha256=? WHERE id=? AND status='RUNNING'",
                          (raw,digest(raw.encode()),job))
        if change.rowcount!=1:
            raise ValueError("RECOVERY_CHILD_STATE_CHANGED")


def _finish(db,job,result):
    raw=_json(result)
    with db:
        change=db.execute("UPDATE project_dag_recovery_runs SET status=?,result=?,result_sha256=? WHERE id=? AND status='RUNNING'",
                          (result["status"],raw,digest(raw.encode()),job))
        if change.rowcount!=1:
            raise ValueError("RECOVERY_CHILD_STATE_CHANGED")
    return result


def _pending(recovery):
    return [{"task_id":i,"state":"PENDING","attempts":[]} for i in recovery["replay_cards"]]


def _unresolved(tasks):
    # Same conservative interruption semantics as the first-run journal.
    return dag._unresolved(tasks)


def status(db,job):
    row=_row(db,job)
    _,recovery=_journal_basis(db,row)
    tasks=_read_sealed(row,"progress")
    if row["status"]=="RUNNING":
        return _envelope(job,recovery,"UNKNOWN",_unresolved(tasks))
    value=_read_sealed(row,"result")
    if value!=_envelope(job,recovery,row["status"],tasks):
        raise ValueError("RECOVERY_LEDGER_MISMATCH")
    return value


def execute(db,plan,execution,project,approval,*,callback,trusted=False,cancelled=None):
    """Explicitly consume one new approval and run only the affected graph.

    Python backend only; each selected node has one new attempt. Callbacks must
    be trusted local fixtures and receive no execution authority.
    """
    if trusted is not True or not callable(callback) or (cancelled is not None and not isinstance(cancelled,Event)):
        raise ValueError("RECOVERY_TRUSTED_FIXTURE_REQUIRED")
    if db.in_transaction:
        raise ValueError("RECOVERY_TRANSACTION_REQUIRED")
    if cancelled is not None and cancelled.is_set():
        raise ValueError("RECOVERY_CANCELLED_BEFORE_APPROVAL")
    # Freeze external arguments. No caller-mutable plan/receipt is used after this.
    plan=json.loads(canonical(plan));execution=json.loads(canonical(execution))
    db.execute(_SCHEMA)
    db.execute("BEGIN IMMEDIATE")
    try:
        recovery=repair._consume_locked(db,plan,execution,project,approval)
        job="recovery-"+secrets.token_hex(12)
        tasks=_pending(recovery)
        p,r,t=_json(plan),_json(recovery),_json(tasks)
        db.execute("INSERT INTO project_dag_recovery_runs VALUES(?,?,?,?,?,?,'RUNNING',?,?,NULL,NULL)",
                   (job,recovery["prior_job"],p,digest(p.encode()),r,digest(r.encode()),t,digest(t.encode())))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    cancel=cancelled if cancelled is not None else Event()
    # The induced graph retains only affected predecessors. Exact retained
    # upstream proposal receipts are separately injected as boundary evidence.
    cards={c["card_id"]:c for c in plan["cards"]}
    indices={t["task_id"]:i for i,t in enumerate(tasks)}
    graph=tuple(tuple(indices[d] for d in recovery["replay_graph"][t["task_id"]]) for t in tasks)
    finish="BLOCKED"
    try:
        while True:
            if cancel.is_set():
                finish="CANCELLED";break
            current,parent=_basis(db,plan,recovery)
            retained={t["task_id"]:t["attempts"][-1] for t in parent["tasks"]
                      if t["task_id"] not in indices}
            dag._blocked(tasks,graph)
            tickets=dag._ready(tasks,graph,plan["worker_capacity"])
            if not tickets:
                if all(t["state"]=="PROPOSED_UNVERIFIED" for t in tasks):
                    finish="PROPOSALS_READY_UNVERIFIED"
                elif any(t["state"] not in {"FAILED","BLOCKED_DEPENDENCY","PROPOSED_UNVERIFIED"} for t in tasks):
                    raise ValueError("RECOVERY_DAG_STATE_INVALID")
                break
            for ticket in tickets:
                tasks[ticket.index]["state"]="RUNNING"
            _record(db,job,tasks)
            def invoke(ticket):
                if cancel.is_set():
                    return dag._attempt(1,"CANCELLED",reason="DAG_CANCELLED")
                card=cards[tasks[ticket.index]["task_id"]]
                original=current.files[card["path"]]
                source=project_scope.window(original,card["scope"])
                preds=tuple(json.loads(canonical(tasks[indices[d]]["attempts"][-1] if d in indices else retained[d]))
                            for d in card["depends_on"])
                value=callback(json.loads(canonical(card)),source,preds,cancel)
                if cancel.is_set():
                    return dag._attempt(1,"CANCELLED",reason="DAG_CANCELLED")
                receipt=dag._admit(card,value,current.files,1)
                if receipt["outcome"]=="RETRY":
                    return dag._attempt(1,"FAILED",reason="RECOVERY_RETRY_EXHAUSTED")
                return receipt
            results,unknown,stopped=dag._dispatch(tickets,invoke,cancel)
            # Never retain a proposal if source or parent proof changed during
            # its wave, even when the callback itself returned normally.
            try:
                _basis(db,plan,recovery)
            except (ValueError,OSError,sqlite3.Error):
                for ticket in tickets:
                    task=tasks[ticket.index]
                    if ticket in unknown:
                        task["attempts"].append(dag._attempt(1,"UNKNOWN",reason="DAG_TERMINATION_UNVERIFIED",confirmed=False))
                        task["state"]="UNKNOWN"
                    else:
                        task["attempts"].append(dag._attempt(1,"FAILED",reason="RECOVERY_EVIDENCE_CHANGED"))
                        task["state"]="FAILED"
                finish="TERMINATION_UNVERIFIED" if unknown else "BLOCKED"
                _record(db,job,tasks)
                break
            if stopped or cancel.is_set():
                for ticket in tickets:
                    task=tasks[ticket.index]
                    if ticket in results:
                        receipt=results[ticket]
                        task["attempts"].append(receipt)
                        task["state"]="PROPOSED_UNVERIFIED" if receipt["outcome"]=="PROPOSED" else "FAILED"
                    elif ticket in unknown:
                        task["attempts"].append(dag._attempt(1,"UNKNOWN",reason="DAG_TERMINATION_UNVERIFIED",confirmed=False))
                        task["state"]="UNKNOWN"
                    else:
                        task["attempts"].append(dag._attempt(1,"CANCELLED",reason="DAG_CANCELLED"))
                        task["state"]="CANCELLED"
                finish="TERMINATION_UNVERIFIED" if unknown else "CANCELLED"
                _record(db,job,tasks)
                break
            for ticket in tickets:
                task=tasks[ticket.index]
                receipt=results[ticket]
                if receipt["outcome"] not in {"PROPOSED","FAILED"}:
                    raise ValueError("RECOVERY_OUTCOME_INVALID")
                task["attempts"].append(receipt)
                task["state"]="PROPOSED_UNVERIFIED" if receipt["outcome"]=="PROPOSED" else "FAILED"
            _record(db,job,tasks) # Commit the entire observed wave together.
    except (ValueError,OSError,KeyError,sqlite3.Error):
        finish="TERMINATION_UNVERIFIED" if any(t["state"]=="RUNNING" for t in tasks) else "BLOCKED"
    # Unexpected process/application crashes leave durable RUNNING evidence;
    # no automatic resume exists. Normal terminal outcomes fence pending tasks.
    if finish=="PROPOSALS_READY_UNVERIFIED":
        try:
            from .project_dynamic_replan import candidate_report
            current,parent=_basis(db,plan,recovery)
            merged={t["task_id"]:t for t in parent["tasks"] if t["task_id"] not in indices}
            merged.update({t["task_id"]:t for t in tasks})
            changes=[merged[c["card_id"]]["attempts"][-1]["proposal"] for c in plan["cards"]]
            if candidate_report(plan,current,changes)["status"]=="HOLD":
                finish="PROPOSALS_HELD_DEPENDENCY"
        except (ValueError,OSError,KeyError,sqlite3.Error):
            finish="BLOCKED"
    if finish in ("PROPOSALS_READY_UNVERIFIED","PROPOSALS_HELD_DEPENDENCY") and cancel.is_set():
        finish="CANCELLED"
    _unresolved(tasks)
    _record(db,job,tasks)
    if finish in ("PROPOSALS_READY_UNVERIFIED","PROPOSALS_HELD_DEPENDENCY") and cancel.is_set():
        finish="CANCELLED"
    return _finish(db,job,_envelope(job,recovery,finish,tasks))


def _validated_copy_changes(db,row,*,expanded=False,held=False):
    plan,recovery=_journal_basis(db,row)
    project,parent=_basis(db,plan,recovery)
    result=status(db,row["id"])
    if type(expanded) is not bool or (expanded and not work.MAX_EDITS<len(plan["cards"])<=work.MAX_DYNAMIC_EDITS):
        raise ValueError("RECOVERY_COPY_EDIT_LIMIT")
    if expanded and [t["task_id"] for t in result["tasks"]]!=recovery["replay_cards"]:
        raise ValueError("RECOVERY_COPY_EVIDENCE_MISMATCH")
    if result["status"]!=("PROPOSALS_HELD_DEPENDENCY" if held else "PROPOSALS_READY_UNVERIFIED"):
        raise ValueError("RECOVERY_COPY_NOT_READY")
    retained={t["task_id"]:t for t in parent["tasks"] if t["task_id"] not in recovery["replay_cards"]}
    replayed={t["task_id"]:t for t in result["tasks"]}
    if (len(replayed)!=len(result["tasks"]) or set(replayed)!=set(recovery["replay_cards"])
            or set(retained)&set(replayed)):
        raise ValueError("RECOVERY_COPY_EVIDENCE_MISMATCH")
    merged=retained|replayed
    changes=[]
    for card in plan["cards"]:
        task=merged[card["card_id"]]
        if task["state"]!="PROPOSED_UNVERIFIED":
            raise ValueError("RECOVERY_COPY_EVIDENCE_MISMATCH")
        tail=repair._attempts(task,card,project)
        if card["card_id"] in replayed and len(task["attempts"])!=1:
            raise ValueError("RECOVERY_COPY_EVIDENCE_MISMATCH")
        changes.append(tail["proposal"])
    if not 1<=len(changes)<=(work.MAX_DYNAMIC_EDITS if expanded else work.MAX_EDITS):
        raise ValueError("RECOVERY_COPY_EDIT_LIMIT")
    return plan,recovery,result,project,changes


def _copy_changes(db,row,*,expanded=False):
    from .project_dynamic_replan import candidate_report
    plan,recovery,result,project,changes=_validated_copy_changes(db,row,expanded=expanded)
    if candidate_report(plan,project,changes)["status"]=="HOLD":
        raise ValueError("RECOVERY_COPY_DEPENDENCY_HOLD")
    return plan,recovery,result,project,changes


def replan_preview(db,job):
    from .project_dynamic_replan import replan_report
    row=_row(db,job)
    p,_=_journal_basis(db,row)
    plan,_,result,project,changes=_validated_copy_changes(db,row,expanded=len(p["cards"])>work.MAX_EDITS,held=True)
    return replan_report(plan,project,changes,result)


def _binding(row,plan,recovery,result):
    return {"job_id":row["id"],"prior_job":recovery["prior_job"],
            "prior_execution_sha256":recovery["prior_execution_sha256"],
            "recovery_sha256":recovery["recovery_sha256"],"plan_sha256":plan["preview_sha256"],
            "execution_sha256":result["execution_sha256"]}


def verify_copy_binding(copy,db,project):
    try:
        if db is None:
            raise ValueError("RECOVERY_COPY_EVIDENCE_MISSING")
        binding=copy["dynamic_recovery"]
        row=_row(db,binding["job_id"])
        plan,recovery,result,current,changes=_copy_changes(db,row,expanded="dynamic_batch" in copy)
        if (binding!=_binding(row,plan,recovery,result)
                or current.root!=project.root or current.snapshot_sha256!=project.snapshot_sha256
                or copy["snapshot_sha256"]!=plan["snapshot_sha256"]
                or digest(copy["request"].encode())!=plan["request_sha256"]
                or copy["write_scope"]!=sorted(c["path"] for c in changes)
                or copy["changes"]!=changes):
            raise ValueError("RECOVERY_COPY_EVIDENCE_MISMATCH")
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,sqlite3.Error) as exc:
        raise ValueError("RECOVERY_COPY_EVIDENCE_MISMATCH") from exc


def copy_plan(db,job,*,request,output,expanded=False):
    """Generate a separately approved copy plan (four edits by default)."""
    row=_row(db,job)
    plan,recovery,result,project,changes=_copy_changes(db,row,expanded=expanded)
    if type(request) is not str or digest(request.encode())!=plan["request_sha256"]:
        raise ValueError("RECOVERY_COPY_REQUEST_MISMATCH")
    output=Path(output).expanduser().resolve(strict=True)
    if not output.is_dir() or output==project.root or project.root in output.parents:
        raise ValueError("RECOVERY_COPY_OUTPUT_INVALID")
    copy={"schema":"project-copy/v1","root":str(project.root),"output":str(output),
          "snapshot_sha256":project.snapshot_sha256,"coverage":project.coverage,
          "copy_executable_paths":list(project.executable_paths),"write_scope":sorted(c["path"] for c in changes),
          "request":request,"skill":None,"test_command":[sys.executable,*work.TEST_COMMAND],
          "test_scope":"indexed source and bounded copy-only support; omitted files are unavailable",
          "model_input_bytes":0,"changes":changes,"dynamic_recovery":_binding(row,plan,recovery,result)}
    if expanded:
        copy["dynamic_batch"]=work._expanded_copy_binding(copy)
    work._expected(copy,db)
    return work._save(db,copy)
