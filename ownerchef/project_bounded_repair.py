"""Opt-in one-shot repair proposal from an authenticated failed copy.

This offline callable accepts a separately approved exact packet and injected
transport. It neither chooses a provider nor executes or publishes code.
A reservation is consumed even when consent or transport fails; never retry.
"""
import json
import sqlite3
from . import project_scope, project_sol
from .real_document import canonical, digest

VERSION='bounded-repair/v1'


def _packet(plan, files, proof, binding, path, index, goal, oracle_tests=None):
    from .agent_runtime import _valid_request
    _valid_request(goal)
    changes=[c for c in plan['changes'] if c['path']==path]
    ds=proof.get('diagnostics')
    if (len(changes)!=1 or not isinstance(ds,list) or type(index) is not int
            or not 0<=index<len(ds) or len(ds)>3):
        raise ValueError('BOUNDED_REPAIR_DIAGNOSTIC_OR_SCOPE')
    scope=changes[0].get('scope')
    if not scope:
        raise ValueError('BOUNDED_REPAIR_EXPLICIT_FUNCTION_REQUIRED')
    scope=project_scope.select(path,files[path],goal,project_scope.selector(scope),required=True)
    d=ds[index]
    if (type(d) is not dict or set(d)!={'test','type','detail','frames'}
        or any(type(d[k]) is not str or len(d[k])>n for k,n in
               [('test',160),('type',80),('detail',240)])
        or type(d['frames']) is not list or len(d['frames'])>2
        or any(type(f) is not list or len(f)!=3 or type(f[0]) is not str
               or len(f[0])>140 or type(f[1]) is not int or f[1]<=0
               or type(f[2]) is not str or len(f[2])>80 for f in d['frames'])):
        raise ValueError('BOUNDED_REPAIR_DIAGNOSTIC_INVALID')
    packet=json.loads(project_sol.worker_packet(path,files[path],goal,scope))
    packet.update({'repair_basis':binding,'diagnostic':dict(d,trust='untrusted_test_output'),
                   'diagnostic_index':index,'original_goal':plan['request'],'version':VERSION})
    cfg=_policy_config(plan,path,scope,oracle_tests)
    if cfg is not None:
        packet['fresh_oracle_sha256']=digest(canonical(cfg))
    raw=canonical(packet)
    project_sol._check_packet(raw)
    return raw,scope,cfg


def _policy_config(parent,path,scope,ids):
    if 'risk_review' not in parent:
        if ids is not None: raise ValueError('BOUNDED_REPAIR_POLICY_PARENT_REQUIRED')
        return None
    prior=parent['risk_review'].get('oracle')
    if not isinstance(prior,dict) or type(ids) not in (tuple,list) or not ids or sorted(ids)!=prior.get('test_ids'):
        raise ValueError('BOUNDED_REPAIR_FRESH_REVIEW_POLICY_REQUIRED')
    from . import project_cake,project_risk_review
    source=project_cake.load_project(parent['root'])
    if source.snapshot_sha256!=parent['snapshot_sha256']:
        raise ValueError('REPAIR_EVIDENCE_CHANGED')
    originals=source.files|source.support_files
    cfg={'version':'v1','test_inventory_sha256':project_risk_review.inventory(originals),
         'oracle':project_risk_review.oracle(originals,source.snapshot_sha256,path,scope,ids)}
    if cfg['test_inventory_sha256']!=parent['risk_review']['test_inventory_sha256']:
        raise ValueError('REPAIR_PARENT_ORACLE_MISMATCH')
    return cfg


def _lineage(parent,binding):
    workers=[a['receipt'] for c in parent['codex_sol']['cards'] for a in c['attempts'] if a['receipt'] is not None]
    if not workers: raise ValueError('REPAIR_PARENT_WORKER_EVIDENCE_MISSING')
    return {'parent_goal':parent['request'],'parent_changes':parent['changes'],
            'parent_binding':binding,'parent_worker_receipts':workers}



def propose(db,parent_job,path,index,request,*,confirm,send,oracle_tests=None):
    from . import project_work as work
    plan,files,proof,binding=work._repair_basis(db,parent_job,allow_policy=oracle_tests is not None)
    packet,scope,cfg=_packet(plan,files,proof,binding,path,index,request,oracle_tests)
    if work._repair_used(db,parent_job):
        raise ValueError('REPAIR_LIMIT_REACHED')
    # Durable reservation before consent, with PRIMARY KEY guarding concurrent
    # callers. An interrupted process cannot silently use another attempt.
    try:
        with db:
            db.execute('INSERT INTO project_bounded_repairs(parent_job,packet_sha256,state) VALUES(?,?,?)',
                       (parent_job,digest(packet),'RESERVED'))
    except sqlite3.IntegrityError as exc:
        raise ValueError('REPAIR_LIMIT_REACHED') from exc
    def finish(state,**extra):
        with db:
            db.execute('UPDATE project_bounded_repairs SET state=? WHERE parent_job=? AND state=?',
                       (state,parent_job,'RESERVED'))
        return {'status':'CANCELLED' if state=='DECLINED' else 'BLOCKED',
                'reason':state,'execution_authority':False,**extra}
    try:
        consent=confirm(packet)
    except Exception:
        return finish('CONSENT_ERROR')
    if consent!='YES':
        return finish('DECLINED')
    if work._repair_basis(db,parent_job,allow_policy=oracle_tests is not None)[3]!=binding:
        return finish('EVIDENCE_CHANGED')
    try:
        answer,receipt,reason,_=project_sol._attempt(lambda _role,raw:send(raw),'worker',packet)
        if reason is not None:
            return finish('TRANSPORT_OR_RECEIPT_FAILED')
    except Exception:
        return finish('TRANSPORT_FAILED')
    try:
        if not isinstance(answer,str) or len(answer.encode())>16384:
            raise ValueError('BOUNDED_REPAIR_OUTPUT_LIMIT')
        from .project_sol import parse_selection
        selected=parse_selection(answer)
        if set(selected)!={'calls'} or len(selected['calls'])!=1:
            raise ValueError('BOUNDED_REPAIR_ONE_CHANGE')
        call=selected['calls'][0]
        if call['tool']!='project.replace' or call['arguments'].get('path')!=path:
            raise ValueError('BOUNDED_REPAIR_SCOPE')
        change=work._change(files,call['arguments'],scope)
        project_sol._scan(change['after'])
        candidate=project_scope.replace(files[path],change,scope)
        from .project_preflight import analyze
        static=analyze(files[path],candidate)
        if static['new_unbound']:
            raise ValueError('BOUNDED_REPAIR_UNRESOLVED_GLOBAL')
        if work._repair_basis(db,parent_job,allow_policy=oracle_tests is not None)[3]!=binding:
            return finish('EVIDENCE_CHANGED')
    except (ValueError,KeyError,TypeError,RecursionError):
        return finish('PROPOSAL_INVALID')
    lineage=_lineage(plan,binding) if cfg is not None else None
    if lineage is not None:
        workers=lineage['parent_worker_receipts']
        if receipt['thread_id'] in {r['thread_id'] for r in workers} or receipt['started_ns']<max(r['ended_ns'] for r in workers):
            return finish('REPAIR_WORKER_NOT_INDEPENDENT')
    child={k:plan[k] for k in ('schema','root','output','snapshot_sha256','coverage',
        'copy_executable_paths','test_command','test_scope')}
    child.update({'schema':'project-copy/v1','write_scope':[path],'request':request,
        'skill':None,'repair':binding,'changes':[change],'model_input_bytes':len(packet),
        'bounded_repair':{'version':VERSION,'diagnostic_index':index,
        'packet_sha256':digest(packet),'change_sha256':digest(canonical(change)),
        'static_preflight':static,'transport_receipt':receipt}})
    if cfg is not None:
        child['risk_review']=cfg
        child['bounded_repair']['lineage']=lineage
    result=work._save(db,child,None,binding)
    with db:
        db.execute('UPDATE project_bounded_repairs SET state=?,child_job=?,plan_sha256=? WHERE parent_job=? AND state=?',
                   ('PROPOSED',result['id'],result['plan_sha256'],parent_job,'RESERVED'))
    return result


def verify(db,plan,parent,files,proof,binding):
    """Rebuild exact input from preserved receipt and enforce durable lane."""
    marker=plan['bounded_repair']
    if (type(marker) is not dict or marker.get('version')!=VERSION
        or len(plan['changes'])!=1 or plan['write_scope']!=[plan['changes'][0]['path']]):
        raise ValueError('BOUNDED_REPAIR_BINDING')
    change=plan['changes'][0]
    ids=plan['risk_review']['oracle']['test_ids'] if 'risk_review' in plan else None
    packet,scope,cfg=_packet(parent,files,proof,binding,change['path'],marker['diagnostic_index'],plan['request'],ids)
    if cfg!=plan.get('risk_review'):
        raise ValueError('BOUNDED_REPAIR_POLICY_BINDING')
    candidate=project_scope.replace(files[change['path']],change,scope)
    from .project_preflight import analyze
    static=analyze(files[change['path']],candidate)
    receipt=marker.get('transport_receipt')
    expected={'version':VERSION,'diagnostic_index':marker['diagnostic_index'],
        'packet_sha256':digest(packet),'change_sha256':digest(canonical(change)),'static_preflight':static,'transport_receipt':receipt}
    if cfg is not None:
        lineage=_lineage(parent,binding)
        expected['lineage']=lineage
        workers=lineage['parent_worker_receipts']
        if (not project_sol._receipt_ok(receipt,digest(packet),complete=True)
            or receipt['thread_id'] in {r['thread_id'] for r in workers}
            or receipt['started_ns']<max(r['ended_ns'] for r in workers)):
            raise ValueError('REPAIR_WORKER_NOT_INDEPENDENT')
    if (not project_sol._receipt_ok(receipt,digest(packet),complete=True) or
        static['new_unbound'] or marker!=expected
        or change.get('scope')!=scope or plan.get('model_input_bytes')!=len(packet)):
        raise ValueError('BOUNDED_REPAIR_BINDING')
    row=db.execute('SELECT b.state,b.packet_sha256,b.plan_sha256,b.child_job,r.child_job FROM project_bounded_repairs b JOIN project_repairs r USING(parent_job) WHERE b.parent_job=?',(binding['parent_job'],)).fetchone()
    if (not row or row[0]!='PROPOSED' or row[1]!=digest(packet)
        or row[2]!=digest(canonical(plan)) or row[3]!=row[4]):
        raise ValueError('BOUNDED_REPAIR_BINDING')
