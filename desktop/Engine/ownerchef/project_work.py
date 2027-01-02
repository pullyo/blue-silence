"""Approval-bound multi-file copy workflow and separate trusted unittest run.

The original worktree is never written. The model cannot supply a command or
choose a destination. Test execution is explicit and NOT an OS sandbox.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from . import project_scope, file_tools, project_cake as cake, skill_registry as skills
from .real_document import canonical, digest
from .approval_gate import APPROVAL_TTL, approval_matches
from .execution_policy import child_environment, execution_policy

SCHEMA="""
CREATE TABLE IF NOT EXISTS project_jobs (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, seal TEXT NOT NULL,
 approval TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL,
 receipt TEXT, test_approval TEXT, test_expires REAL, test_receipt TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS project_proposal_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 lane TEXT NOT NULL,
 plan_sha256 TEXT NOT NULL,
 proof_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_local_batch_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 plan_sha256 TEXT NOT NULL,
 proof_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_delegations (
 id TEXT PRIMARY KEY, basis TEXT NOT NULL, basis_sha256 TEXT NOT NULL,
 stage TEXT NOT NULL, expires REAL NOT NULL, worker_challenge TEXT NOT NULL,
 review_challenge TEXT, worker_response TEXT, worker_response_sha256 TEXT,
 review_response TEXT, review_response_sha256 TEXT,
 final_job TEXT UNIQUE REFERENCES project_jobs(id), reason TEXT
);
CREATE TABLE IF NOT EXISTS project_delegate_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 handoff TEXT NOT NULL UNIQUE REFERENCES project_delegations(id),
 plan_sha256 TEXT NOT NULL, proof_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_review_contract_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 plan_sha256 TEXT NOT NULL,
 proof_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_verification_first_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 plan_sha256 TEXT NOT NULL,
 proof_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_risk_review_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 plan_sha256 TEXT NOT NULL, cfg_sha256 TEXT NOT NULL, decision_sha256 TEXT, decision TEXT
);
CREATE TABLE IF NOT EXISTS project_post_test_review_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),packet_sha256 TEXT NOT NULL,record TEXT,record_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS project_test_evidence (
 job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 receipt_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_bounded_repairs (
 parent_job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 packet_sha256 TEXT NOT NULL, state TEXT NOT NULL,
 child_job TEXT UNIQUE REFERENCES project_jobs(id), plan_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS project_repairs (
 parent_job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 child_job TEXT NOT NULL UNIQUE REFERENCES project_jobs(id)
);
"""
MAX_EDITS=4
MAX_DYNAMIC_EDITS=8
MAX_DYNAMIC_COPY_PLAN_BYTES=128*1024
# Keep retained memory small even for large suites; cap total bytes and wall time.
MAX_TEST_LOG_BYTES=8*1024*1024
TEST_LOG_TAIL_BYTES=4096
TEST_TIMEOUT_SECONDS=120
LONG_TEST_TIMEOUT_SECONDS=600
_AUTO_SKILL=object()
TEST_COMMAND=('-I','-B',str(Path(__file__).resolve().with_name('project_unittest.py')),
              'discover','-s','tests','-v')
TEST_STATES={'TESTS_PASSED','TESTS_FAILED','TESTS_UNVERIFIED'}
COUNT_KEYS={'reported_tests','passed','skipped','failures','errors',
            'expected_failures','unexpected_successes'}

def _json(x):
    return canonical(x).decode('utf-8')

def _row(db,job):
    row=db.execute("""SELECT j.*, p.lane AS proposal_lane,
                      p.plan_sha256 AS proposal_plan_sha256, p.proof_sha256 AS proposal_proof_sha256,
                      c.plan_sha256 AS contract_plan_sha256, c.proof_sha256 AS contract_proof_sha256,
                      b.plan_sha256 AS batch_plan_sha256,b.proof_sha256 AS batch_proof_sha256,
                      v.plan_sha256 AS verification_plan_sha256,v.proof_sha256 AS verification_proof_sha256,
                      r.plan_sha256 AS risk_plan_sha256,r.cfg_sha256 AS risk_cfg_sha256,r.decision_sha256 AS risk_decision_sha256,r.decision AS risk_decision,
                      d.plan_sha256 AS delegate_plan_sha256,d.proof_sha256 AS delegate_proof_sha256,
                      d.handoff AS delegate_id,h.id AS delegate_handoff_id,h.stage AS delegate_stage,h.final_job AS delegate_final_job
                      FROM project_jobs AS j LEFT JOIN project_proposal_evidence AS p ON p.job=j.id
                      LEFT JOIN project_review_contract_evidence AS c ON c.job=j.id
                      LEFT JOIN project_local_batch_evidence AS b ON b.job=j.id
                      LEFT JOIN project_verification_first_evidence AS v ON v.job=j.id
                      LEFT JOIN project_risk_review_evidence AS r ON r.job=j.id
                      LEFT JOIN project_delegate_evidence AS d ON d.job=j.id
                      LEFT JOIN project_delegations AS h ON h.final_job=j.id
                      WHERE j.id=?""",(job,)).fetchone()
    if row is None:
        raise ValueError('unknown project job')
    return row

def _token():
    return secrets.token_hex(32)

def _valid(token,expected):
    return approval_matches(token,expected)

def _plan(row):
    plan=json.loads(row['plan'])
    if digest(canonical(plan))!=row['seal']:
        raise ValueError('PLAN_MISMATCH')
    if row['batch_plan_sha256'] is not None or 'local_batch' in plan:
        if (row['batch_plan_sha256']!=row['seal'] or 'local_batch' not in plan
                or row['batch_proof_sha256']!=digest(canonical(plan['local_batch']))):
            raise ValueError('LOCAL_BATCH_EVIDENCE_MISMATCH')
        try:
            _verify_local_batch(plan)
        except (KeyError,TypeError,AttributeError,IndexError) as exc:
            raise ValueError('LOCAL_BATCH_EVIDENCE_MISMATCH') from exc
    from . import project_delegate
    if (row['delegate_plan_sha256'] is not None or row['delegate_handoff_id'] is not None or 'delegation' in plan
            or plan.get('schema')==project_delegate.SCHEMA):
        if (row['delegate_plan_sha256']!=row['seal'] or type(plan.get('delegation')) is not dict
                or plan.get('schema')!=project_delegate.SCHEMA
                or row['delegate_proof_sha256']!=digest(canonical(plan['delegation']))
                or row['delegate_stage']!='COMPLETE' or row['delegate_final_job']!=row['id']
                or row['delegate_handoff_id']!=row['delegate_id']
                or row['delegate_id']!=plan['delegation'].get('handoff_id')):
            raise ValueError('DELEGATION_RECEIPT_MISMATCH')
        try:
            project_delegate.verify(plan)
        except (KeyError,TypeError,AttributeError,IndexError,RecursionError) as exc:
            raise ValueError('DELEGATION_RECEIPT_MISMATCH') from exc
    from . import project_proposal
    if (row['proposal_lane'] is not None or plan.get('schema')==project_proposal.SCHEMA
            or 'proposal_backend' in plan):
        if (row['proposal_lane']!=project_proposal.SCHEMA
            or row['proposal_plan_sha256']!=row['seal']
            or plan.get('schema')!=project_proposal.SCHEMA or 'proposal_backend' not in plan
            or row['proposal_proof_sha256']!=digest(canonical(plan['proposal_backend']))
            or 'codex_sol' in plan):
            raise ValueError('PROPOSAL_RECEIPT_MISMATCH')
        if plan['changes']:
            try:
                project_proposal.verify(plan)
            except (KeyError,IndexError,TypeError,AttributeError,RecursionError) as exc:
                raise ValueError('PROPOSAL_RECEIPT_MISMATCH') from exc
        elif row['status']!='BLOCKED':
            raise ValueError('PROPOSAL_RECEIPT_MISMATCH')
    if row['contract_plan_sha256'] is not None or 'review_contracts' in plan:
        if (row['contract_plan_sha256']!=row['seal'] or 'review_contracts' not in plan
                or 'codex_sol' not in plan or 'proposal_backend' in plan
                or row['contract_proof_sha256']!=digest(canonical(plan['codex_sol']))):
            raise ValueError('REVIEW_CONTRACT_BINDING')
        if not plan['changes'] and row['status']!='BLOCKED':
            raise ValueError('REVIEW_CONTRACT_BINDING')
    if row['verification_plan_sha256'] is not None or 'verification_first' in plan:
        if (row['verification_plan_sha256']!=row['seal'] or plan.get('verification_first')!='v1'
                or 'codex_sol' not in plan or row['verification_proof_sha256']!=digest(canonical(plan['codex_sol']))):
            raise ValueError('VERIFICATION_FIRST_BINDING')
    if row['risk_plan_sha256'] is not None or 'risk_review' in plan:
        if (row['risk_plan_sha256']!=row['seal'] or (plan.get('verification_first')!='v1' and 'bounded_repair' not in plan)
                or row['risk_cfg_sha256']!=digest(canonical(plan.get('risk_review')))):
            raise ValueError('RISK_POLICY_BINDING')
    if 'codex_sol' in plan:
        if plan['changes']:
            from .project_sol import verify
            try:
                verify(plan)
            except (KeyError, IndexError, TypeError, AttributeError) as exc:
                raise ValueError('CODEX_RECEIPT_MISMATCH') from exc
        elif row['status'] != 'BLOCKED':
            raise ValueError('CODEX_RECEIPT_MISMATCH')
    return plan

def _block(db,job,reason):
    with db:
        db.execute("UPDATE project_jobs SET status='BLOCKED',reason=? WHERE id=?",(reason,job))
    return _view(_row(db,job))

# All expanded-lane transitions compare their exact observed row, including
# both approval tokens and both receipts. Stale preflight/control operations
# cannot overwrite an active copy/test or mint a new token over it.
_EXPANDED_STATE_FIELDS=('status','reason','seal','plan','approval','expires',
                        'test_approval','test_expires','receipt','test_receipt')


def _expanded_transition(db,row,*,deadline=None,**updates):
    allowed={'status','reason','approval','expires','test_approval','test_expires','receipt','test_receipt'}
    if not updates or not set(updates)<=allowed or deadline not in (None,'expires','test_expires'):
        raise ValueError('DYNAMIC_TRANSITION_INVALID')
    keys=tuple(updates)
    sql=("UPDATE project_jobs SET "+','.join(f"{key}=?" for key in keys)+" WHERE id=? AND "+
         ' AND '.join(f"{key} IS ?" for key in _EXPANDED_STATE_FIELDS))
    values=tuple(updates[k] for k in keys)+(row['id'],)+tuple(row[k] for k in _EXPANDED_STATE_FIELDS)
    if deadline is not None:
        sql+=f" AND {deadline}>?"
        values+=(time.time(),)
    if db.execute(sql,values).rowcount!=1:
        raise ValueError('dynamic project state or approval changed')


def _block_at(db,row,reason,expanded):
    if not expanded:
        return _block(db,row['id'],reason)
    with db:
        _expanded_transition(db,row,status='BLOCKED',reason=reason)
    return _view(_row(db,row['id']))


def _view(row):
    plan=_plan(row)
    value={'id':row['id'],'status':row['status'],'reason':row['reason'],'plan':plan,'plan_sha256':row['seal'],
            'approval':row['approval'] if row['status']=='WAITING_APPROVAL' else None,
            'receipt':json.loads(row['receipt']) if row['receipt'] else None,
            'test_approval':row['test_approval'] if row['status']=='VERIFIED_COPY' else None,
            'test_receipt':json.loads(row['test_receipt']) if row['status'] in TEST_STATES else None,
            'execution_authority':False,'os_sandbox_verified':False,
            'test_warning':'Only explicitly trusted project code may run; no OS isolation.'}
    if plan.get('verification_first')=='v1':
        value['verification_state'] = 'REVIEW_POLICY_PENDING' if row['status']=='TESTS_PASSED' else row['status'] if row['status'] in {'TESTS_FAILED','TESTS_UNVERIFIED','BLOCKED'} else 'AWAITING_INDEPENDENT_TESTS'
    if 'bounded_repair' in plan:
        value['verification_state'] = 'REVIEW_POLICY_PENDING' if row['status']=='TESTS_PASSED' else row['status'] if row['status'] in {'TESTS_FAILED','TESTS_UNVERIFIED','BLOCKED'} else 'AWAITING_INDEPENDENT_TESTS'
    if 'risk_review' in plan and row['status'] in TEST_STATES and row['risk_decision']:
        value['review_policy']=json.loads(row['risk_decision'])
        value['verification_state']=value['review_policy']['verdict']
    return value

def _change(files,args,scope=None):
    if (args.keys()!={'path','before','after'} or
        any(not isinstance(value,str) or len(value.encode('utf-8'))>4096 for value in args.values())):
        raise ValueError('invalid project edit arguments')
    path=args['path']
    original=files[path]
    if scope:
        target,syntax=project_scope.expected(path,original,args,scope)
        args=args|{'scope':scope}
    else:
        target,syntax=file_tools.expected(original,args,Path(path).suffix.lower())
    return args|{'source_sha256':digest(original),'output_sha256':digest(target),'syntax':syntax}


def _local_packet(files,paths,request,skill,prior,scopes,*,batch=None):
    tool={'name':'project.replace','description':'Propose exact unique replacement within one selected file; no execution.',
          'input_schema':{'type':'object','properties':{k:{'type':'string'} for k in ('path','before','after')},'required':['path','before','after'],'additionalProperties':False}}
    packet={'request':request,'tools':[tool],'project_edit_scope':[],'source_trust':'untrusted_project',
            'skill_guidance':skills.guidance(skill) if skill else None}
    if prior is not None:
        packet['prior_test_failure']=prior
    if batch is not None:
        packet['local_batch']=batch
    tokens=cake._tokens(request)
    for path in paths:
        if path in scopes:
            scope=scopes[path]
            packet['project_edit_scope'].append({
                'path':path,'scope':scope,'source':project_scope.window(files[path],scope).decode('utf-8')})
            continue
        lines=files[path].decode('utf-8').splitlines()
        hits=[i for i,line in enumerate(lines) if any(t in line.casefold() for t in tokens)]
        indices=sorted(set(range(min(8,len(lines))))|{j for i in hits[:6] for j in range(max(0,i-2),min(len(lines),i+3))})
        entry={'path':path,'line_count':len(lines),'preview':[]}
        packet['project_edit_scope'].append(entry)
        for i in indices:
            trial={'line':i+1,'text':lines[i][:300],'truncated':len(lines[i])>300}
            entry['preview'].append(trial)
            if len(canonical(packet))>7200:
                entry['preview'].pop()
                break
    return canonical(packet)


def _check_local_batch_dependencies(paths,links):
    for path in paths:
        seen={path}
        pending=list(links[path])
        while pending:
            target=pending.pop()
            if target in paths and target!=path:
                raise ValueError('LOCAL_BATCH_DEPENDENCY: select one file at a time')
            if target not in seen:
                seen.add(target)
                pending.extend(links[target])


def _local_batch_packet(files,path,request,skill,scope,snapshot):
    batch={'path':path,'snapshot_sha256':snapshot,
           'instruction':'Independent file edit only. Do not assume any other edit. Clarify if other files are needed.'}
    # The selector treats only request as instruction; preserve the full
    # user goal and append the operator's declared scope restriction.
    scoped_request=request+'\nController scope: '+batch['instruction']
    return _local_packet(files,[path],scoped_request,skill,None,{path:scope},batch=batch)


def _local_proposal(files,paths,request,skill,prior,infer,scopes,*,independent=False,
                    links=None,snapshot=None,ensure_current=None):
    from .agent_runtime import infer_local,parse_selection
    raw=_local_packet(files,paths,request,skill,prior,scopes)
    select=infer or infer_local
    if len(raw)<=8000:
        return parse_selection(select(raw)),len(raw),None
    if not independent:
        raise ValueError('project edit input budget exceeded')
    # No implicit decomposition: the operator must explicitly declare
    # independence; all inputs must be complete scoped windows.
    if (prior is not None or len(paths)<2 or set(scopes)!=set(paths)
            or links is None or snapshot is None or ensure_current is None):
        raise ValueError('LOCAL_BATCH_SCOPE_REQUIRED')
    _check_local_batch_dependencies(paths,links)
    # Preflight every packet before any invocation. No evidence clipping.
    packets={}
    for path in sorted(paths):
        packet=_local_batch_packet(files,path,request,skill,scopes[path],snapshot)
        if len(packet)>8000:
            raise ValueError('project edit input budget exceeded')
        packets[path]=packet
    calls=[]
    proof=[]
    for path,packet in packets.items():
        ensure_current()
        selected=parse_selection(select(packet))
        ensure_current()
        if 'clarify' in selected:
            return selected,sum(item['input_bytes'] for item in proof)+len(packet),None
        if len(selected['calls'])!=1:
            raise ValueError('PROJECT_SCOPE_DENIED')
        call=selected['calls'][0]
        args=call['arguments']
        if call['tool']!='project.replace' or args.get('path')!=path:
            raise ValueError('PROJECT_SCOPE_DENIED')
        # Independently validate each exact candidate before invoking the
        # next packet; final validation/approval still binds the whole plan.
        change=_change(files,args,scopes[path])
        proof.append({'path':path,'input_bytes':len(packet),'packet_sha256':digest(packet),
                      'source_sha256':change['source_sha256'],'window_sha256':scopes[path]['sha256'],
                      'call_sha256':digest(canonical(call))})
        calls.append(call)
    evidence={'snapshot_sha256':snapshot,'operator_declared_independent':True,
              'detected_static_dependency':False,'independent_model_verified':False,'packets':proof}
    return {'calls':calls},sum(item['input_bytes'] for item in proof),evidence


def _verify_local_batch(plan):
    evidence=plan['local_batch']
    packets=evidence['packets']
    changes=plan['changes']
    if (plan['schema']!='project-copy/v1' or any(key in plan for key in
            ('repair','codex_sol','proposal_backend','review_contracts','proposal_source'))
            or set(evidence)!={'snapshot_sha256','operator_declared_independent',
                       'detected_static_dependency','independent_model_verified','packets'}
            or evidence['snapshot_sha256']!=plan['snapshot_sha256']
            or evidence['operator_declared_independent'] is not True
            or evidence['detected_static_dependency'] is not False
            or evidence['independent_model_verified'] is not False
            or not 2<=len(packets)==len(changes)<=MAX_EDITS
            or [item['path'] for item in packets]!=plan['write_scope']
            or [change['path'] for change in changes]!=plan['write_scope']):
        raise ValueError('LOCAL_BATCH_EVIDENCE_MISMATCH')
    total=0
    for packet,change in zip(packets,changes):
        args={key:change[key] for key in ('path','before','after')}
        if (set(packet)!={'path','input_bytes','packet_sha256','source_sha256',
                          'window_sha256','call_sha256'}
                or type(packet['input_bytes']) is not int or not 0<packet['input_bytes']<=8000
                or not re.fullmatch(r'[0-9a-f]{64}',packet['packet_sha256'])
                or packet['source_sha256']!=change['source_sha256']
                or packet['window_sha256']!=change['scope']['sha256']
                or packet['call_sha256']!=digest(canonical({'tool':'project.replace','arguments':args}))):
            raise ValueError('LOCAL_BATCH_EVIDENCE_MISMATCH')
        total+=packet['input_bytes']
    if type(plan['model_input_bytes']) is not int or total!=plan['model_input_bytes']:
        raise ValueError('LOCAL_BATCH_EVIDENCE_MISMATCH')


def create(db,root,output,paths,request,*,infer=None,snapshot=None,skill_binding=_AUTO_SKILL,_repair=None,_sol=None,
           function=None,replacement=None,file_functions=None,_proposal=None,_review_contracts=False,independent=False,_dependency_context=False,_verification_first=False,_risk_review=False,_oracle_tests=None):
    from .agent_runtime import _valid_request
    _valid_request(request)
    if (independent is not False and (independent is not True or _sol is not None
            or _proposal is not None or _repair is not None or replacement is not None
            or len(paths)<2)):
        raise ValueError('LOCAL_BATCH_SCOPE_REQUIRED')
    if _review_contracts is not False and (_review_contracts is not True or _sol is None
            or _repair is not None or (function is None and file_functions is None)):
        raise ValueError('REVIEW_CONTRACT_SCOPE')
    from .project_dependencies import context_version
    dep_version=context_version(_dependency_context)
    if dep_version is not None and (_sol is None or _repair is not None or (function is None and file_functions is None)):
        raise ValueError('DEPENDENCY_CONTEXT_SCOPE')
    if _verification_first is not False and (_verification_first is not True or _sol is None or dep_version is None
            or _review_contracts or _repair is not None or function is None or len(paths)!=1 or independent):
        raise ValueError('VERIFICATION_FIRST_SCOPE')
    if (_risk_review is not False and (_risk_review is not True or not _verification_first)
            or _oracle_tests is not None and not _risk_review):
        raise ValueError('RISK_POLICY_SCOPE')
    p=cake.load_project(root)
    if snapshot is not None and snapshot != p.snapshot_sha256:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    output=Path(output).expanduser().resolve(strict=True)
    if not output.is_dir() or output==p.root or p.root in output.parents:
        raise ValueError('select existing output directory outside source project')
    files=p.files
    prior=None
    if _repair is not None:
        basis,parent_files,proof,observed=_repair_basis(db,_repair['parent_job'])
        if (_repair!=observed or basis['root']!=str(p.root) or basis['output']!=str(output)
            or basis['snapshot_sha256']!=p.snapshot_sha256
            or not set(paths)<={c['path'] for c in basis['changes']}):
            raise ValueError('REPAIR_SCOPE_OR_EVIDENCE_CHANGED')
        files=parent_files
        prior={'trust':'untrusted_test_output','parent_job':_repair['parent_job'],
               'returncode':proof['returncode'],'reported_tests':proof['reported_tests'],
               'output_tail':proof['output_tail'].encode('utf-8')[-1024:].decode('utf-8','ignore')}
    if not 1<=len(paths)<=MAX_EDITS or len(set(paths))!=len(paths) or any(x not in files for x in paths):
        raise ValueError('invalid explicitly selected write scope')
    if _proposal is not None and (len(paths)!=1 or function is None or _sol is not None
            or _repair is not None or replacement is not None or file_functions is not None):
        raise ValueError('model-plan requires exactly one explicit file and function')
    if function is not None and len(paths)!=1:
        raise ValueError('--function requires a single --file')
    explicit={}
    if file_functions is not None:
        if ((_sol is None and not independent) or _repair is not None or function is not None
                or not isinstance(file_functions,(list,tuple))):
            raise ValueError('--file-function is for parallel-plan or independent edit-plan, without --function')
        for binding in file_functions:
            if not isinstance(binding,str):
                raise ValueError('--file-function requires PATH=NAME[@LINE]')
            path,sep,target=binding.rpartition('=')
            if not sep or path not in paths or path in explicit or not target:
                raise ValueError('--file-function requires one unique selected PATH=NAME[@LINE]')
            explicit[path]=target
        if set(explicit)!=set(paths):
            raise ValueError('--file-function requires exactly one binding for each --file')
    scopes={}
    inherited={c['path']:c.get('scope') for c in basis['changes']} if _repair else {}
    for path in paths:
        original_scope=inherited.get(path)
        target=project_scope.selector(original_scope) if original_scope else explicit.get(path,function)
        scope=project_scope.select(path,files[path],request,target,required=_sol is not None or _proposal is not None)
        if scope:
            scopes[path]=scope
    if replacement is not None and (function is None or _sol or _repair):
        raise ValueError('literal replacement requires one explicit --function in edit-plan')
    skill=(skills.choose('project',request,skills.registered(db)) if skill_binding is _AUTO_SKILL
           else skills.resolve(db,skill_binding,'project'))
    plan={'schema':'project-copy/v1','root':str(p.root),'output':str(output),'snapshot_sha256':p.snapshot_sha256,
          'coverage':p.coverage,'copy_executable_paths':list(p.executable_paths),'write_scope':sorted(paths),'request':request,
          'skill':skill.metadata() if skill else None,'test_command':[sys.executable,*TEST_COMMAND],
          'test_scope':'indexed source and bounded copy-only support; omitted files are unavailable'}
    if _risk_review:
        from .project_risk_review import inventory,oracle
        plan['risk_review']={'version':'v1','test_inventory_sha256':inventory(files|p.support_files),
                            'oracle':oracle(files|p.support_files,p.snapshot_sha256,paths[0],scopes[paths[0]],_oracle_tests)}
    if _repair is not None:
        plan['repair']=_repair

    def ensure_current():
        if cake.load_project(p.root).snapshot_sha256!=p.snapshot_sha256:
            raise ValueError('STALE_PROJECT_SNAPSHOT')
        if _repair is not None and _repair_basis(db,_repair['parent_job'])[3]!=_repair:
            raise ValueError('REPAIR_EVIDENCE_CHANGED')

    reason=None
    if _proposal is not None:
        from . import project_proposal
        profile,confirm,check_profile=_proposal
        def current():
            ensure_current()
            check_profile()
        plan['schema']=project_proposal.SCHEMA
        changes,proof,reason,size=project_proposal.execute(plan,files,paths[0],scopes[paths[0]],
                                                          profile,confirm,current)
        if reason=='PROPOSAL_CONSENT_DECLINED' and proof['worker'] is None:
            return {'status':'CANCELLED','execution_authority':False}
        plan['proposal_backend']=proof
        plan['model_input_bytes']=size
    elif _sol is not None:
        from . import project_sol
        confirm,independent,executable,transport=_sol
        packets,parallel=project_sol.prepare(p,files,paths,request,independent,scopes,dependency_context=_dependency_context)
        if dep_version is not None:
            plan['dependency_context_version']=dep_version
        if _verification_first:
            plan['verification_first']='v1'
        if _review_contracts:
            from .project_review_contracts import extract
            plan['review_contracts']=extract(packets)
        if confirm(tuple(packets.values()))!='YES':
            return {'status':'CANCELLED','execution_authority':False}
        ensure_current()
        changes,proof,reason=project_sol.execute(plan,p,files,packets,parallel,executable,transport,ensure_current)
        plan['codex_sol']=proof
        plan['model_input_bytes']=sum(map(len,packets.values()))
    else:
        if replacement is not None:
            before,after=replacement
            selected={'calls':[{'tool':'project.replace','arguments':{
                'path':paths[0],'before':before,'after':after}}]}
            input_bytes=0
            plan['proposal_source']='explicit_literal'
        else:
            selected,input_bytes,batch=_local_proposal(
                files,paths,request,skill,prior,infer,scopes,independent=independent,
                links=p.links,snapshot=p.snapshot_sha256,ensure_current=ensure_current)
            if batch is not None:
                plan['local_batch']=batch
        ensure_current()
        if 'clarify' in selected:
            return {'status':'CLARIFY','question':selected['clarify'],'execution_authority':False}
        changes=[]
        used=set()
        for call in selected['calls']:
            args=call['arguments']
            path=args.get('path')
            if call['tool']!='project.replace' or not isinstance(path,str):
                raise ValueError('invalid project edit arguments')
            if path not in paths or path in used:
                raise ValueError('PROJECT_SCOPE_DENIED')
            used.add(path)
            changes.append(_change(files,args,scopes.get(path)))
        if not 1<=len(changes)<=MAX_EDITS:
            raise ValueError('project edit limit exceeded')
        plan['model_input_bytes']=input_bytes
    plan['changes']=changes
    if 'local_batch' in plan:
        _verify_local_batch(plan)
    if _sol is not None and not reason:
        project_sol.verify(plan)
    if _proposal is not None and not reason:
        project_proposal.verify(plan,files)
    return _save(db,plan,reason,_repair)


def _save(db,plan,reason=None,_repair=None):
    job='project-'+secrets.token_hex(12)
    from . import project_proposal
    seal=digest(canonical(plan))
    with db:
        outcome='BLOCKED' if reason else 'WAITING_APPROVAL'
        db.execute('INSERT INTO project_jobs(id,plan,seal,approval,expires,status,reason) VALUES(?,?,?,?,?,?,?)',
                   (job,_json(plan),seal,_token(),time.time()+APPROVAL_TTL,outcome,reason))
        if plan.get('schema')==project_proposal.SCHEMA:
            db.execute('INSERT INTO project_proposal_evidence(job,lane,plan_sha256,proof_sha256) VALUES(?,?,?,?)',
                       (job,project_proposal.SCHEMA,seal,digest(canonical(plan['proposal_backend']))))
        if 'local_batch' in plan:
            db.execute('INSERT INTO project_local_batch_evidence(job,plan_sha256,proof_sha256) VALUES(?,?,?)',
                       (job,seal,digest(canonical(plan['local_batch']))))
        if 'review_contracts' in plan:
            db.execute('INSERT INTO project_review_contract_evidence(job,plan_sha256,proof_sha256) VALUES(?,?,?)',
                       (job,seal,digest(canonical(plan['codex_sol']))))
        if 'verification_first' in plan:
            db.execute('INSERT INTO project_verification_first_evidence(job,plan_sha256,proof_sha256) VALUES(?,?,?)',
                       (job,seal,digest(canonical(plan['codex_sol']))))
        if 'risk_review' in plan:
            db.execute('INSERT INTO project_risk_review_evidence(job,plan_sha256,cfg_sha256) VALUES(?,?,?)',
                       (job,seal,digest(canonical(plan['risk_review']))))
        if _repair is not None and not reason:
            db.execute('INSERT INTO project_repairs(parent_job,child_job) VALUES(?,?)',(_repair['parent_job'],job))
        if 'review_contracts' in plan:
            checked=_view(_row(db,job))
    return checked if 'review_contracts' in plan else _view(_row(db,job))


def parallel_plan(db,root,output,paths,request,*,confirm,independent=False,executable=None,
                  snapshot=None,transport=None,function=None,file_functions=None,review_contracts=False,dependency_context=False,verification_first=False,review_policy=False,oracle_tests=None):
    return create(db,root,output,paths,request,snapshot=snapshot,skill_binding=None,function=function,
                  file_functions=file_functions,
                  _sol=(confirm,independent,executable,transport),_review_contracts=review_contracts,_dependency_context=dependency_context,_verification_first=verification_first,_risk_review=review_policy,_oracle_tests=oracle_tests)


def model_plan(db,state,root,output,paths,request,*,function,confirm,snapshot=None):
    from . import model_transport, project_sol, setup_wizard
    cfg=setup_wizard.load_settings(state)
    row=cfg.get('pending_connections',{}).get('code') if cfg else None
    if not row:
        raise ValueError('Register a pending local code endpoint first.')
    profile=model_transport.LoopbackProfile('code',row['port'],row['model'])
    if project_sol._SECRET.search(profile.model):
        raise ValueError('Potential credential in local model identifier.')
    def check_profile():
        if setup_wizard.load_settings(state)!=cfg:
            raise ValueError('STALE_PROFILE')
    return create(db,root,output,paths,request,snapshot=snapshot,skill_binding=None,
                  function=function,_proposal=(profile,confirm,check_profile))


def _test_outcome(proof):
    # Skips can also represent whole classes or individual subtests. Subtracting
    # them from testsRun would miscount. Only addSuccess proves a passing case.
    if any(type(proof.get(k)) is not int or proof[k]<0 for k in COUNT_KEYS):
        raise ValueError('TEST_RESULT_INVALID')
    failed=bool(proof['failures'] or proof['errors'] or proof['unexpected_successes'])
    if (type(proof.get('returncode')) is not int or proof['returncode']!=int(failed)
            or proof['passed']>proof['reported_tests']):
        raise ValueError('TEST_RESULT_INCONSISTENT')
    if failed:
        return 'TESTS_FAILED'
    return 'TESTS_PASSED' if proof['passed'] else 'TESTS_UNVERIFIED'


def _checked_proof(db,row,plan,receipt):
    raw=row['test_receipt']
    stored=db.execute('SELECT receipt_sha256 FROM project_test_evidence WHERE job=?',
                      (row['id'],)).fetchone()
    if (not isinstance(raw,str) or not stored or
            stored[0]!=digest(raw.encode('utf-8'))):
        raise ValueError('TEST_RECEIPT_MISMATCH')
    proof=json.loads(raw)
    if (not isinstance(proof,dict) or _test_outcome(proof)!=row['status']
        or proof.get('manifest_sha256')!=receipt['manifest_sha256']
        or proof.get('command')!=plan['test_command']
        or proof.get('plan_sha256')!=row['seal']
        or proof.get('job')!=row['id']
        or proof.get('output_trust')!='untrusted_test_output'
        or not isinstance(proof.get('output_tail'),str)
        or len(proof['output_tail'].encode('utf-8'))>12288
        or not isinstance(proof.get('output_sha256'),str)
        or re.fullmatch(r'[a-f0-9]{64}',proof['output_sha256']) is None
        or proof.get('os_sandbox_verified') is not False):
        raise ValueError('TEST_RECEIPT_MISMATCH')
    if 'output_bytes' in proof or 'output_truncated' in proof:
        size=proof.get('output_bytes')
        if (type(size) is not int or not 0<=size<=MAX_TEST_LOG_BYTES
                or type(proof.get('output_truncated')) is not bool
                or proof['output_truncated']!=(size>TEST_LOG_TAIL_BYTES)
                or type(proof.get('test_timeout_seconds')) is not int
                or proof['test_timeout_seconds'] not in {TEST_TIMEOUT_SECONDS,LONG_TEST_TIMEOUT_SECONDS}):
            raise ValueError('TEST_RECEIPT_MISMATCH')
    return proof


def _repair_basis(db,parent_job,*,allow_policy=False):
    """Recheck a failed, receipt-bound original project copy. Only one repair level."""
    row=_row(db,parent_job)
    plan=_plan(row)
    # Stage-3 policy decisions are candidate specific. Until the fresh repair
    # oracle/policy binding is integrated, do not let either repair lane
    # drop the parent's policy by converting it to a plain copy plan.
    if 'risk_review' in plan and (allow_policy is not True or not isinstance(plan['risk_review'],dict) or plan['risk_review'].get('version')!='v1'):
        raise ValueError('BOUNDED_REPAIR_FRESH_REVIEW_POLICY_REQUIRED')
    if (row['status']!='TESTS_FAILED' or plan.get('repair') is not None or 'improvement' in plan
        or 'proposal_backend' in plan):
        raise ValueError('repair requires a completed failed first-round project')
    if not row['receipt'] or not row['test_receipt']:
        raise ValueError('REPAIR_EVIDENCE_MISSING')
    receipt=json.loads(row['receipt'])
    files=_expected(plan,db)
    _check_artifact(plan,receipt,files)
    proof=_checked_proof(db,row,plan,receipt)
    if 'risk_review' in plan:
        expected=_json(_policy_decision(plan,proof,db))
        if row['risk_decision']!=expected or row['risk_decision_sha256']!=digest(expected.encode()):
            raise ValueError('REPAIR_PARENT_POLICY_MISMATCH')
    binding={'parent_job':parent_job,'parent_plan_sha256':row['seal'],
             'copy_receipt_sha256':digest(row['receipt'].encode('utf-8')),
             'test_receipt_sha256':digest(row['test_receipt'].encode('utf-8')),
             'parent_manifest_sha256':receipt['manifest_sha256'],'round':2}
    return plan,files,proof,binding


def _repair_used(db,parent_job):
    return bool(db.execute("SELECT 1 FROM project_repairs WHERE parent_job=? UNION SELECT 1 FROM project_bounded_repairs WHERE parent_job=?",(parent_job,parent_job)).fetchone())

def repair_options(db,parent_job):
    """Read-only repair candidates; a failed test does not identify a faulty file."""
    plan,_,proof,binding=_repair_basis(db,parent_job)
    if _repair_used(db,parent_job):
        raise ValueError('REPAIR_LIMIT_REACHED')
    return {'parent_job':parent_job,'request':plan['request'],
            'paths':[c['path'] for c in plan['changes']],
            'failure':{'returncode':proof['returncode'],'reported_tests':proof['reported_tests'],
                       'output_tail':proof['output_tail'].encode('utf-8')[-1024:].decode('utf-8','ignore'),
                       'trust':'untrusted_test_output'},
            'evidence':binding,'execution_authority':False}


def repair_plan(db,parent_job,paths,request,*,infer=None,confirm=None,executable=None,
                bounded=False,diagnostic_index=None,transport=None,oracle_tests=None):
    """Propose exactly one separately approved repair from a verified failed copy."""
    try:
        plan,_,_,binding=_repair_basis(db,parent_job,allow_policy=bounded is True)
    except (ValueError,OSError,KeyError,TypeError) as exc:
        # A policy denial must keep its exact reason; only an evidence check
        # can durably invalidate an existing job.
        if str(exc)!='BOUNDED_REPAIR_FRESH_REVIEW_POLICY_REQUIRED':
            status(db,parent_job,_persist_invalid=True)
        raise
    if status(db,parent_job,_persist_invalid=True)['status']=='BLOCKED':
        raise ValueError('REPAIR_EVIDENCE_MISSING')
    if bounded is not False:
        if (bounded is not True or len(paths)!=1 or confirm is None or infer is not None
                or type(diagnostic_index) is not int):
            raise ValueError('BOUNDED_REPAIR_EXPLICIT_DIAGNOSTIC_AND_CONSENT_REQUIRED')
        from .project_bounded_repair import propose
        if transport is None:
            def transport(packet):
                from . import codex_sol
                from .model_connections import _configured_cli
                if _configured_cli({'executable':executable},'codex')!='INSTALLED':
                    raise codex_sol.Failure('CODEX_EXECUTABLE_UNVERIFIED')
                send=codex_sol.CodexTransport(executable,source=Path(plan['root']))
                send.authenticate()
                return send('worker',packet)
        return propose(db,parent_job,paths[0],diagnostic_index,request,confirm=confirm,send=transport,oracle_tests=oracle_tests)
    if diagnostic_index is not None or transport is not None or oracle_tests is not None:
        raise ValueError('BOUNDED_REPAIR_REQUIRED')
    if _repair_used(db,parent_job):
        raise ValueError('REPAIR_LIMIT_REACHED')
    if not paths or not set(paths)<={c['path'] for c in plan['changes']}:
        raise ValueError('REPAIR_SCOPE_DENIED')
    sol=(confirm,False,executable,None) if confirm is not None else None
    return create(db,plan['root'],plan['output'],paths,request,infer=infer,
                  snapshot=plan['snapshot_sha256'],_repair=binding,_sol=sol,
                  skill_binding=None if sol else _AUTO_SKILL)


def _expanded_copy_binding(plan):
    """Only the complete, exact, scoped dynamic DAG/recovery lane may exceed four."""
    lanes=[name for name in ('dynamic_dag','dynamic_recovery') if name in plan]
    if len(lanes)!=1:
        raise ValueError('DYNAMIC_COPY_PROVENANCE_REQUIRED')
    allowed={'schema','root','output','snapshot_sha256','coverage','copy_executable_paths','write_scope',
             'request','skill','test_command','test_scope','model_input_bytes','changes',lanes[0]}
    body={k:v for k,v in plan.items() if k!='dynamic_batch'}
    changes=body.get('changes')
    if (set(body)!=allowed or body['schema']!='project-copy/v1' or body['skill'] is not None
            or type(body['model_input_bytes']) is not int or body['model_input_bytes']!=0
            or body['test_command']!=[sys.executable,*TEST_COMMAND]
            or body['test_scope']!='indexed source and bounded copy-only support; omitted files are unavailable'
            or type(changes) is not list or not MAX_EDITS<len(changes)<=MAX_DYNAMIC_EDITS
            or any(type(change) is not dict or type(change.get('path')) is not str
                   or type(change.get('scope')) is not dict for change in changes)
            or len(canonical(body))>MAX_DYNAMIC_COPY_PLAN_BYTES):
        raise ValueError('DYNAMIC_COPY_BATCH_LIMIT_OR_SCOPE')
    paths=[c['path'] for c in changes]
    if (paths!=sorted(paths) or len({p.casefold() for p in paths})!=len(paths)
            or body['write_scope']!=paths):
        raise ValueError('DYNAMIC_COPY_BATCH_PATHS')
    return {'version':'dynamic-copy-batch/v1','count':len(paths),
            'snapshot_sha256':body['snapshot_sha256'],'changes_sha256':digest(canonical(changes)),
            'provenance_sha256':digest(canonical(body[lanes[0]]))}


def _check_copy_width(plan):
    if type(plan.get('changes')) is not list:
        raise ValueError('DYNAMIC_COPY_BATCH_BINDING')
    if 'dynamic_batch' in plan or len(plan['changes'])>MAX_EDITS:
        try:
            expected=_expanded_copy_binding(plan)
        except (ValueError,KeyError,TypeError,UnicodeError,RecursionError) as exc:
            raise ValueError('DYNAMIC_COPY_BATCH_BINDING') from exc
        if plan.get('dynamic_batch')!=expected:
            raise ValueError('DYNAMIC_COPY_BATCH_BINDING')


def _expected(plan,db=None):
    _check_copy_width(plan)
    discovery=plan.get('discovery')
    p=cake.load_project(plan['root'],discovery=discovery is not None,
                        local_python=bool(discovery and discovery['local_python']))
    if (p.snapshot_sha256!=plan['snapshot_sha256'] or plan.get('coverage')!=p.coverage or
        plan.get('copy_executable_paths')!=list(p.executable_paths)):
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    if not set(plan['write_scope'])<=set(p.files):
        raise ValueError('PROJECT_SCOPE_DENIED')
    if 'dynamic_dag' in plan and 'dynamic_recovery' in plan:
        raise ValueError('DAG_COPY_EVIDENCE_MISMATCH')
    if 'dynamic_dag' in plan:
        from .project_dag_executor import verify_copy_binding
        verify_copy_binding(plan,db,p)
    if 'dynamic_recovery' in plan:
        from .project_recovery_executor import verify_copy_binding
        verify_copy_binding(plan,db,p)
    result=p.files|p.support_files
    if 'improvement' in plan:
        from .project_improve import basis
        result=basis(db,plan,result)
    binding=plan.get('repair')
    if binding is not None:
        if db is None:
            raise ValueError('REPAIR_EVIDENCE_MISSING')
        parent,result,repair_proof,observed=_repair_basis(db,binding['parent_job'],allow_policy='bounded_repair' in plan and 'risk_review' in plan)
        if (binding!=observed or parent['root']!=plan['root'] or parent['output']!=plan['output']
            or parent['snapshot_sha256']!=plan['snapshot_sha256']
            or not set(plan['write_scope'])<={c['path'] for c in parent['changes']}):
            raise ValueError('REPAIR_SCOPE_OR_EVIDENCE_CHANGED')
        bounded=db.execute('SELECT 1 FROM project_bounded_repairs WHERE parent_job=?',(binding['parent_job'],)).fetchone()
        if bounded or 'bounded_repair' in plan:
            if not bounded or 'bounded_repair' not in plan:
                raise ValueError('BOUNDED_REPAIR_BINDING')
            from .project_bounded_repair import verify
            verify(db,plan,parent,result,repair_proof,binding)
    if 'proposal_backend' in plan:
        from .project_proposal import verify
        verify(plan,result)
    if 'delegation' in plan:
        from . import project_delegate
        try:
            project_delegate.verify(plan,result,db)
        except (KeyError,TypeError,IndexError,AttributeError,RecursionError) as exc:
            raise ValueError('DELEGATION_RECEIPT_MISMATCH') from exc
    if 'local_batch' in plan:
        _verify_local_batch(plan)
        if db is None:
            raise ValueError('LOCAL_BATCH_EVIDENCE_MISMATCH')
        skill=skills.resolve(db,plan['skill'],'project')
        _check_local_batch_dependencies(plan['write_scope'],p.links)
        for proof,change in zip(plan['local_batch']['packets'],plan['changes'],strict=True):
            path=change['path']
            packet=_local_batch_packet(result,path,plan['request'],skill,change['scope'],plan['snapshot_sha256'])
            if len(packet)!=proof['input_bytes'] or digest(packet)!=proof['packet_sha256']:
                raise ValueError('LOCAL_BATCH_PACKET_MISMATCH')
    if 'codex_sol' in plan:
        from .project_sol import worker_packet
        packets={}
        for card,change in zip(plan['codex_sol']['cards'],plan['changes'],strict=True):
            version=plan.get('dependency_context_version')
            if version not in (None,'v1','v2'):
                raise ValueError('DEPENDENCY_CONTEXT_VERSION')
            packet=worker_packet(card['path'],result[card['path']],plan['request'],change.get('scope'),dependency_context=(True if version=='v1' else 'v2' if version=='v2' else False),files=result)
            if digest(packet)!=card['input_sha256']:
                raise ValueError('CODEX_INPUT_MISMATCH')
            packets[card['path']]=packet
        if 'review_contracts' in plan:
            from .project_review_contracts import extract
            if extract(packets)!=plan['review_contracts']:
                raise ValueError('REVIEW_CONTRACT_BINDING')
    for change in plan['changes']:
        path=change['path']
        if path not in plan['write_scope'] or digest(result[path])!=change['source_sha256']:
            raise ValueError('PROJECT_SCOPE_DENIED')
        if scope:=change.get('scope'):
            candidate=project_scope.replace(result[path],change,scope)
            verified,syntax=project_scope.expected(path,result[path],change,scope)
        else:
            candidate=file_tools.replace(result[path],change)
            verified,syntax=file_tools.expected(result[path],change,Path(path).suffix.lower())
        if candidate!=verified or digest(verified)!=change['output_sha256'] or syntax!=change['syntax']:
            raise ValueError('PROJECT_VERIFICATION_FAILED')
        if plan.get('verification_first')=='v1':
            from .project_preflight import analyze
            if plan['codex_sol']['preflight']!=[{'path':path,**analyze(result[path],candidate)}]:
                raise ValueError('CODEX_PREFLIGHT_BINDING')
        result[path]=candidate
    return result

def _manifest(files,executable):
    return {p:{'sha256':digest(data),'mode':'0700' if p in executable else '0600'}
            for p,data in files.items()}

def _check_artifact(plan,receipt,expected,*,_staged=False):
    artifact=Path(receipt['artifact'])
    prefix='.blusil-project-stage-' if _staged and 'dynamic_batch' in plan else 'blusil-project-'
    if (artifact.resolve()!=artifact or artifact.parent!=Path(plan['output']) or
        not artifact.name.startswith(prefix) or not artifact.is_dir()):
        raise ValueError('ARTIFACT_MISMATCH')
    paths=[]
    for root,dirs,files in os.walk(artifact,followlinks=False):
        for name in dirs+files:
            if (Path(root)/name).is_symlink():
                raise ValueError('ARTIFACT_MISMATCH')
        for name in files:
            paths.append((Path(root)/name).relative_to(artifact).as_posix())
            if len(paths)>cake.MAX_FILES:
                raise ValueError('ARTIFACT_MISMATCH')
    executable=set(plan['copy_executable_paths'])
    if set(paths)!=set(expected) or not executable<=set(expected):
        raise ValueError('ARTIFACT_MISMATCH')
    for path in paths:
        if cake._read_raw(artifact,path)!=(expected[path],0o700 if path in executable else 0o600):
            raise ValueError('ARTIFACT_MISMATCH')
    if (receipt['manifest_sha256']!=digest(canonical(_manifest(expected,executable))) or
        receipt['changed_paths']!=[c['path'] for c in plan['changes']] or
        receipt.get('original_preserved') is not True or receipt.get('executed') is not False):
        raise ValueError('ARTIFACT_MISMATCH')
    return artifact

def status(db,job,*,_persist_invalid=False):
    row=_row(db,job)
    plan=_plan(row)
    def invalid(reason):
        expanded='dynamic_batch' in plan
        # Running expanded work may belong to a currently active caller;
        # a status/recovery observation cannot prove termination.
        if _persist_invalid and not (expanded and row['status'] in {'RUNNING','TEST_RUNNING'}):
            return _block_at(db,row,reason,expanded)
        return _view(dict(row) | {'status':'BLOCKED','reason':reason})
    if row['status'] in {'RUNNING','TEST_RUNNING'}:
        return invalid('UNRECEIPTED_EXECUTION')
    if row['status']=='VERIFIED_COPY' or row['status'] in TEST_STATES:
        try:
            receipt=json.loads(row['receipt'])
            _check_artifact(plan,receipt,_expected(plan,db))
        except (ValueError,OSError,KeyError,TypeError):
            return invalid('ARTIFACT_OR_SOURCE_MISMATCH')
        if row['status'] in TEST_STATES:
            try:
                proof=_checked_proof(db,row,plan,receipt)
                if 'risk_review' in plan:
                    expected=_policy_decision(plan,proof,db)
                    raw=_json(expected)
                    if row['risk_decision']!=raw or row['risk_decision_sha256']!=digest(raw.encode()):
                        raise ValueError('RISK_DECISION_MISMATCH')
            except (ValueError,TypeError,KeyError):
                return invalid('TEST_RECEIPT_MISMATCH')
    value=_view(row)
    if 'risk_review' in plan and row['status'] in TEST_STATES:
        try:
            from .project_post_test_review import read
            return read(db,value)
        except (ValueError,TypeError,KeyError,AttributeError):
            return invalid('POST_TEST_REVIEW_BINDING')
    return value

def run(db,job,approval):
    row=_row(db,job)
    plan=_plan(row)
    expanded='dynamic_batch' in plan
    if row['status']!='WAITING_APPROVAL' or not _valid(approval,row['approval']) or time.time()>=row['expires']:
        raise ValueError('project approval missing, expired, mismatched or consumed')
    try:
        skills.resolve(db,plan.get('skill'),'project')
    except (ValueError,TypeError,KeyError):
        return _block_at(db,row,'SKILL_CHANGED',expanded)
    try:
        expected=_expected(plan,db)
        output=Path(plan['output'])
        if output.resolve()!=output or not output.is_dir():
            raise ValueError('STALE_OUTPUT')
    except (ValueError,OSError):
        return _block_at(db,row,'STALE_PROJECT_SNAPSHOT',expanded)
    with db:
        if expanded:
            _expanded_transition(db,row,deadline='expires',status='RUNNING')
        else:
            db.execute("UPDATE project_jobs SET status='RUNNING' WHERE id=?",(job,))
    claimed=dict(row)|{'status':'RUNNING'}
    artifact=None
    owned=None
    try:
        if expanded:
            expected=_expected(plan,db)
            if output.resolve()!=output or not output.is_dir():
                raise ValueError('STALE_OUTPUT')
        prefix='.blusil-project-stage-' if expanded else 'blusil-project-'
        artifact=Path(tempfile.mkdtemp(prefix=prefix,dir=output))
        if expanded:
            info=artifact.lstat()
            owned=(info.st_dev,info.st_ino)
        for path,content in expected.items():
            dest=artifact/path
            dest.parent.mkdir(parents=True,exist_ok=True)
            with dest.open('xb') as stream:
                stream.write(content)
            dest.chmod(0o700 if path in plan['copy_executable_paths'] else 0o600)
        receipt={'artifact':str(artifact),'manifest_sha256':digest(canonical(_manifest(expected,plan['copy_executable_paths']))),
                 'changed_paths':[c['path'] for c in plan['changes']],
                 'original_preserved':True,'executed':False,'scope':'indexed source and bounded copy-only support'}
        if expanded:
            _check_artifact(plan,receipt,_expected(plan,db),_staged=True)
        else:
            _check_artifact(plan,receipt,_expected(plan,db))
        if expanded:
            # Publish the entire checked copy by one same-filesystem rename.
            # A hard crash may leave private staging or a complete unreceipted
            # copy; neither confers execution authority or automatic resume.
            published=artifact.with_name('blusil-project-'+artifact.name.removeprefix(prefix))
            if os.path.lexists(published):
                raise ValueError('COPY_DESTINATION_EXISTS')
            os.rename(artifact,published)
            artifact=published
            receipt['artifact']=str(artifact)
            _check_artifact(plan,receipt,_expected(plan,db))
    except BaseException as exc:
        cleanup_uncertain=False
        if expanded and artifact is not None and owned is not None:
            # Never remove a path replaced by an outside writer. Local output
            # directory is operator-trusted; no malicious-host isolation claim.
            try:
                info=artifact.lstat()
                if stat.S_ISDIR(info.st_mode) and (info.st_dev,info.st_ino)==owned:
                    shutil.rmtree(artifact)
                else:
                    cleanup_uncertain=True
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_uncertain=True
        if isinstance(exc,(ValueError,OSError,KeyError,TypeError)):
            return _block_at(db,claimed,'COPY_CLEANUP_UNVERIFIED' if cleanup_uncertain else 'COPY_VERIFICATION_FAILED',expanded)
        if expanded and isinstance(exc,KeyboardInterrupt):
            _block_at(db,claimed,'COPY_CLEANUP_UNVERIFIED' if cleanup_uncertain else 'COPY_INTERRUPTED',expanded)
        raise
    with db:
        if expanded:
            _expanded_transition(db,claimed,status='VERIFIED_COPY',receipt=_json(receipt),
                                 test_approval=_token(),test_expires=time.time()+APPROVAL_TTL)
        else:
            db.execute("UPDATE project_jobs SET status='VERIFIED_COPY',receipt=?,test_approval=?,test_expires=? WHERE id=?",
                       (_json(receipt),_token(),time.time()+APPROVAL_TTL,job))
    return status(db,job)

def _tests(artifact,command,rejected=(),*,long_suite=False):
    with child_environment() as (_,env):
        return _test_child(artifact,command,rejected,env,long_suite=long_suite)


def _test_child(artifact,command,rejected,env,*,long_suite=False):
    timeout=LONG_TEST_TIMEOUT_SECONDS if long_suite or '--discovery' in command else TEST_TIMEOUT_SECONDS
    deadline=time.monotonic()+timeout
    if rejected:
        env['BLUSIL_REJECTED_PROBES']=json.dumps(rejected)
    log_tail=bytearray()
    log_size=0
    log_hash=hashlib.sha256()
    from .process_lifecycle import managed_child, terminate_group, wait_leader, TerminationUnverified
    normal=False
    # Bound the dedicated structured report while separately hashing stderr.
    report=bytearray()
    with managed_child(command,cwd=artifact,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as child:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stderr,selectors.EVENT_READ)
                selector.register(child.stdout,selectors.EVENT_READ)
                while selector.get_map():
                    if os.environ.get("BLUSIL_STOP_FILE") and os.path.exists(os.environ["BLUSIL_STOP_FILE"]):
                        raise ValueError("TEST_CANCELLED")
                    remaining=deadline-time.monotonic()
                    if remaining<=0:
                        raise ValueError('TEST_TIMEOUT')
                    for key,_ in selector.select(min(remaining,0.15)):
                        chunk=os.read(key.fileobj.fileno(),8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        if key.fileobj is child.stdout:
                            if len(report)+len(chunk)>32768:
                                raise ValueError("TEST_RESULT_LIMIT")
                            report.extend(chunk)
                            continue
                        log_size+=len(chunk)
                        if log_size>MAX_TEST_LOG_BYTES:
                            raise ValueError('TEST_OUTPUT_LIMIT')
                        log_hash.update(chunk)
                        log_tail.extend(chunk)
                        if len(log_tail)>TEST_LOG_TAIL_BYTES:
                            del log_tail[:-TEST_LOG_TAIL_BYTES]
            wait_leader(child,deadline=deadline)
            normal=True
        except TerminationUnverified as exc:
            raise ValueError("TEST_TERMINATION_UNVERIFIED") from exc
        finally:
            try:
                code=terminate_group(child,normal=normal).returncode
            except TerminationUnverified as exc:
                raise ValueError("TEST_TERMINATION_UNVERIFIED") from exc
        if not report:
            raise ValueError('TEST_RESULT_MISSING')
        counts=json.loads(report)
        extra={'loaded_targets'} if '--modules' in command else set()
        if not isinstance(counts,dict) or counts.keys()!=COUNT_KEYS | extra | {
                'suite_sha256','omitted_sha256','diagnostics'}:
            raise ValueError('TEST_RESULT_INVALID')
    return counts | {'returncode':code,'output_sha256':log_hash.hexdigest(),
            'output_bytes':log_size,'output_truncated':log_size>TEST_LOG_TAIL_BYTES,
            'test_timeout_seconds':timeout,
            'output_tail':bytes(log_tail).decode('utf-8','replace'),'output_trust':'untrusted_test_output',
            'execution_policy':execution_policy('trusted_project')}

def _policy_decision(plan,proof,db=None):
    from .project_risk_review import decision
    p=cake.load_project(plan['root'])
    change=plan['changes'][0]
    original=p.files[change['path']]
    if 'bounded_repair' in plan:
        candidate=_expected(plan,db)[change['path']]
        verdict=decision(plan,proof,original,candidate,p.files|p.support_files,digest(_json(proof).encode()))
        return verdict|{'verdict':'REVIEW_REQUIRED','claim_scope':'NO_DETERMINISTIC_VERIFICATION',
                        'literal_contract':[],'reasons':verdict['reasons']+['BOUNDED_REPAIR_REVIEW_REQUIRED']}
    candidate,_=project_scope.expected(change['path'],original,change,change['scope'])
    return decision(plan,proof,original,candidate,p.files|p.support_files,digest(_json(proof).encode()))

def test_run(db,job,approval,*,trusted=False,long_suite=False):
    row=_row(db,job)
    plan=_plan(row)
    expanded='dynamic_batch' in plan
    if (trusted is not True or type(long_suite) is not bool or row['status']!='VERIFIED_COPY' or
        not _valid(approval,row['test_approval']) or time.time()>=row['test_expires']):
        raise ValueError('exact test approval and explicit trust required')
    try:
        skills.resolve(db,plan.get('skill'),'project')
    except (ValueError,TypeError,KeyError):
        return _block_at(db,row,'SKILL_CHANGED',expanded)
    try:
        expected=_expected(plan,db)
        artifact=_check_artifact(plan,json.loads(row['receipt']),expected)
        if plan['coverage']['omitted_test_python']:
            return _block_at(db,row,'INCOMPLETE_TEST_INVENTORY',expanded)
        if not any(p.startswith('tests/') and Path(p).name.startswith('test') and p.endswith('.py') for p in expected):
            raise ValueError('no tracked unittest files')
        expected_command=[sys.executable,*TEST_COMMAND]
        if 'discovery' in plan:
            from .project_discovery import command
            expected_command=command(plan['discovery'])
        if plan['test_command']!=expected_command:
            raise ValueError('test interpreter changed')
    except (ValueError,OSError,KeyError,TypeError):
        return _block_at(db,row,'TEST_PREFLIGHT_FAILED',expanded)
    with db:
        if expanded:
            _expanded_transition(db,row,deadline='test_expires',status='TEST_RUNNING')
        else:
            db.execute("UPDATE project_jobs SET status='TEST_RUNNING' WHERE id=?",(job,))
    claimed=dict(row)|{'status':'TEST_RUNNING'}
    try:
        if expanded:
            # Recheck after acquiring the exact test intent and immediately
            # before dispatch. The same-owner FS may still race afterwards;
            # this is trusted local execution, not a filesystem sandbox.
            artifact=_check_artifact(plan,json.loads(row['receipt']),_expected(plan,db))
        rejected=plan.get('improvement',{}).get('rejected_probes',[])
        proof=_tests(artifact,plan['test_command'],rejected,long_suite=long_suite)
        outcome=_test_outcome(proof)
        if 'bounded_repair' in plan:
            _,_,parent_proof,_=_repair_basis(db,plan['repair']['parent_job'],allow_policy='risk_review' in plan)
            if (proof.get('suite_sha256')!=parent_proof.get('suite_sha256') or
                proof.get('omitted_sha256')!=parent_proof.get('omitted_sha256')):
                return _block_at(db,claimed,'BOUNDED_REPAIR_TEST_SUITE_CHANGED',expanded)
        if 'improvement' in plan:
            from .project_improve import verify_suite
            if not verify_suite(plan,proof):
                return _block_at(db,claimed,'TEST_SUITE_CHANGED',expanded)
        _check_artifact(plan,json.loads(row['receipt']),_expected(plan,db))
    except KeyboardInterrupt:
        _block_at(db,claimed,'TEST_INTERRUPTED',expanded)
        raise
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        if str(exc) in {'TEST_TERMINATION_UNVERIFIED','TEST_RESULT_LIMIT'}:
            return _block_at(db,claimed,str(exc),expanded)
        return _block_at(db,claimed,'TEST_EXECUTION_OR_ARTIFACT_FAILED',expanded)
    proof|={'manifest_sha256':json.loads(row['receipt'])['manifest_sha256'],'command':plan['test_command'],
            'job':job,'plan_sha256':row['seal'],'os_sandbox_verified':False}
    raw=_json(proof)
    policy=_json(_policy_decision(plan,proof,db)) if 'risk_review' in plan else None
    with db:
        if policy is not None:
            db.execute('UPDATE project_risk_review_evidence SET decision=?,decision_sha256=? WHERE job=?',
                       (policy,digest(policy.encode()),job))
        db.execute('INSERT INTO project_test_evidence(job,receipt_sha256) VALUES(?,?)',
                   (job,digest(raw.encode('utf-8'))))
        if expanded:
            _expanded_transition(db,claimed,status=outcome,test_receipt=raw)
        else:
            db.execute('UPDATE project_jobs SET status=?,test_receipt=? WHERE id=?',(outcome,raw,job))
    return status(db,job)

def pause(db,job):
    row=_row(db,job)
    expanded='dynamic_batch' in _plan(row)
    pending={'WAITING_APPROVAL':'PAUSED_BEFORE_EDIT','VERIFIED_COPY':'PAUSED_BEFORE_TEST'}
    if row['status'] not in pending:
        raise ValueError('pause is only supported at a safe review boundary')
    with db:
        if expanded:
            _expanded_transition(db,row,status=pending[row['status']])
        else:
            db.execute('UPDATE project_jobs SET status=? WHERE id=?',(pending[row['status']],job))
    return _view(_row(db,job))

def resume(db,job):
    row=_row(db,job)
    plan=_plan(row)
    expanded='dynamic_batch' in plan
    if row['status'] not in {'PAUSED_BEFORE_EDIT','PAUSED_BEFORE_TEST'}:
        raise ValueError('no paused project review')
    try:
        expected=_expected(plan,db)
        if row['status']=='PAUSED_BEFORE_TEST':
            _check_artifact(plan,json.loads(row['receipt']),expected)
    except (ValueError,OSError,TypeError,KeyError):
        return _block_at(db,row,'STALE_PROJECT_SNAPSHOT',expanded)
    with db:
        if row['status']=='PAUSED_BEFORE_EDIT':
            if expanded:
                _expanded_transition(db,row,status='WAITING_APPROVAL',approval=_token(),expires=time.time()+APPROVAL_TTL)
            else:
                db.execute("UPDATE project_jobs SET status='WAITING_APPROVAL',approval=?,expires=? WHERE id=?",
                           (_token(),time.time()+APPROVAL_TTL,job))
        else:
            if expanded:
                _expanded_transition(db,row,status='VERIFIED_COPY',test_approval=_token(),test_expires=time.time()+APPROVAL_TTL)
            else:
                db.execute("UPDATE project_jobs SET status='VERIFIED_COPY',test_approval=?,test_expires=? WHERE id=?",
                           (_token(),time.time()+APPROVAL_TTL,job))
    return status(db,job)

def cancel(db,job):
    row=_row(db,job)
    expanded='dynamic_batch' in _plan(row)
    if row['status'] not in {'WAITING_APPROVAL','VERIFIED_COPY','PAUSED_BEFORE_EDIT','PAUSED_BEFORE_TEST'}:
        raise ValueError('project job cannot be cancelled at this boundary')
    with db:
        if expanded:
            _expanded_transition(db,row,status='CANCELLED')
        else:
            db.execute("UPDATE project_jobs SET status='CANCELLED' WHERE id=?",(job,))
    return _view(_row(db,job))

def configure(sub):
    for action in ('dag-replan','recovery-replan'):
        p=sub.add_parser(action,help='read-only static graph drift and affected closure; never executes')
        p.add_argument('id')
    for action in ('dag-copy-plan','recovery-copy-plan'):
        p=sub.add_parser(action,help='stage a copy plan from already recorded complete proposal receipts')
        p.add_argument('id')
        p.add_argument('--request',required=True)
        p.add_argument('--output-dir',required=True)
        p.add_argument('--expanded',action='store_true',help='explicitly admit a complete bound 5–8 file copy; separate edit/test approvals still required')
    p=sub.add_parser('edit-plan')
    p.add_argument('root'); p.add_argument('--output-dir',required=True)
    p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--snapshot',help='require the reviewed project snapshot before proposing edits')
    p.add_argument('--function',metavar='NAME[@LINE]',help='Python function or Class.method, optionally centered on a line')
    p.add_argument('--file-function',action='append',metavar='PATH=NAME[@LINE]',
                   help='one explicit function per file for independent local edit-plan')
    p.add_argument('--independent',action='store_true',
                   help='declare selected edits independent; only if the combined packet exceeds 8000 bytes, allow separate bounded local proposals without independent model review')
    p.add_argument('--before',help='literal text for an offline function edit, paired with --after')
    p.add_argument('--after',help='replacement for --before; no model is invoked')
    p=sub.add_parser('parallel-plan',help='approved external Codex Sol proposals and independent review')
    p.add_argument('root'); p.add_argument('--output-dir',required=True)
    p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--snapshot',help='require the reviewed project snapshot')
    p.add_argument('--function',metavar='NAME[@LINE]',help='Python function or Class.method in one selected file')
    p.add_argument('--file-function',action='append',metavar='PATH=NAME[@LINE]',
                   help='explicit bounded function per selected file; repeat once for each --file (instead of --function)')
    p.add_argument('--independent',action='store_true',help='declare the two requested edits independent')
    p.add_argument('--review-policy',action='store_true',help='opt in to evidence-bound restricted deterministic review')
    p.add_argument('--oracle-test',action='append',help='independently reviewed exact complete suite test IDs; repeat for every test before worker runs')
    p.add_argument('--verification-first',action='store_true',help='one scoped candidate; explicit copy and trusted tests before separate review policy')
    deps=p.add_mutually_exclusive_group()
    deps.add_argument('--dependency-context',action='store_true',help='include bounded read-only relevant imports and declarations; exact packet consent applies')
    deps.add_argument('--dependency-context-v2',dest='dependency_context',action='store_const',const='v2',help='losslessly pack the same dependency context; independent review remains mandatory')
    p.add_argument('--review-contracts',action='store_true',
                   help='include exact original scoped function signatures and docstrings in independent review')
    p=sub.add_parser('model-plan',help='one bounded local model proposal and separately consented review')
    p.add_argument('root'); p.add_argument('--output-dir',required=True)
    p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--function',required=True,metavar='NAME[@LINE]')
    p.add_argument('--snapshot')
    p=sub.add_parser('repair-plan',help='propose one scoped repair from a failed project copy')
    p.add_argument('id'); p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--codex-sol',action='store_true',help='ask for fresh external consent for this repair')
    p.add_argument('--bounded-repair',action='store_true',help='one-shot exact diagnostic, no retry or fallback; requires --codex-sol and --diagnostic')
    p.add_argument('--diagnostic',type=int,metavar='INDEX',help='zero-based selector for a structured failed-test diagnostic')
    p.add_argument('--oracle-test',action='append',help='freshly re-declare every exact parent oracle ID for a risk-policy repair')
    p=sub.add_parser('review-run',help='separately consented one-shot independent review of an exact trusted test result')
    p.add_argument('id')
    for action in ('edit-run','test-run','edit-status','edit-cancel','edit-pause','edit-resume'):
        p=sub.add_parser(action); p.add_argument('id')
        if action in {'edit-run','test-run'}:
            p.add_argument('--approval',required=True)
        if action=='test-run':
            p.add_argument('--trust-project-code',action='store_true')
            p.add_argument('--long-suite',action='store_true',help='explicitly allow up to 10 minutes for this trusted test run (default 2)')

def _cli_confirm(packets):
    from .project_sol import consent_lines
    for line in consent_lines(packets):
        print(line,file=sys.stderr)
    print('Type YES: ',end='',file=sys.stderr,flush=True)
    return sys.stdin.readline(16).removesuffix('\n')


def _bounded_cli_confirm(packet):
    from .project_sol import consent_lines
    print('External transfer to OpenAI via Codex CLI (gpt-6.2-sol). Exactly one scoped repair attempt. Decline, failure, or interruption consumes this attempt. No automatic retry or review. Copy and tests require separate approvals. Review private data carefully.',file=sys.stderr)
    print('Exact packet SHA-256: '+digest(packet),file=sys.stderr)
    for line in list(consent_lines((packet,)))[1:]:
        print(line,file=sys.stderr)
    print('Type YES: ',end='',file=sys.stderr,flush=True)
    return sys.stdin.readline(16).removesuffix('\n')

def cli(args):
    from .store import state_root,locked,connect
    from .setup_wizard import infer_for,require_project_execution
    from .model_connections import require_codex_profile
    if args.project_action in {'edit-run','test-run'}:
        require_project_execution(args.state)
    state=state_root(args.state,create=args.project_action in {'edit-plan','parallel-plan','model-plan'})
    readonly=args.project_action in {'edit-status','dag-replan','recovery-replan'}
    with locked(state,read_only=readonly),connect(state,read_only=readonly) as db:
        if args.project_action in {'dag-replan','recovery-replan'}:
            if args.project_action=='dag-replan':
                from .project_dag_executor import replan_preview
            else:
                from .project_recovery_executor import replan_preview
            return replan_preview(db,args.id)
        if args.project_action in {'dag-copy-plan','recovery-copy-plan'}:
            if args.project_action=='dag-copy-plan':
                from .project_dag_executor import copy_plan
            else:
                from .project_recovery_executor import copy_plan
            return copy_plan(db,args.id,request=args.request,output=args.output_dir,expanded=args.expanded)
        if args.project_action=='edit-plan':
            if (args.before is None)!=(args.after is None):
                raise ValueError('use --before and --after together')
            replacement=None if args.before is None else (args.before,args.after)
            return create(db,args.root,args.output_dir,args.file,args.request,snapshot=args.snapshot,
                          function=args.function,replacement=replacement,independent=args.independent,
                          file_functions=args.file_function,infer=None if replacement else infer_for(args.state,'code'))
        if args.project_action=='parallel-plan':
            return parallel_plan(db,args.root,args.output_dir,args.file,args.request,confirm=_cli_confirm,
                                 independent=args.independent,executable=require_codex_profile(args.state),snapshot=args.snapshot,
                                 function=args.function,file_functions=args.file_function,review_contracts=args.review_contracts,dependency_context=args.dependency_context,verification_first=args.verification_first,review_policy=args.review_policy,oracle_tests=args.oracle_test)
        if args.project_action=='model-plan':
            from .project_proposal import preview
            def confirm(phase,profile,body):
                for line in preview(phase,profile,body):
                    print(line,file=sys.stderr)
                print('Type YES: ',end='',file=sys.stderr,flush=True)
                return sys.stdin.readline(16).removesuffix('\n')
            return model_plan(db,args.state,args.root,args.output_dir,args.file,args.request,
                              function=args.function,confirm=confirm,snapshot=args.snapshot)
        if args.project_action=='repair-plan':
            if args.bounded_repair:
                if not args.codex_sol or args.diagnostic is None or len(args.file)!=1:
                    raise ValueError('BOUNDED_REPAIR_EXPLICIT_DIAGNOSTIC_AND_CONSENT_REQUIRED')
                return repair_plan(db,args.id,args.file,args.request,confirm=_bounded_cli_confirm,
                                   executable=require_codex_profile(args.state),bounded=True,
                                   diagnostic_index=args.diagnostic,oracle_tests=args.oracle_test)
            if args.diagnostic is not None or args.oracle_test is not None:
                raise ValueError('BOUNDED_REPAIR_REQUIRED')
            if args.codex_sol:
                return repair_plan(db,args.id,args.file,args.request,confirm=_cli_confirm,
                                   executable=require_codex_profile(args.state))
            return repair_plan(db,args.id,args.file,args.request,infer=infer_for(args.state,'code'))
        if args.project_action=='review-run':
            from .project_post_test_review import run as review_run
            return review_run(db,args.id,confirm=_cli_confirm,executable=require_codex_profile(args.state))
        if args.project_action=='edit-run':
            return run(db,args.id,args.approval)
        if args.project_action=='test-run':
            # Non-interactive shell background jobs can inherit SIG_IGN on
            # exec. This explicitly approved test command still needs to
            # handle a direct interrupt, terminate the test group, and record
            # TEST_INTERRUPTED. Leave custom handlers and other commands alone.
            previous=signal.getsignal(signal.SIGINT)
            if previous!=signal.SIG_IGN:
                return test_run(db,args.id,args.approval,trusted=args.trust_project_code,long_suite=getattr(args,'long_suite',False))
            signal.signal(signal.SIGINT,signal.default_int_handler)
            try:
                return test_run(db,args.id,args.approval,trusted=args.trust_project_code,long_suite=getattr(args,'long_suite',False))
            finally:
                signal.signal(signal.SIGINT,previous)
        if args.project_action=='edit-pause':
            return pause(db,args.id)
        if args.project_action=='edit-resume':
            return resume(db,args.id)
        if args.project_action=='edit-cancel':
            return cancel(db,args.id)
        return status(db,args.id)
