"""Durable task-level admission, asynchronous readiness and bounded recovery."""
import concurrent.futures as futures
import json
import time
import difflib
from threading import Event
from . import codex_sol, project_sol
from .real_document import digest

TERMINAL_HOLD={'UNCERTAIN','REVIEW_HELD','NEEDS_CONTEXT','INVALID_PROPOSAL'}
PROVIDER_PAUSE={'PROVIDER_QUOTA','PROVIDER_RATE_LIMIT','PROVIDER_AUTH','NETWORK_UNREACHABLE'}

def init(row,tasks):
    row.setdefault('task_status',{})
    row.setdefault('task_errors',{})
    row.setdefault('review_rejections',{})
    row.setdefault('events',[])
    row.setdefault('window',min(2,row['jobs']))
    row.setdefault('window_successes',0)
    for k in tasks:
        if k in row['completed']: row['task_status'][k]='REVIEWED'
        elif k not in row['task_status'] or row['task_status'][k]=='REVIEWED':
            row['task_status'][k]='PROPOSED' if k in row['proposals'] else 'PENDING'

def event(row,k,status,reason=None):
    row['task_status'][k]=status
    row['events'].append(dict(task_id=k,status=status,reason=reason,time_ns=time.time_ns()))
    if len(row['events'])>4096: row['events']=row['events'][-4096:]
    if reason: row['task_errors'][k]=reason
    else: row['task_errors'].pop(k,None)

def recover(row,tasks):
    init(row,tasks)
    # A new process owns the lock. A reserved call may already have reached a
    # provider; do not resend it. Only its task and dependent tasks are fenced.
    for pending in row['inflight']:
        event(row,pending['task_id'],'UNCERTAIN','MISSION_INTERRUPTED_DISPATCH')
        for call in row['calls']:
            if call.get('call_id')==pending.get('call_id') and call.get('receipt') is None:
                call['error']='MISSION_INTERRUPTED_DISPATCH'
    row['inflight']=[]
    row.pop('provider_pause',None)

def window_observe(row,kind,success):
    before=row['window']
    if kind in ('PROVIDER_QUOTA','PROVIDER_RATE_LIMIT'):
        row['window']=max(1,before//2);row['window_successes']=0
    elif success:
        row['window_successes']+=1
        if row['window_successes']>=2:
            row['window']=min(row['jobs'],before+1);row['window_successes']=0
    else: row['window_successes']=0

def execute(row,tasks,req,root,out,model,approve,current,checkpoint,*,review_repair=False):
    # Imported lazily so the original mission validation/storage functions
    # remain the only implementation of scope and exact-byte checks.
    from . import next_mission as m
    init(row,tasks)
    checkpoint()
    active={}
    stop_reason=None
    provider_paused=Event()
    known_sessions={c['receipt']['thread_id'] for c in row['calls'] if isinstance(c.get('receipt'),dict) and c['receipt'].get('thread_id')}
    def task_ready(k):
        return (k not in row['completed'] and k not in {v[0] for v in active.values()}
                and row['task_status'][k] not in TERMINAL_HOLD
                and all(dep in row['completed'] for dep in tasks[k]['depends_on']))
    def make_packet(k):
        t=tasks[k];old=current(t['path']);window=m.excerpt(old,t['anchor'])
        for path in [t['path'],*t['context']]:
            if m.hash_text(m.read_source(root,path))!=row['base'][path]:
                raise ValueError('MISSION_STALE_SOURCE')
        contexts={p:m.context_excerpt(current(p),t['goal'],1000) for p in t['context']}
        if k in row['proposals']:
            p=row['proposals'][k]
            if p['base_sha256']!=m.hash_text(old) or m.load_blob(out,p['blob'])!=m.patch_text(old,window,p['edit']):
                raise ValueError('MISSION_PROPOSAL_CHANGED')
            role,pkt=m.gate_packet('mission_review',dict(task_id=k,path=t['path'],goal=t['goal'],acceptance=req[t['requirement']]['acceptance'],source=window,context=contexts,edit=p['edit'],candidate_sha256=p['blob']))
        else:
            body=dict(task_id=k,path=t['path'],goal=t['goal'],acceptance=req[t['requirement']]['acceptance'],source=window,context=contexts,base_sha256=m.hash_text(old))
            if row.get('revision',0) and k in row['repair_history'][-1]['prior_completed']:
                repair=row['repair_history'][-1]
                previous=repair['prior_completed'][k]['blob']
                prior=m.load_blob(out,previous)
                diff=''.join(difflib.unified_diff((old or '').splitlines(keepends=True),prior.splitlines(keepends=True),n=1))
                bounded=diff.encode()[:1800].decode('utf-8','ignore')
                failure=repair.get('prior',{}).get('checks',{}).get('tests',{})
                body['repair']=dict(failed_tests=repair['failed_tests'],prior_candidate_sha256=previous,prior_diff=bounded,
                                    prior_diff_truncated=len(diff.encode())>1800,assertion_diagnostics=[])
                diagnostics=failure.get('assertion_diagnostics',[])
                if isinstance(diagnostics,list):
                    # Only diagnostic keys and bounded text; normal packet
                    # secret/scope gates still run before any transmission.
                    for entry in diagnostics[:4]:
                        if isinstance(entry,dict) and entry.get('file') in repair['failed_tests']:
                            export={key:str(entry[key])[:256] for key in ('file','line','expected','actual','message') if key in entry}
                            body['repair']['assertion_diagnostics'].append(export)
            if k in row['review_rejections']:
                prev=row['review_rejections'][k][-1]
                body['review_feedback']=dict(candidate_sha256=prev['proposal']['blob'],edit=prev['proposal']['edit'],quote=prev['verdict']['quote'],reason=prev['verdict']['reason'])
            role,pkt=m.gate_packet('mission_edit',body)
        return role,pkt,old,window
    def invoke(role,packet):
        if provider_paused.is_set():
            return None,None,'MISSION_NOT_DISPATCHED_AFTER_PROVIDER_PAUSE','NOT_DISPATCHED'
        try:
            answer,receipt=model(role,packet)
            if not isinstance(answer,str) or not codex_sol.receipt_ok(receipt,digest(packet),complete=True,message=answer):
                raise ValueError('MISSION_UNBOUND_RECEIPT')
            return answer,receipt,None,None
        except Exception as exc:
            code=str(exc) if isinstance(exc,codex_sol.Failure) else 'MISSION_TRANSPORT_OR_RECEIPT_FAILURE'
            kind=getattr(exc,'failure_kind',None) or codex_sol.failure_kind(code,b'')
            if not isinstance(kind,str):kind='UNKNOWN'
            if kind in PROVIDER_PAUSE:provider_paused.set()
            return None,getattr(exc,'receipt',None),code,kind
    def admit(k,pool):
        nonlocal stop_reason
        harvest_done()
        if stop_reason is not None or provider_paused.is_set():return False
        role='mission_review' if k in row['proposals'] else 'mission_edit'
        # Keep review capacity reserved for every outstanding proposal or editor.
        review_reserved=sum(1 for key in row['proposals'] if key not in row['completed'] and row['task_status'][key] not in TERMINAL_HOLD)
        review_reserved+=sum(1 for _,r,_,_,_ in active.values() if r=='mission_edit')
        review_reserved-=sum(1 for _,r,_,_,_ in active.values() if r=='mission_review')
        needed=1 if role=='mission_review' else 2+max(0,review_reserved)
        if len(row['calls'])+needed>row['budget']:
            stop_reason='MISSION_INSUFFICIENT_CALL_BUDGET';return False
        try:
            role,packet,old,window=make_packet(k)
        except (ValueError,OSError) as exc:
            event(row,k,'NEEDS_CONTEXT',str(exc)[:180]);checkpoint();return True
        try:
            if not approve(role,packet):
                stop_reason='MISSION_TRANSFER_NOT_APPROVED';return False
        except (ValueError,OSError,RuntimeError) as exc:
            stop_reason=str(exc) if str(exc) in {'MISSION_STALE_SOURCE_BEFORE_APPROVAL','MISSION_STALE_SOURCE_AFTER_APPROVAL'} else 'MISSION_PRE_DISPATCH_AUTH_OR_APPROVAL'
            row['approval_error']=codex_sol.failure_kind(str(exc),b'')
            return False
        # User interaction may block while a sibling returns quota/auth
        # failure. Harvest those futures and do not dispatch the newly
        # approved packet if a provider-wide pause is now known.
        harvest_done()
        if stop_reason is not None or provider_paused.is_set():return False
        try:
            role2,packet2,old2,window2=make_packet(k)
            if role2!=role or packet2!=packet:raise ValueError('MISSION_PACKET_CHANGED_AFTER_APPROVAL')
        except (ValueError,OSError) as exc:
            event(row,k,'NEEDS_CONTEXT',str(exc)[:180]);checkpoint();return True
        index=len(row['calls'])
        call=dict(call_id=index+1,task_id=k,role=role,input_sha256=digest(packet),receipt=None,error=None)
        row['calls'].append(call)
        row['inflight'].append({key:call[key] for key in ('call_id','task_id','role','input_sha256')})
        event(row,k,'EDITING' if role=='mission_edit' else 'REVIEWING')
        checkpoint()  # call exists on disk before submitting external side effect
        active[pool.submit(invoke,role,packet)]=(k,role,index,old,window)
        return True
    def finish(future):
        nonlocal stop_reason
        k,role,index,old,window=active.pop(future)
        # KeyboardInterrupt/BaseException leaves the in-flight reservation;
        # on restart it fences only that task.
        answer,receipt,error,kind=future.result()
        call=row['calls'][index]
        if receipt is not None and not isinstance(receipt,dict):receipt=None;error='MISSION_RECEIPT_MALFORMED';kind='UNKNOWN'
        if receipt and receipt.get('thread_id') in known_sessions:
            error='MISSION_SESSION_REUSED';kind='UNKNOWN'
        if receipt and receipt.get('thread_id'): known_sessions.add(receipt['thread_id'])
        call.update(receipt=receipt,error=error,failure_kind=kind,dispatch_state='NOT_DISPATCHED' if kind=='NOT_DISPATCHED' else ('RETURNED' if error is None else 'UNCERTAIN'))
        window_observe(row,kind,error is None)
        if kind=='NOT_DISPATCHED':
            event(row,k,'PROPOSED' if k in row['proposals'] else 'PENDING',error)
        elif error:
            event(row,k,'UNCERTAIN',kind or error)
            if kind in PROVIDER_PAUSE:
                row['provider_pause']=kind;stop_reason=kind
        else:
            try:
                result=json.loads(answer)
                if role=='mission_edit':
                    if type(result) is dict and set(result)=={'clarify'}:
                        event(row,k,'NEEDS_CONTEXT','MISSION_MODEL_NEEDS_CONTEXT')
                    else:
                        new=m.patch_text(old,window,result);blob=m.save_blob(out,new)
                        failed_prior=(row.get('revision',0) and k in row['repair_history'][-1]['prior_completed'] and row['repair_history'][-1]['prior_completed'][k]['blob']==blob)
                        if failed_prior or any(prev['proposal']['blob']==blob for prev in row['review_rejections'].get(k,[])):
                            event(row,k,'REVIEW_HELD','MISSION_REPEATED_REJECTED_CANDIDATE')
                        else:
                            row['proposals'][k]=dict(blob=blob,base_sha256=m.hash_text(old),edit=result)
                            event(row,k,'PROPOSED')
                else:
                    p=row['proposals'][k]
                    if (type(result) is dict and set(result)=={'verdict','candidate_sha256','reason','quote'} and result['verdict']=='PASS'
                        and result['candidate_sha256']==p['blob'] and isinstance(result['reason'],str) and 12<=len(result['reason'].strip())<=1000 and isinstance(result['quote'],str) and 1<=len(result['quote'])<=512
                        and (result['quote'] in p['edit']['after'] or (not p['edit']['after'] and result['quote'] in (p['edit']['before'] or '')))):
                        row['completed'][k]=dict(blob=p['blob'],review=result);del row['proposals'][k]
                        event(row,k,'REVIEWED')
                    elif (type(result) is dict and result.keys()=={'verdict','candidate_sha256','reason','quote'}
                          and result['verdict']=='FAIL' and result['candidate_sha256']==p['blob'] and isinstance(result['reason'],str)
                          and 12<=len(result['reason'].strip())<=1000 and isinstance(result['quote'],str) and 1<=len(result['quote'])<=512
                          and result['quote'] in p['edit']['after']):
                        prior=row['review_rejections'].setdefault(k,[])
                        prior.append(dict(proposal=p,verdict=result))
                        # Explicit opt-in permits ONE revised proposal, never the same rejected hash.
                        if review_repair and len(prior)==1:
                            del row['proposals'][k];event(row,k,'PENDING','MISSION_REVIEW_REPAIR')
                        else: event(row,k,'REVIEW_HELD','MISSION_REVIEW_REJECTED')
                    else: event(row,k,'REVIEW_HELD','MISSION_REVIEW_UNSUPPORTED_OR_UNCERTAIN')
            except (ValueError,TypeError,KeyError,AttributeError):
                event(row,k,'INVALID_PROPOSAL','MISSION_INVALID_PROPOSAL_OR_REVIEW')
        row['inflight']=[v for v in row['inflight'] if v['call_id']!=call['call_id']]
        checkpoint()  # individual completion immediately durable
    def harvest_done():
        for future in sorted((f for f in active if f.done()),key=lambda f:active[f][2]):
            finish(future)
    with futures.ThreadPoolExecutor(max_workers=row['jobs']) as pool:
        while True:
            harvest_done()
            while stop_reason is None and not provider_paused.is_set():
                harvest_done()
                if stop_reason is not None or provider_paused.is_set() or len(active)>=row['window']:break
                ready=sorted((k for k in tasks if task_ready(k)),key=lambda k:(k not in row['proposals'],k))
                if not ready:break
                if not admit(ready[0],pool):break
            if not active: break
            done,_=futures.wait(active,return_when=futures.FIRST_COMPLETED)
            for future in sorted(done,key=lambda f:active[f][2]): finish(future)
    for k,t in tasks.items():
        if row['task_status'][k] not in TERMINAL_HOLD and k not in row['completed'] and any(d not in row['completed'] for d in t['depends_on']):
            event(row,k,'WAITING_DEPENDENCY','MISSION_PREREQUISITE_PENDING')
    checkpoint()
    if set(row['completed'])==set(tasks):return 'RUNNING',None
    if stop_reason:
        return 'PAUSED',stop_reason
    if any(v=='UNCERTAIN' for v in row['task_status'].values()):
        return 'UNCERTAIN','MISSION_TASK_DISPATCH_UNCERTAIN'
    return 'BLOCKED','MISSION_TASKS_HELD_OR_DEPENDENT'
