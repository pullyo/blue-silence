"""Offline-only experimental reviewer context bound to an existing sealed test pass.

No provider invocation, approval creation, database state transition, or verified
adoption. Existing review packet/receipts remain unchanged. Any future use
requires a separately authorized contextual-review experiment.
"""
import json
from . import project_work as work, project_scope, project_sol, project_post_test_review as post
from . import project_dependencies as deps, project_batch_review as batch
from .real_document import canonical,digest

VERSION='experimental-context-v1'
COMPACT_VERSION='experimental-context-compact-v1'

def _eligible(value):
    plan=value['plan']
    if (value['status']!='TESTS_PASSED' or value.get('verification_state')!='REVIEW_REQUIRED'
            or 'risk_review' not in plan or plan.get('verification_first')!='v1'
            or plan.get('dependency_context_version') not in ('v1','v2')
            or 'bounded_repair' in plan or value.get('post_test_review') is not None
            or len(plan['changes'])!=1 or len(plan['write_scope'])!=1):
        raise ValueError('CONTEXT_REVIEW_SCOPE')
    return value

def _value(db,job):
    # No call to work.status(): its stale failure path mutates the job.
    # Read-only verification explicitly reproduces all sealed evidence checks.
    row=work._row(db,job);value=_eligible(work._view(row));plan=value['plan']
    for table in ('project_post_test_review_evidence','experiment_batch_review_jobs'):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
            if db.execute("SELECT 1 FROM "+table+" WHERE job=?",(job,)).fetchone():
                raise ValueError('CONTEXT_REVIEW_ALREADY_ATTEMPTED')
    expected=work._expected(plan,db)
    work._check_artifact(plan,value['receipt'],expected)
    proof=work._checked_proof(db,row,plan,value['receipt'])
    policy=work._policy_decision(plan,proof,db)
    raw=canonical(policy).decode()
    if row['risk_decision']!=raw or row['risk_decision_sha256']!=digest(raw.encode()) or value['review_policy']!=policy:
        raise ValueError('CONTEXT_REVIEW_POLICY_BINDING')
    return value

def _scope_complete(scope):
    return (scope['first']==scope['definition_first'] and scope['last']==scope['definition_last']
            and scope['stop']==scope['end'])

def _context(db,value,*,compact=False,helper=None):
    plan=value['plan'];change=plan['changes'][0];path=change['path'];scope=change.get('scope')
    if not scope or not _scope_complete(scope):
        raise ValueError('CONTEXT_REVIEW_PARTIAL_SCOPE')
    # Reconstruct exact candidate and verify the original tested artifact.
    expected=work._expected(plan,db)
    work._check_artifact(plan,value['receipt'],expected)
    from .project_cake import load_project
    p=load_project(plan['root'])
    if p.snapshot_sha256!=plan['snapshot_sha256']:
        raise ValueError('CONTEXT_REVIEW_SNAPSHOT')
    original=p.files[path];candidate=expected[path]
    if digest(original)!=change['source_sha256'] or digest(candidate)!=change['output_sha256']:
        raise ValueError('CONTEXT_REVIEW_SOURCE_BINDING')
    old=project_scope.window(original,scope)
    new_scope=project_scope.select(path,candidate,'',scope['name'],required=True)
    if not _scope_complete(new_scope):
        raise ValueError('CONTEXT_REVIEW_PARTIAL_CANDIDATE')
    new=project_scope.window(candidate,new_scope)
    # Use precisely the same already-scoped declaration context as the worker.
    version=plan['dependency_context_version']
    worker=project_sol.worker_packet(path,original,plan['request'],scope,
                                       dependency_context=True if version=='v1' else 'v2',files=p.files|p.support_files)
    card=plan['codex_sol']['cards'][0]
    if digest(worker)!=card['input_sha256']:
        raise ValueError('CONTEXT_REVIEW_WORKER_BINDING')
    w=json.loads(worker);ctx=w['dependency_context']
    if version=='v2' and deps.pack_lean(deps.unpack_lean(ctx))!=ctx:
        raise ValueError('CONTEXT_REVIEW_CONTEXT_BINDING')
    if w['source'].encode()!=old:
        raise ValueError('CONTEXT_REVIEW_WINDOW_BINDING')
    # Compact version carries the complete original window and the exact
    # unique before/after edit already present in the packet. Prove its
    # byte-for-byte reconstruction of the complete candidate window now.
    before=change['before'].encode();after=change['after'].encode()
    if old.count(before)!=1 or old.replace(before,after,1)!=new:
        raise ValueError('CONTEXT_REVIEW_RECONSTRUCTION')
    context={'version':COMPACT_VERSION if compact else VERSION,'path':path,'function':scope['name'],
            'source_snapshot_sha256':plan['snapshot_sha256'],'source_file_sha256':digest(original),
            'candidate_file_sha256':digest(candidate),'worker_packet_sha256':digest(worker),
            'original_scope_sha256':digest(old),'candidate_scope_sha256':digest(new),
            'original_scope':old.decode('utf-8'),
            'dependency_context':ctx,
            'notice':'Exact scoped original and candidate functions plus the original bounded worker declarations. '
                     'Declarations may omit semantics; use FAIL/MISSING_CONTEXT when necessary. '
                     'Tests provide bounded evidence only; not a general correctness guarantee.'}
    if compact:
        context['candidate_reconstruction']='Replace the exact unique changes[0].before in original_scope with changes[0].after once; the entire reconstructed candidate scope matches candidate_scope_sha256.'
    else:context['candidate_scope']=new.decode('utf-8')
    if helper is not None:
        from .project_review_helpers import extract
        context['helper_closure']=extract(helper,context,original,candidate,p.files,expected)
    return context

def packet(db,job,*,compact=False):
    """Construct exact contextual review packet; never sends it or changes a job."""
    v=_value(db,job)
    raw,_=post.packet(v);body=json.loads(raw)
    context=_context(db,v,compact=compact)
    evidence=body['trusted_test_evidence']
    evidence['review_context_version']=COMPACT_VERSION if compact else VERSION
    evidence['review_context_sha256']=digest(canonical(context))
    body['review_context']=context
    body['candidate_sha256']=digest(canonical(evidence))
    result=canonical(body)
    project_sol._check_packet(result)
    return result,body['candidate_sha256']

def batch_packet(db,jobs,*,compact=False):
    """Construct only a bound contextual two-to-four-item wire packet."""
    values=[_value(db,j) for j in jobs]
    # Preserve existing independent scope, root isolation and eligibility rules.
    # Base pack check is conservative and never widens allowed selection.
    batch.prepare(values)
    items=[]
    for job in jobs:
        raw,_=packet(db,job,compact=compact)
        items.append({'item_sha256':digest(raw),'review':json.loads(raw)})
    if len({i['item_sha256'] for i in items})!=len(items):
        raise ValueError('CONTEXT_REVIEW_DUPLICATE')
    tag=digest(canonical(items))
    result=canonical({'version':COMPACT_VERSION if compact else VERSION,'batch_sha256':tag,'items':items})
    project_sol._check_packet(result)
    return result

def verify_packet(db,job,raw,*,compact=False):
    """Rebuild from the sealed artifact; mismatch never becomes evidence."""
    expected,tag=packet(db,job,compact=compact)
    if expected!=raw:raise ValueError('CONTEXT_REVIEW_PACKET_MISMATCH')
    return tag

def verify_batch_packet(db,jobs,raw,*,compact=False):
    if batch_packet(db,jobs,compact=compact)!=raw:raise ValueError('CONTEXT_REVIEW_BATCH_MISMATCH')
    return digest(raw)
