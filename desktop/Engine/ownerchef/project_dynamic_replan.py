"""Candidate static import drift and read-only exact replan evidence.
No runtime dependency claims, execution authority, or automatic replay.
"""
from dataclasses import replace
import hmac
import re

from . import project_dynamic as dynamic, project_cake as cake, project_scope
from .real_document import canonical,digest


def _edges(paths,graph):
    return {(paths[i],paths[d]) for i,deps in enumerate(graph) for d in deps}


def candidate_report(plan,project,changes):
    graph=dynamic.validate_current(plan,project)
    cards=plan['cards']
    paths=[card['path'] for card in cards]
    if (type(changes) is not list or len(changes)!=len(cards)
            or [change.get('path') for change in changes]!=paths):
        raise ValueError('DYNAMIC_CANDIDATE_SCOPE')
    files=dict(project.files)
    observations=[]
    for card,change in zip(cards,changes,strict=True):
        path=card['path']
        if (type(change) is not dict or change.get('scope')!=card['scope']
                or change.get('source_sha256')!=card['source_sha256']
                or digest(files[path])!=card['source_sha256']):
            raise ValueError('DYNAMIC_CANDIDATE_SCOPE')
        candidate,syntax=project_scope.expected(path,files[path],change,card['scope'])
        if digest(candidate)!=change['output_sha256'] or syntax!=change['syntax']:
            raise ValueError('DYNAMIC_CANDIDATE_HASH')
        files[path]=candidate
        observations.append({'path':path,'source_sha256':card['source_sha256'],'candidate_sha256':change['output_sha256']})
    symbols,links=cake._graph(files)
    observed=replace(project,files=files,symbols=symbols,links=links)
    candidate_graph=dynamic._dependencies(observed,paths)
    source_graph=dynamic._dependencies(project,paths)
    approved_edges=_edges(paths,graph)
    source_edges=_edges(paths,source_graph)
    candidate_edges=_edges(paths,candidate_graph)
    added=candidate_edges-approved_edges
    ambiguous=dynamic._ambiguous(observed,paths)
    unrepresentable=sorted({p for edge in added for p in edge if '=' in p})
    suggested=sorted(set(plan.get('declared_dependencies',[]))|{f'{a}={b}' for a,b in added if '=' not in a and '=' not in b})
    # Compute cycles from the actual observed pairs, not their CLI rendering.
    union_edges=approved_edges|candidate_edges
    proposed_graph=tuple(tuple(i for i,p in enumerate(paths) if (a,p) in union_edges) for a in paths)
    cyclic=bool(dynamic._waves(proposed_graph)[1])
    affected={p for edge in added for p in edge}|set(ambiguous)
    while more:={a for a,b in union_edges if b in affected}-affected:
        affected.update(more)
    value={'schema':'project-static-replan/v1','status':'HOLD' if added or ambiguous or cyclic else 'COMPATIBLE_STATIC_GRAPH',
           'plan_sha256':plan['preview_sha256'],'snapshot_sha256':plan['snapshot_sha256'],
           'source_static_graph':[list(row) for row in source_graph],
           'candidate_static_graph':[list(row) for row in candidate_graph],
           'added_unapproved_edges':[{'dependent':a,'prerequisite':b} for a,b in sorted(added)],
           'removed_static_edges':[{'dependent':a,'prerequisite':b} for a,b in sorted(source_edges-candidate_edges)],
           'ambiguous_paths':ambiguous,'affected_paths':sorted(affected),
           'suggested_declared_dependencies':suggested,'replan_available':bool(added) and not ambiguous and not cyclic and not unrepresentable,
           'unrepresentable_declaration_paths':unrepresentable,
           'proposed_cycle':cyclic,'observations':observations,'execution_authority':False,
           'runtime_dependencies_verified':False,'reuse_authorized':False}
    return value|{'observation_sha256':digest(canonical(value))}


def replan_report(plan,project,changes,execution):
    if type(execution) is not dict:
        raise ValueError('DYNAMIC_REPLAN_EXECUTION_IDENTITY')
    schema=execution.get('schema')
    identity={
        'project-dag-execution/v1':('plan_sha256','dag-'),
        'project-recovery-execution/v1':('prior_plan_sha256','recovery-'),
    }.get(schema) if isinstance(schema,str) else None
    if identity is None:
        raise ValueError('DYNAMIC_REPLAN_EXECUTION_IDENTITY')
    plan_key,prefix=identity
    job=execution.get('job_id')
    seal=execution.get('execution_sha256')
    if (type(job) is not str or not re.fullmatch(prefix+'[0-9a-f]{24}',job)
            or execution.get(plan_key)!=plan.get('preview_sha256')
            or execution.get('snapshot_sha256')!=plan.get('snapshot_sha256')
            or execution.get('execution_authority') is not False
            or execution.get('independent_verification') is not False
            or type(seal) is not str or not re.fullmatch('[0-9a-f]{64}',seal)
            or not hmac.compare_digest(seal,digest(canonical({k:v for k,v in execution.items() if k!='execution_sha256'})))):
        raise ValueError('DYNAMIC_REPLAN_EXECUTION_IDENTITY')
    report=candidate_report(plan,project,changes)
    if report['status']!='HOLD' or execution.get('status')!='PROPOSALS_HELD_DEPENDENCY':
        raise ValueError('DYNAMIC_REPLAN_NOT_HELD')
    # These local hash/identity checks do not authenticate a ledger writer.
    # Public callers also re-read exact ledger and proposal receipts.
    value=report|{'prior_job':execution['job_id'],'prior_execution_sha256':execution['execution_sha256']}
    return value|{'replan_sha256':digest(canonical(value))}
