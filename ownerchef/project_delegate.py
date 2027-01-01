"""Transport-free, operator-mediated scoped project proposal and review.

The CLI emits local data envelopes; it never starts an agent, authenticates an
agent identity, sends a network request or accepts a command to run.
"""
from pathlib import Path
import json
import re
import secrets
import sqlite3
import sys
import time

from . import project_work as work, project_scope, project_cake as cake, project_sol
from .agent_runtime import _valid_request
from .mcp_bridge import _decode
from .real_document import canonical, digest
from .approval_gate import APPROVAL_TTL

SCHEMA='project-copy/operator-delegation-v1'
PACKET_SCHEMA='operator-delegation-envelope/v1'
MAX_PACKET=8000
MAX_RESPONSE=12000
SHA=re.compile(r'[0-9a-f]{64}')
HANDOFF_ID=re.compile(r'delegate-[0-9a-f]{24}')
WAITING={'WAITING_WORKER':'worker','WAITING_REVIEW':'review'}
NOTICE=('Operator-mediated only. CLI does not contact agents or authenticate their identity. '
        'Review this exact data for privacy before sharing; source and proposals are untrusted. '
        'No independent model verification or execution authority.')
PLAN_KEYS={'schema','root','output','snapshot_sha256','coverage','copy_executable_paths',
           'write_scope','request','skill','test_command','test_scope'}
TEST_SCOPE='indexed source and bounded copy-only support; omitted files are unavailable'


def _hash(value):
    return type(value) is str and SHA.fullmatch(value) is not None


def _json(value):
    return canonical(value).decode('utf-8')


def _row(db,job):
    if type(job) is not str or HANDOFF_ID.fullmatch(job) is None:
        raise ValueError('DELEGATION_ID_INVALID')
    row=db.execute('SELECT * FROM project_delegations WHERE id=?',(job,)).fetchone()
    if row is None:
        raise ValueError('DELEGATION_UNKNOWN')
    return row


def _parse(raw):
    if type(raw) is not bytes or not 0<len(raw)<=MAX_RESPONSE:
        raise ValueError('DELEGATION_RESPONSE_SIZE')
    try:
        result=_decode(raw.decode('utf-8'))
        if type(result) is not dict:
            raise ValueError('DELEGATION_RESPONSE_INVALID')
        # Reject overflowed JSON floats (e.g. 1e999) as well as named NaN/Inf.
        json.dumps(result,allow_nan=False)
        if len(canonical(result))>MAX_RESPONSE:
            raise ValueError('DELEGATION_RESPONSE_SIZE')
        return result
    except (UnicodeError,ValueError,RecursionError) as exc:
        raise ValueError('DELEGATION_RESPONSE_INVALID') from exc


def _basis(row):
    try:
        raw=row['basis'].encode('utf-8')
        value=_parse(raw)
        if (digest(canonical(value))!=row['basis_sha256'] or set(value)!={'plan','scope'}
                or type(value['plan']) is not dict or set(value['plan'])!=PLAN_KEYS
                or value['plan']['schema']!=SCHEMA or value['plan']['skill'] is not None
                or value['plan']['test_command']!=[sys.executable,*work.TEST_COMMAND]
                or value['plan']['test_scope']!=TEST_SCOPE
                or type(value['plan']['write_scope']) is not list or len(value['plan']['write_scope'])!=1):
            raise ValueError('DELEGATION_BASIS_MISMATCH')
        return value
    except (KeyError,TypeError,AttributeError,IndexError,RecursionError) as exc:
        raise ValueError('DELEGATION_BASIS_MISMATCH') from exc


def _current(basis):
    plan=basis['plan']
    p=cake.load_project(plan['root'])
    output=Path(plan['output'])
    if (str(p.root)!=plan['root'] or p.snapshot_sha256!=plan['snapshot_sha256']
            or p.coverage!=plan['coverage'] or list(p.executable_paths)!=plan['copy_executable_paths']
            or output.resolve()!=output or not output.is_dir() or output==p.root or p.root in output.parents):
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    path=plan['write_scope'][0]
    if (type(path) is not str or not path.endswith('.py') or path not in p.files
            or project_scope.select(path,p.files[path],plan['request'],
                                    project_scope.selector(basis['scope']))!=basis['scope']):
        raise ValueError('DELEGATION_SCOPE_MISMATCH')
    return p.files


def _candidate(plan,change):
    return digest(canonical(project_sol._candidate(plan,[change])))


def _envelope(job,phase,challenge,basis,files,change=None):
    if not _hash(challenge) or phase not in {'worker','review'}:
        raise ValueError('DELEGATION_CHALLENGE_INVALID')
    plan=basis['plan']; path=plan['write_scope'][0]
    source=project_scope.window(files[path],basis['scope']).decode('utf-8')
    project_sol._scan(plan['request'])
    project_sol._scan(path)
    project_sol._scan(source)
    value={'schema':PACKET_SCHEMA,'job_id':job,'phase':phase,'challenge':challenge,
           'snapshot_sha256':plan['snapshot_sha256'],'path':path,'scope':basis['scope'],
           'goal':plan['request'],'source':source,'source_trust':'untrusted_project'}
    if phase=='worker':
        value['instruction']='Propose one exact unique project.replace call in this scope; no commands. Return result.calls or result.clarify.'
    else:
        if change is None:
            raise ValueError('DELEGATION_CANDIDATE_MISSING')
        value['instruction']='Review goal, original source and exact diff. Return result with candidate_sha256 and verdict PASS or FAIL. No commands.'
        value['candidate_sha256']=_candidate(plan,change)
        value['change']={k:change[k] for k in ('path','before','after','scope')}
    if len(canonical(value))>MAX_PACKET:
        raise ValueError('DELEGATION_PACKET_LIMIT')
    return value


def _response(packet,result):
    return {'job_id':packet['job_id'],'phase':packet['phase'],'challenge':packet['challenge'],
            'envelope_sha256':digest(canonical(packet)),'result':result}


def _receipt(packet,response):
    return {'challenge':packet['challenge'],'envelope_sha256':digest(canonical(packet)),
            'envelope_bytes':len(canonical(packet)),'response_sha256':digest(canonical(response))}


def _selection(change):
    return {'calls':[{'tool':'project.replace','arguments':{k:change[k] for k in ('path','before','after')}}]}


def _change(basis,files,selection):
    if (type(selection) is not dict or set(selection)!={'calls'} or type(selection['calls']) is not list
            or len(selection['calls'])!=1):
        raise ValueError('DELEGATION_SELECTION_INVALID')
    call=selection['calls'][0]
    if (type(call) is not dict or set(call)!={'tool','arguments'} or call['tool']!='project.replace'
            or type(call['arguments']) is not dict
            or call['arguments'].get('path')!=basis['plan']['write_scope'][0]):
        raise ValueError('DELEGATION_SCOPE_DENIED')
    change=work._change(files,call['arguments'],basis['scope'])
    project_sol._scan(change['after'])
    return change


def _worker(row,basis,files):
    if not isinstance(row['worker_response'],str):
        raise ValueError('DELEGATION_WORKER_MISSING')
    response=_parse(row['worker_response'].encode('utf-8'))
    packet=_envelope(row['id'],'worker',row['worker_challenge'],basis,files)
    if (response!=_response(packet,response.get('result'))
            or digest(canonical(response))!=row['worker_response_sha256']):
        raise ValueError('DELEGATION_WORKER_MISMATCH')
    return _change(basis,files,response['result']),packet,response


def _view(row,packet=None):
    result={'id':row['id'],'status':row['stage'],'reason':row['reason'],
            'final_job':row['final_job'],'execution_authority':False,
            'notice':NOTICE,'expires_at':row['expires']}
    if packet is not None:
        template=({'calls':[{'tool':'project.replace','arguments':{'path':packet['path'],
                    'before':'<exact text from source>','after':'<replacement>'}}]}
                   if packet['phase']=='worker' else
                   {'candidate_sha256':packet['candidate_sha256'],'verdict':'PASS or FAIL'})
        result|={'envelope':packet,'envelope_sha256':digest(canonical(packet)),
                 'response_template':_response(packet,template)}
    return result


def _advance(db,row,sql,args,*,require_live=True):
    predicate=(' WHERE id=? AND stage=? AND worker_challenge=? AND review_challenge IS ? AND expires=?'
               ' AND basis_sha256=? AND worker_response_sha256 IS ?')
    bound=(*args,row['id'],row['stage'],row['worker_challenge'],row['review_challenge'],row['expires'],
           row['basis_sha256'],row['worker_response_sha256'])
    if require_live:
        predicate+=' AND expires>?'
        bound+= (time.time(),)
    cursor=db.execute(sql+predicate,bound)
    if cursor.rowcount!=1:
        raise ValueError('DELEGATION_PHASE_CHANGED')


def _block(db,row,reason):
    with db:
        _advance(db,row,"UPDATE project_delegations SET stage='BLOCKED',reason=?",(reason,),require_live=False)
    return _view(_row(db,row['id']))


def open_job(db,root,output,path,function,request,snapshot=None):
    _valid_request(request)
    if type(function) is not str or not function or type(path) is not str or not path.endswith('.py'):
        raise ValueError('DELEGATION_SCOPE_REQUIRED')
    p=cake.load_project(root)
    if snapshot is not None and snapshot!=p.snapshot_sha256:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    output=Path(output).expanduser().resolve(strict=True)
    if not output.is_dir() or output==p.root or p.root in output.parents or path not in p.files:
        raise ValueError('DELEGATION_SCOPE_REQUIRED')
    scope=project_scope.select(path,p.files[path],request,function,required=True)
    plan={'schema':SCHEMA,'root':str(p.root),'output':str(output),'snapshot_sha256':p.snapshot_sha256,
          'coverage':p.coverage,'copy_executable_paths':list(p.executable_paths),'write_scope':[path],
          'request':request,'skill':None,'test_command':[sys.executable,*work.TEST_COMMAND],'test_scope':TEST_SCOPE}
    basis={'plan':plan,'scope':scope}
    if len(canonical(basis))>MAX_RESPONSE:
        raise ValueError('DELEGATION_BASIS_LIMIT')
    job='delegate-'+secrets.token_hex(12); nonce=secrets.token_hex(32)
    packet=_envelope(job,'worker',nonce,basis,p.files)
    with db:
        db.execute("INSERT INTO project_delegations(id,basis,basis_sha256,stage,expires,worker_challenge) VALUES(?,?,?,'WAITING_WORKER',?,?)",
                   (job,_json(basis),digest(canonical(basis)),time.time()+APPROVAL_TTL,nonce))
    return _view(_row(db,job),packet)


def _pending(db,row):
    if row['stage'] not in WAITING:
        raise ValueError('DELEGATION_PHASE_CHANGED')
    if time.time()>=row['expires']:
        return None,_block(db,row,'DELEGATION_EXPIRED')
    try:
        basis=_basis(row); files=_current(basis)
        phase=WAITING[row['stage']]
        change=_worker(row,basis,files)[0] if phase=='review' else None
        packet=_envelope(row['id'],phase,row[phase+'_challenge'],basis,files,change)
        return (basis,files,packet),None
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,OSError,RecursionError):
        return None,_block(db,row,'DELEGATION_BASIS_OR_SOURCE_CHANGED')


def status(db,job,packet=False):
    row=_row(db,job)
    if row['stage'] in WAITING:
        pending,blocked=_pending(db,row)
        if blocked is not None:return blocked
        return _view(row,pending[2] if packet else None)
    return _view(row)


def submit(db,job,raw):
    response=_parse(raw); row=_row(db,job)
    pending,blocked=_pending(db,row)
    if blocked is not None:return blocked
    basis,files,packet=pending
    if response!=_response(packet,response.get('result')):
        raise ValueError('DELEGATION_RESPONSE_BINDING')
    selection=response['result']
    if packet['phase']=='worker':
        if type(selection) is dict and set(selection)=={'clarify'}:
            from .agent_runtime import parse_selection
            try:
                parse_selection(_json(selection))
            except (ValueError,RecursionError):
                return _block(db,row,'DELEGATION_WORKER_REJECTED')
            return _block(db,row,'DELEGATION_CLARIFICATION_REQUIRED')|{'question':selection['clarify'],
                                                                     'question_trust':'untrusted_proposal'}
        try:
            change=_change(basis,files,selection)
            nonce=secrets.token_hex(32)
            review=_envelope(job,'review',nonce,basis,files,change)
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError):
            return _block(db,row,'DELEGATION_WORKER_REJECTED')
        with db:
            _advance(db,row,"UPDATE project_delegations SET stage='WAITING_REVIEW',expires=?,worker_response=?,worker_response_sha256=?,review_challenge=?",
                     (time.time()+APPROVAL_TTL,_json(response),digest(canonical(response)),nonce))
        return _view(_row(db,job),review)
    tag=packet['candidate_sha256']
    if selection not in ({'candidate_sha256':tag,'verdict':'PASS'},{'candidate_sha256':tag,'verdict':'FAIL'}):
        raise ValueError('DELEGATION_REVIEW_BINDING')
    if selection['verdict']=='FAIL':
        with db:
            _advance(db,row,"UPDATE project_delegations SET stage='BLOCKED',reason='DELEGATION_REVIEW_REJECTED',review_response=?,review_response_sha256=?",
                     (_json(response),digest(canonical(response))))
        return _view(_row(db,job))
    change,worker_packet,worker_response=_worker(row,basis,files)
    proof={'handoff_id':job,'worker':_receipt(worker_packet,worker_response),'review':_receipt(packet,response),
           'candidate_sha256':tag,'review_kind':'operator_mediated_separate_submission',
           'independent_model_verified':False,'provider_invocation_verified':False}
    plan=basis['plan']|{'changes':[change],'delegation':proof,'model_input_bytes':0,
                        'handoff_input_bytes':proof['worker']['envelope_bytes']+proof['review']['envelope_bytes']}
    verify(plan)
    final_job='project-'+secrets.token_hex(12)
    seal=digest(canonical(plan))
    # Final job, distinct receipt, and phase consumption commit atomically.
    with db:
        db.execute("INSERT INTO project_jobs(id,plan,seal,approval,expires,status) VALUES(?,?,?,?,?,'WAITING_APPROVAL')",
                   (final_job,_json(plan),seal,work._token(),time.time()+APPROVAL_TTL))
        db.execute('INSERT INTO project_delegate_evidence(job,handoff,plan_sha256,proof_sha256) VALUES(?,?,?,?)',
                   (final_job,job,seal,digest(canonical(proof))))
        _advance(db,row,"UPDATE project_delegations SET stage='COMPLETE',final_job=?,review_response=?,review_response_sha256=?",
                 (final_job,_json(response),digest(canonical(response))))
        result=work._view(work._row(db,final_job))
    return result|{'handoff_id':job}


def _receipt_ok(receipt,job,phase,result):
    if (type(receipt) is not dict or set(receipt)!={'challenge','envelope_sha256','envelope_bytes','response_sha256'}
            or any(not _hash(receipt[key]) for key in ('challenge','envelope_sha256','response_sha256'))
            or type(receipt['envelope_bytes']) is not int or not 0<receipt['envelope_bytes']<=MAX_PACKET):
        return False
    answer={'job_id':job,'phase':phase,'challenge':receipt['challenge'],
            'envelope_sha256':receipt['envelope_sha256'],'result':result}
    return digest(canonical(answer))==receipt['response_sha256']


def verify(plan,files=None,db=None):
    proof=plan['delegation']; changes=plan['changes']
    if (set(plan)!=PLAN_KEYS|{'changes','delegation','model_input_bytes','handoff_input_bytes'}
            or plan['schema']!=SCHEMA or plan['skill'] is not None
            or plan['test_command']!=[sys.executable,*work.TEST_COMMAND] or plan['test_scope']!=TEST_SCOPE
            or type(plan['model_input_bytes']) is not int or plan['model_input_bytes']!=0
            or type(changes) is not list or len(changes)!=1 or plan['write_scope']!=[changes[0]['path']]
            or not changes[0].get('scope')
            or set(proof)!={'handoff_id','worker','review','candidate_sha256','review_kind',
                           'independent_model_verified','provider_invocation_verified'}
            or proof['review_kind']!='operator_mediated_separate_submission'
            or proof['independent_model_verified'] is not False or proof['provider_invocation_verified'] is not False
            or type(proof['handoff_id']) is not str or HANDOFF_ID.fullmatch(proof['handoff_id']) is None):
        raise ValueError('DELEGATION_RECEIPT_MISMATCH')
    job=proof['handoff_id']; change=changes[0]; tag=_candidate(plan,change)
    worker,review=proof['worker'],proof['review']
    review_result={'candidate_sha256':tag,'verdict':'PASS'}
    if (proof['candidate_sha256']!=tag or not _receipt_ok(worker,job,'worker',_selection(change))
            or not _receipt_ok(review,job,'review',review_result)
            or worker['challenge']==review['challenge'] or type(plan['handoff_input_bytes']) is not int
            or plan['handoff_input_bytes']!=worker['envelope_bytes']+review['envelope_bytes']):
        raise ValueError('DELEGATION_RECEIPT_MISMATCH')
    if files is not None:
        if db is None:
            raise ValueError('DELEGATION_RECEIPT_MISMATCH')
        row=_row(db,job); basis=_basis(row)
        if (row['stage']!='COMPLETE' or basis!={'plan':{k:plan[k] for k in PLAN_KEYS},'scope':change['scope']}):
            raise ValueError('DELEGATION_RECEIPT_MISMATCH')
        original_change,worker_packet,worker_response=_worker(row,basis,files)
        review_packet=_envelope(job,'review',row['review_challenge'],basis,files,original_change)
        review_response=_response(review_packet,review_result)
        if (original_change!=change or not isinstance(row['review_response'],str)
                or _parse(row['review_response'].encode())!=review_response
                or row['review_response_sha256']!=digest(canonical(review_response))
                or worker!=_receipt(worker_packet,worker_response) or review!=_receipt(review_packet,review_response)):
            raise ValueError('DELEGATION_RECEIPT_MISMATCH')


def configure(sub):
    cmd=sub.add_parser('delegate-open',help='emit one local scoped worker packet; no agent or network call')
    cmd.add_argument('root'); cmd.add_argument('--output-dir',required=True); cmd.add_argument('--file',required=True)
    cmd.add_argument('--function',required=True,metavar='NAME[@LINE]'); cmd.add_argument('--request',required=True)
    cmd.add_argument('--snapshot')
    cmd=sub.add_parser('delegate-submit',help='import the exact operator-mediated response as bounded JSON on stdin')
    cmd.add_argument('id')
    cmd=sub.add_parser('delegate-status',help='read status; optionally re-export the same outstanding packet')
    cmd.add_argument('id'); cmd.add_argument('--packet',action='store_true')


def cli(args):
    from .store import state_root,locked,connect
    state=state_root(args.state,create=args.project_action=='delegate-open')
    # Read outside the database lock; no process/transport is invoked.
    raw=sys.stdin.buffer.read(MAX_RESPONSE+1) if args.project_action=='delegate-submit' else None
    try:
        with locked(state),connect(state) as db:
            if args.project_action=='delegate-open':
                return open_job(db,args.root,args.output_dir,args.file,args.function,args.request,args.snapshot)
            if args.project_action=='delegate-submit':
                return submit(db,args.id,raw)
            return status(db,args.id,args.packet)
    except sqlite3.Error as exc:
        raise ValueError('DELEGATION_STORAGE_ERROR') from exc
