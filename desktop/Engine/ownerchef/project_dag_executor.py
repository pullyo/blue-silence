"""Opt-in local proposal DAG; validated scheduler tickets never imply verification.

Only explicit trusted in-process fixtures are accepted; no remote model,
shell, or project command execution. Actual copying/tests remain separate
existing approval gates. Local DB integrity is not a cryptographic signature.
"""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import nullcontext
import json
from pathlib import Path
import re
import secrets
import sys
from threading import Event
import time

from . import project_cake as cake, project_work as work, project_scope
from .approval_gate import APPROVAL_TTL, approval_matches
from .real_document import canonical, digest
from .native_scheduler import NativeScheduler, SchedulerError, Ticket, BACKEND

SCHEMA = 'project-dag-execution/v1'
PYTHON_BACKEND = 'python-dag-v1'
_REASON = re.compile(r'[A-Z][A-Z0-9_]{0,79}')
_WORKER_SECONDS = 100
_CANCEL_DRAIN_SECONDS = 1
_SQL = """CREATE TABLE IF NOT EXISTS project_dag_runs (
    id TEXT PRIMARY KEY, plan TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
    backend TEXT NOT NULL, approval TEXT NOT NULL, expires REAL NOT NULL,
    status TEXT NOT NULL, progress TEXT, progress_sha256 TEXT,
    result TEXT, result_sha256 TEXT)"""


def _json(value):
    return canonical(value).decode('utf-8')


def _seal(row, field):
    value = json.loads(row[field])
    if digest(canonical(value)) != row[field+'_sha256']:
        raise ValueError('DAG_LEDGER_MISMATCH')
    return value


def _row(db, job):
    if type(job) is not str or not re.fullmatch(r'dag-[0-9a-f]{24}',job):
        raise ValueError('DAG_JOB_INVALID')
    row = db.execute('SELECT * FROM project_dag_runs WHERE id=?',(job,)).fetchone()
    if row is None:
        raise ValueError('DAG_JOB_UNKNOWN')
    return row


def _current(plan):
    from . import project_dynamic
    project = cake.load_project(plan['root'])
    graph = project_dynamic.validate_current(plan,project)
    return project, graph


def issue(db, plan, *, backend='auto'):
    if backend not in ('auto','python','rust'):
        raise ValueError('DAG_BACKEND_INVALID')
    # Freeze before validation; a plan modification requires a new token.
    raw = _json(plan)
    plan = json.loads(raw)
    _current(plan)
    job = 'dag-'+secrets.token_hex(12)
    token = secrets.token_hex(32)
    expires=time.time()+APPROVAL_TTL
    with db:
        db.execute(_SQL)
        db.execute('INSERT INTO project_dag_runs(id,plan,plan_sha256,backend,approval,expires,status) VALUES(?,?,?,?,?,?,?)',
                   (job,raw,digest(raw.encode()),backend,token,expires,'WAITING_APPROVAL'))
    return {'id':job,'status':'WAITING_APPROVAL','approval':token,'expires_at':expires,
            'plan_sha256':plan['preview_sha256'],'backend':backend,'execution_authority':False}


def _attempt(attempt, outcome, *, proposal=None, reason=None, confirmed=True):
    value={'attempt':attempt,'outcome':outcome,'proposal':proposal,
           'proposal_sha256':digest(canonical(proposal)) if proposal is not None else None,
           'reason':reason,'termination_confirmed':confirmed}
    return value|{'receipt_sha256':digest(canonical(value))}


def _envelope(job, plan, backend, status, tasks):
    value={'schema':SCHEMA,'job_id':job,'plan_sha256':plan['preview_sha256'],
           'snapshot_sha256':plan['snapshot_sha256'],'backend':backend,
           'status':status,'tasks':tasks,'execution_authority':False,'independent_verification':False}
    return value|{'execution_sha256':digest(canonical(value))}


def _record(db,job,tasks):
    text=_json(tasks)
    with db:
        updated=db.execute("UPDATE project_dag_runs SET progress=?,progress_sha256=? WHERE id=? AND status='RUNNING'",
                           (text,digest(text.encode()),job))
        if updated.rowcount != 1:
            raise ValueError('DAG_EXECUTION_STATE_CHANGED')


def _finish(db,job,result):
    text=_json(result)
    with db:
        updated=db.execute("UPDATE project_dag_runs SET status=?,result=?,result_sha256=? WHERE id=? AND status='RUNNING'",
                           (result['status'],text,digest(text.encode()),job))
        if updated.rowcount!=1:
            raise ValueError('DAG_EXECUTION_STATE_CHANGED')
    return result


def _initial(plan):
    return [{'task_id':card['card_id'],'state':'PENDING','attempts':[]} for card in plan['cards']]


def _unresolved(tasks):
    for task in tasks:
        if task['state']=='RUNNING':
            task['attempts'].append(_attempt(len(task['attempts'])+1,'UNKNOWN',
                          reason='DAG_UNRECEIPTED_EXECUTION',confirmed=False))
            task['state']='UNKNOWN'
        elif task['state']=='PENDING':
            task['state']='CANCELLED'
    return tasks


def status(db,job):
    row=_row(db,job)
    plan=_seal(row,'plan')
    if row['status']=='WAITING_APPROVAL':
        return {'id':job,'status':row['status'],'approval':row['approval'],
                'expires_at':row['expires'],'plan_sha256':plan['preview_sha256'],
                'backend':row['backend'],'execution_authority':False}
    if row['status']=='RUNNING':
        # Conservative read-only view; never auto-replay a consumed intent.
        tasks = _unresolved(_seal(row,'progress'))
        return _envelope(job,plan,row['backend'],'UNKNOWN',tasks)
    value=_seal(row,'result')
    if (value['execution_sha256']!=digest(canonical({k:v for k,v in value.items() if k!='execution_sha256'}))
       or value['job_id']!=job or value['plan_sha256']!=plan['preview_sha256'] or value['status']!=row['status']):
        raise ValueError('DAG_LEDGER_MISMATCH')
    return value


def _admit(card,result,files,attempt):
    if type(result) is not dict or result.get('outcome') not in ('PROPOSED','FAILED','RETRY'):
        return _attempt(attempt,'FAILED',reason='DAG_PROPOSAL_INVALID')
    if result['outcome']=='PROPOSED':
        change=result.get('change')
        if (set(result)!={'outcome','change'} or type(change) is not dict
                or change.get('path')!=card['path']):
            return _attempt(attempt,'FAILED',reason='DAG_SCOPE_DENIED')
        try:
            proposal=work._change(files,change,card['scope'])
        except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):
            return _attempt(attempt,'FAILED',reason='DAG_PROPOSAL_INVALID')
        return _attempt(attempt,'PROPOSED',proposal=proposal)
    reason=result.get('reason')
    if set(result)!={'outcome','reason'} or type(reason) is not str or _REASON.fullmatch(reason) is None:
        return _attempt(attempt,'FAILED',reason='DAG_PROPOSAL_INVALID')
    outcome='RETRY' if result['outcome']=='RETRY' and attempt==1 else 'FAILED'
    return _attempt(attempt,outcome,reason=reason)


def _blocked(tasks,graph):
    changed=True
    while changed:
        changed=False
        for i,deps in enumerate(graph):
            if tasks[i]['state']=='PENDING' and any(tasks[d]['state'] in ('FAILED','BLOCKED_DEPENDENCY') for d in deps):
                tasks[i]['state']='BLOCKED_DEPENDENCY'
                changed=True


def _ready(tasks,graph,capacity):
    return [Ticket(i,len(task['attempts'])+1) for i,task in enumerate(tasks)
            if task['state']=='PENDING' and all(tasks[d]['state']=='PROPOSED_UNVERIFIED' for d in graph[i])][:capacity]


def _dispatch(tickets,invoke,cancelled):
    """Drain the trusted callbacks boundedly; never accept results after cancel."""
    calls={}
    pool=ThreadPoolExecutor(max_workers=len(tickets))
    deadline=time.monotonic()+_WORKER_SECONDS
    try:
        for ticket in tickets:
            if cancelled.is_set(): break
            calls[ticket]=pool.submit(invoke,ticket)
        results={}
        pending=set(calls.values())
        while pending and not cancelled.is_set():
            remaining=deadline-time.monotonic()
            if remaining<=0:
                cancelled.set();break
            done,pending=wait(pending,timeout=min(.05,remaining),return_when=FIRST_COMPLETED)
            if cancelled.is_set(): break
            for ticket,future in calls.items():
                if future in done:
                    try: receipt=future.result()
                    except Exception: receipt=_attempt(ticket.attempt,'FAILED',reason='DAG_CALLBACK_FAILED')
                    if not cancelled.is_set() and receipt['outcome']!='CANCELLED':
                        results[ticket]=receipt
        if cancelled.is_set():
            pool.shutdown(wait=False,cancel_futures=True)
            until=time.monotonic()+_CANCEL_DRAIN_SECONDS
            while any(not f.done() for f in calls.values()) and time.monotonic()<until:
                time.sleep(.01)
            # An uncooperative trusted callback is not a verified termination.
            return results, {t for t,f in calls.items() if not f.done()}, True
        pool.shutdown()
        return results,set(),False
    except BaseException:
        cancelled.set()
        pool.shutdown(wait=False,cancel_futures=True)
        raise


def execute(db,job,approval,*,callback,trusted=False,cancelled=None):
    if trusted is not True or not callable(callback) or (cancelled is not None and not isinstance(cancelled,Event)):
        raise ValueError('DAG_TRUSTED_FIXTURE_REQUIRED')
    row=_row(db,job)
    if row['status']!='WAITING_APPROVAL' or not approval_matches(approval,row['approval']) or time.time()>=row['expires']:
        raise ValueError('DAG_APPROVAL_INVALID')
    plan=_seal(row,'plan')
    project,graph=_current(plan)
    requested=row['backend']
    native=None if requested=='python' else NativeScheduler.local(graph,plan['worker_capacity'])
    if requested=='rust' and native is None: raise ValueError('DAG_NATIVE_UNAVAILABLE')
    backend=BACKEND if native is not None else PYTHON_BACKEND
    tasks=_initial(plan)
    progress=_json(tasks)
    with db:
        changed=db.execute("UPDATE project_dag_runs SET status='RUNNING',backend=?,progress=?,progress_sha256=? WHERE id=? AND status='WAITING_APPROVAL' AND approval=? AND expires>?",
                           (backend,progress,digest(progress.encode()),job,row['approval'],time.time()))
        if changed.rowcount!=1: raise ValueError('DAG_APPROVAL_ALREADY_CONSUMED')
    cancel=cancelled if cancelled is not None else Event()
    outcome='BLOCKED'
    try:
        with native if native is not None else nullcontext():
            while True:
                if cancel.is_set():
                    outcome='CANCELLED';break
                _current(plan)
                _blocked(tasks,graph)
                expected=_ready(tasks,graph,plan['worker_capacity'])
                if native is not None:
                    tickets,terminal=native._next()
                    if tickets!=expected: raise SchedulerError('DAG_TICKET_MISMATCH')
                else:
                    tickets=expected
                    terminal=tuple({'PROPOSED_UNVERIFIED':'S','FAILED':'F','BLOCKED_DEPENDENCY':'B'}.get(t['state'],'P') for t in tasks)
                if not tickets:
                    derived=tuple({'PROPOSED_UNVERIFIED':'S','FAILED':'F','BLOCKED_DEPENDENCY':'B'}.get(t['state'],'P') for t in tasks)
                    if terminal!=derived or any(v not in ('S','F','B') for v in derived):
                        raise SchedulerError('DAG_TERMINAL_MISMATCH')
                    outcome='PROPOSALS_READY' if all(v=='S' for v in derived) else 'BLOCKED'
                    break
                for ticket in tickets:
                    tasks[ticket.index]['state']='RUNNING'
                _record(db,job,tasks)  # intent committed before callbacks
                def invoke(ticket):
                    if cancel.is_set(): return _attempt(ticket.attempt,'CANCELLED',reason='DAG_CANCELLED')
                    card=json.loads(_json(plan['cards'][ticket.index]))
                    original=project.files[card['path']]
                    source=project_scope.window(original,card['scope']) if card['scope'] else original
                    preds=tuple(json.loads(_json(tasks[d]['attempts'][-1])) for d in graph[ticket.index])
                    value=callback(card,source,preds,cancel)
                    if cancel.is_set(): return _attempt(ticket.attempt,'CANCELLED',reason='DAG_CANCELLED')
                    # Reconstruct against immutable original scope (callback
                    # receives a separate card copy and no execution authority).
                    return _admit(plan['cards'][ticket.index],value,project.files,ticket.attempt)
                results,unknown,stopped=_dispatch(tickets,invoke,cancel)
                if stopped or cancel.is_set():
                    for ticket in tickets:
                        task=tasks[ticket.index]
                        if ticket in results:
                            # Only receipts observed before cancellation are
                            # retained. They cannot authorize successor work.
                            receipt=results[ticket]
                            task['attempts'].append(receipt)
                            task['state']={'PROPOSED':'PROPOSED_UNVERIFIED','FAILED':'FAILED','RETRY':'CANCELLED'}[receipt['outcome']]
                        elif ticket in unknown:
                            task['attempts'].append(_attempt(ticket.attempt,'UNKNOWN',reason='DAG_TERMINATION_UNVERIFIED',confirmed=False))
                            task['state']='UNKNOWN'
                        else:
                            task['attempts'].append(_attempt(ticket.attempt,'CANCELLED',reason='DAG_CANCELLED'))
                            task['state']='CANCELLED'
                    outcome='TERMINATION_UNVERIFIED' if unknown else 'CANCELLED'
                    _record(db,job,tasks)
                    break
                _current(plan)
                for ticket in tickets:
                    receipt=results[ticket]
                    task=tasks[ticket.index]
                    task['attempts'].append(receipt)
                    status_=receipt['outcome']
                    task['state']={'PROPOSED':'PROPOSED_UNVERIFIED','FAILED':'FAILED','RETRY':'PENDING'}[status_]
                    if native is not None:
                        native.complete(ticket,{'PROPOSED':'S','FAILED':'F','RETRY':'R'}[status_])
                    _record(db,job,tasks)
            # STOP may strictly reject outstanding tickets; cancellation is a
            # deliberate abort, not a successful scheduler shutdown assertion.
            if native is not None and outcome in ('CANCELLED','TERMINATION_UNVERIFIED'):
                raise _CancelledExecution()
        if outcome=='PROPOSALS_READY':
            from .project_dynamic_replan import candidate_report
            current,_=_current(plan)
            changes=[task['attempts'][-1]['proposal'] for task in tasks]
            if candidate_report(plan,current,changes)['status']=='HOLD':
                outcome='PROPOSALS_HELD_DEPENDENCY'
            if cancel.is_set():
                outcome='CANCELLED'
    except _CancelledExecution:
        pass
    except (ValueError,OSError,SchedulerError,KeyError) as exc:
        outcome='TERMINATION_UNVERIFIED' if ('TERMINATION_UNVERIFIED' in str(exc) or any(t['state']=='RUNNING' for t in tasks)) else 'BLOCKED'
    finally:
        _unresolved(tasks)
    return _finish(db,job,_envelope(job,plan,backend,outcome,tasks))


class _CancelledExecution(Exception):
    pass


def _validated_copy_changes(plan,result,project,*,expanded=False,held=False):
    state='PROPOSALS_HELD_DEPENDENCY' if held else 'PROPOSALS_READY'
    if (result['status']!=state or result['plan_sha256']!=plan['preview_sha256']
            or result['snapshot_sha256']!=project.snapshot_sha256
            or result['schema']!=SCHEMA or result['independent_verification'] is not False
            or result['execution_authority'] is not False):
        raise ValueError('DAG_COPY_HANDOFF_INVALID')
    if type(expanded) is not bool:
        raise ValueError('DAG_COPY_HANDOFF_EDIT_LIMIT')
    if expanded and not work.MAX_EDITS<len(plan['cards'])<=work.MAX_DYNAMIC_EDITS:
        raise ValueError('DAG_COPY_HANDOFF_EDIT_LIMIT')
    changes=[]
    for card,task in zip(plan['cards'],result['tasks'],strict=True):
        if expanded or held:
            from .project_dynamic_recovery import _attempts
            if type(task) is not dict or set(task)!={'task_id','state','attempts'}:
                raise ValueError('DAG_COPY_HANDOFF_INVALID')
            _attempts(task,card,project)
        if not task['attempts']:
            raise ValueError('DAG_COPY_HANDOFF_INVALID')
        receipt=task['attempts'][-1]
        proposal=receipt['proposal']
        if (task['task_id']!=card['card_id'] or task['state']!='PROPOSED_UNVERIFIED'
                or receipt['outcome']!='PROPOSED' or receipt['termination_confirmed'] is not True
                or receipt['receipt_sha256']!=digest(canonical({k:v for k,v in receipt.items() if k!='receipt_sha256'}))
                or receipt['proposal_sha256']!=digest(canonical(proposal))
                or proposal!=work._change(project.files,{k:proposal[k] for k in ('path','before','after')},card['scope'])):
            raise ValueError('DAG_COPY_HANDOFF_INVALID')
        changes.append(proposal)
    if not 1<=len(changes)<=(work.MAX_DYNAMIC_EDITS if expanded else work.MAX_EDITS):
        raise ValueError('DAG_COPY_HANDOFF_EDIT_LIMIT')
    return changes


def _copy_changes(plan,result,project,*,expanded=False):
    from .project_dynamic_replan import candidate_report
    changes=_validated_copy_changes(plan,result,project,expanded=expanded)
    if candidate_report(plan,project,changes)['status']=='HOLD':
        raise ValueError('DAG_COPY_DEPENDENCY_HOLD')
    return changes


def replan_preview(db,job):
    from .project_dynamic_replan import replan_report
    row=_row(db,job)
    plan=_seal(row,'plan')
    result=status(db,job)
    project,_=_current(plan)
    changes=_validated_copy_changes(plan,result,project,expanded=len(plan['cards'])>work.MAX_EDITS,held=True)
    return replan_report(plan,project,changes,result)


def verify_copy_binding(copy,db,project):
    """Revalidate persisted DAG provenance at each existing copy/test gate."""
    try:
        if db is None: raise ValueError('DAG_COPY_EVIDENCE_MISSING')
        binding=copy['dynamic_dag']
        if type(binding) is not dict or set(binding)!={'job_id','execution_sha256','plan_sha256'}:
            raise ValueError('DAG_COPY_EVIDENCE_MISSING')
        row=_row(db,binding['job_id'])
        plan=_seal(row,'plan')
        result=status(db,binding['job_id'])
        from . import project_dynamic
        project_dynamic.validate_current(plan,project)
        changes=_copy_changes(plan,result,project,expanded='dynamic_batch' in copy)
        if (binding['execution_sha256']!=result['execution_sha256']
                or binding['plan_sha256']!=plan['preview_sha256']
                or copy['snapshot_sha256']!=plan['snapshot_sha256']
                or digest(copy['request'].encode())!=plan['request_sha256']
                or copy['write_scope']!=sorted(c['path'] for c in changes)
                or copy['changes']!=changes):
            raise ValueError('DAG_COPY_EVIDENCE_MISMATCH')
    except (ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
        raise ValueError('DAG_COPY_EVIDENCE_MISMATCH') from exc


def copy_plan(db,job,*,request,output,expanded=False):
    """Hand all accepted proposals to the copy/test gate (four by default).

    No local write or test occurs here. A fresh exact-edit approval and a
    separate trust-project-code/test approval remain necessary.
    """
    row=_row(db,job)
    plan=_seal(row,'plan')
    result=status(db,job)
    if (result['status']!='PROPOSALS_READY' or type(request) is not str
            or digest(request.encode())!=plan['request_sha256']):
        raise ValueError('DAG_COPY_HANDOFF_INVALID')
    project,_=_current(plan)
    changes=_copy_changes(plan,result,project,expanded=expanded)
    output=Path(output).expanduser().resolve(strict=True)
    if not output.is_dir() or output==project.root or project.root in output.parents:
        raise ValueError('DAG_COPY_HANDOFF_OUTPUT_INVALID')
    copy={'schema':'project-copy/v1','root':str(project.root),'output':str(output),
          'snapshot_sha256':project.snapshot_sha256,'coverage':project.coverage,
          'copy_executable_paths':list(project.executable_paths),'write_scope':sorted(c['path'] for c in changes),
          'request':request,'skill':None,'test_command':[sys.executable,*work.TEST_COMMAND],
          'test_scope':'indexed source and bounded copy-only support; omitted files are unavailable',
          'model_input_bytes':0,'changes':changes,
          'dynamic_dag':{'job_id':job,'execution_sha256':result['execution_sha256'],'plan_sha256':plan['preview_sha256']}}
    if expanded:
        copy['dynamic_batch']=work._expanded_copy_binding(copy)
    work._expected(copy,db)
    return work._save(db,copy)
