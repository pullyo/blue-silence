"""Explicit host-registered, versioned proposal adapters.

No entry-point discovery, executable import, command transport, model call,
or automatic fallback. Registration is a host trust boundary: the descriptor
identifies a protocol implementation, not signed code or an OS sandbox.
"""
from dataclasses import dataclass
import hmac
import json
from pathlib import Path
import sqlite3
import re
import secrets
import time

from . import project_dag_executor as dag, project_scope
from .approval_gate import APPROVAL_TTL, approval_matches
from .real_document import canonical, digest
from .store import connect

_CAPABILITY='project-proposal'
_TASK='project-function-edit'
_REQUEST='project-worker-request/v1'
_RECEIPT='project-worker-receipt/v1'
_SQL="""CREATE TABLE IF NOT EXISTS project_worker_runs (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
 card_id TEXT NOT NULL, descriptor TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL,
 request_sha256 TEXT NOT NULL, grant_sha256 TEXT NOT NULL, approval_sha256 TEXT NOT NULL,
 expires REAL NOT NULL, status TEXT NOT NULL, result TEXT, result_sha256 TEXT)"""


def _hash(value):return digest(canonical(value))
def _json(value):return canonical(value).decode('utf-8')
def _same(a,b):
    return type(a) is str and type(b) is str and re.fullmatch('[0-9a-f]{64}',a) is not None and hmac.compare_digest(a,b)


@dataclass(frozen=True, slots=True)
class WorkerDescriptor:
    worker_id:str
    version:str
    capabilities:tuple[str,...]
    task_types:tuple[str,...]

    def __post_init__(self):
        if (type(self.worker_id) is not str or not re.fullmatch('[a-z][a-z0-9_-]{0,47}',self.worker_id)
                or type(self.version) is not str or not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}',self.version)
                or type(self.capabilities) is not tuple or self.capabilities!=(_CAPABILITY,)
                or type(self.task_types) is not tuple or self.task_types!=(_TASK,)):
            raise ValueError('WORKER_DESCRIPTOR_UNSUPPORTED')

    def wire(self):
        return {'schema':'project-worker-descriptor/v1','worker_id':self.worker_id,'version':self.version,
                'capabilities':list(self.capabilities),'task_types':list(self.task_types)}


def _request(plan,card_id,descriptor):
    project,graph=dag._current(plan)
    matches=[(i,card) for i,card in enumerate(plan['cards']) if card['card_id']==card_id]
    if len(matches)!=1:raise ValueError('WORKER_TASK_UNKNOWN')
    i,card=matches[0]
    if graph[i]:raise ValueError('WORKER_DEPENDENCY_PROVENANCE_REQUIRED')
    if not card['scope']:raise ValueError('WORKER_SCOPE_REQUIRED')
    source=project_scope.window(project.files[card['path']],card['scope']).decode('utf-8')
    value={'schema':_REQUEST,'worker':descriptor,'capability':_CAPABILITY,'task_type':_TASK,
           'plan_sha256':plan['preview_sha256'],'snapshot_sha256':plan['snapshot_sha256'],
           'card':card,'source':source,'execution_authority':False}
    if len(canonical(value))>16384:raise ValueError('WORKER_REQUEST_TOO_LARGE')
    return value|{'request_sha256':_hash(value)},project


def _row(db,job):
    if type(job) is not str or not re.fullmatch('worker-[0-9a-f]{24}',job):
        raise ValueError('WORKER_JOB_INVALID')
    try:row=db.execute('SELECT * FROM project_worker_runs WHERE id=?',(job,)).fetchone()
    except Exception as exc:
        # No table on read-only empty state; never initialize it from status.
        raise ValueError('WORKER_JOB_UNKNOWN') from exc
    if row is None:raise ValueError('WORKER_JOB_UNKNOWN')
    return row


def _grant(row):
    return {'schema':'project-worker-grant/v1','job_id':row['id'],'plan_sha256':row['plan_sha256'],
            'card_id':row['card_id'],'descriptor_sha256':row['descriptor_sha256'],
            'request_sha256':row['request_sha256'],'expires':row['expires'],
            'approval_sha256':row['approval_sha256'],'action':'invoke-registered-proposal-adapter'}


def _binding(row):
    plan=json.loads(row['plan']);desc=json.loads(row['descriptor'])
    if (not _same(row['plan_sha256'],_hash(plan)) or not _same(row['descriptor_sha256'],_hash(desc))
            or not _same(row['grant_sha256'],_hash(_grant(row)))):
        raise ValueError('WORKER_LEDGER_MISMATCH')
    return plan,desc


def _result(row,status,attempt=None,reason=None):
    value={'schema':_RECEIPT,'job_id':row['id'],'grant_sha256':row['grant_sha256'],
           'request_sha256':row['request_sha256'],'descriptor_sha256':row['descriptor_sha256'],
           'status':status,'attempt':attempt,'reason':reason,
           'execution_authority':False,'independent_verification':False}
    return value|{'receipt_sha256':_hash(value)}


class Registry:
    """Host explicitly registers Python callables; untrusted files never load code."""
    def __init__(self):self._adapters={}

    def register(self,descriptor,callback,*,trusted=False):
        if trusted is not True or type(descriptor) is not WorkerDescriptor or not callable(callback):
            raise ValueError('WORKER_HOST_REGISTRATION_REQUIRED')
        key=(descriptor.worker_id,descriptor.version)
        if key in self._adapters:raise ValueError('WORKER_IDENTITY_ALREADY_REGISTERED')
        self._adapters[key]=(descriptor,callback)

    def _resolve(self,worker_id,version,capability=_CAPABILITY,task_type=_TASK):
        if type(worker_id) is not str or type(version) is not str:
            raise ValueError('WORKER_IDENTITY_UNKNOWN')
        entry=self._adapters.get((worker_id,version))
        if entry is None:raise ValueError('WORKER_IDENTITY_UNKNOWN')
        desc,cb=entry
        if capability not in desc.capabilities or task_type not in desc.task_types:
            raise ValueError('WORKER_CAPABILITY_DENIED')
        return desc.wire(),cb

    def issue(self,db,plan,card_id,*,worker_id,version,capability=_CAPABILITY,task_type=_TASK):
        desc,_=self._resolve(worker_id,version,capability,task_type)
        plan=json.loads(_json(plan))
        request,_=_request(plan,card_id,desc)
        job='worker-'+secrets.token_hex(12)
        token=secrets.token_hex(32)
        row={'id':job,'plan':_json(plan),'plan_sha256':_hash(plan),'card_id':card_id,
             'descriptor':_json(desc),'descriptor_sha256':_hash(desc),'request_sha256':request['request_sha256'],
             'approval_sha256':digest(token.encode()),'expires':time.time()+APPROVAL_TTL}
        row['grant_sha256']=_hash(_grant(row))
        with db:
            db.execute(_SQL)
            db.execute("""INSERT INTO project_worker_runs(id,plan,plan_sha256,card_id,descriptor,descriptor_sha256,
                         request_sha256,grant_sha256,approval_sha256,expires,status) VALUES(?,?,?,?,?,?,?,?,?,?,'WAITING_APPROVAL')""",
                       tuple(row[k] for k in ('id','plan','plan_sha256','card_id','descriptor','descriptor_sha256','request_sha256',
                                             'grant_sha256','approval_sha256','expires')))
        # Exact outbound scope visible to the host before granting its token.
        return {'id':job,'status':'WAITING_APPROVAL','approval':token,'expires_at':row['expires'],
                'request':request,'grant_sha256':row['grant_sha256'],'execution_authority':False}

    def execute(self,db,job,approval):
        row=_row(db,job);plan,desc=_binding(row)
        if (row['status']!='WAITING_APPROVAL' or type(approval) is not str
                or not re.fullmatch('[0-9a-f]{64}',approval)
                or not approval_matches(digest(approval.encode()),row['approval_sha256'])
                or time.time()>=row['expires']):
            raise ValueError('WORKER_APPROVAL_INVALID')
        current,callback=self._resolve(desc['worker_id'],desc['version'])
        request,project=_request(plan,row['card_id'],current)
        if current!=desc or not _same(request['request_sha256'],row['request_sha256']):
            raise ValueError('WORKER_REQUEST_CHANGED')
        with db:
            changed=db.execute("""UPDATE project_worker_runs SET status='RUNNING'
                    WHERE id=? AND status='WAITING_APPROVAL' AND grant_sha256=? AND approval_sha256=? AND expires>?
                    AND plan_sha256=? AND descriptor_sha256=? AND request_sha256=?""",
                    (job,row['grant_sha256'],row['approval_sha256'],time.time(),row['plan_sha256'],
                     row['descriptor_sha256'],row['request_sha256']))
            if changed.rowcount!=1:raise ValueError('WORKER_APPROVAL_ALREADY_CONSUMED')
        # Claim is durable before callback. BaseException/crash leaves RUNNING,
        # whose read-only status is UNKNOWN and can never be replayed.
        try:
            fresh,project=_request(plan,row['card_id'],current)
            if fresh!=request:raise ValueError('WORKER_REQUEST_CHANGED')
            if time.time()>=row['expires']:raise ValueError('WORKER_APPROVAL_EXPIRED')
        except (ValueError,OSError,KeyError) as exc:
            result=_result(row,'REJECTED',reason='WORKER_APPROVAL_EXPIRED' if str(exc)=='WORKER_APPROVAL_EXPIRED' else 'WORKER_REQUEST_CHANGED')
        else:
            try:raw=callback(json.loads(_json(request)))
            except Exception:result=_result(row,'UNKNOWN',reason='WORKER_CALLBACK_UNCONFIRMED')
            else:
                try:
                    if type(raw) is dict and raw.get('outcome')=='UNKNOWN':
                        if set(raw)!={'outcome','reason'} or type(raw['reason']) is not str or not re.fullmatch('[A-Z][A-Z0-9_]{0,79}',raw['reason']):
                            raise ValueError('WORKER_UNKNOWN_MALFORMED')
                        result=_result(row,'UNKNOWN',reason='WORKER_CALLBACK_UNCONFIRMED')
                    else:
                        current_request,project=_request(plan,row['card_id'],current)
                        if current_request!=request:raise ValueError('WORKER_REQUEST_CHANGED')
                        if type(raw) is not dict or len(canonical(raw))>16384:raise ValueError('WORKER_OUTPUT_TOO_LARGE')
                        attempt=dag._admit(request['card'],raw,project.files,1)
                        if attempt['outcome']=='PROPOSED':
                            result=_result(row,'PROPOSED_UNVERIFIED',attempt)
                        else:
                            result=_result(row,'REJECTED',attempt,reason='WORKER_PROPOSAL_NOT_ADMITTED')
                except (ValueError,TypeError,KeyError,UnicodeError,OverflowError,RecursionError):
                    result=_result(row,'REJECTED',reason='WORKER_OUTPUT_INVALID')
        with db:
            changed=db.execute("""UPDATE project_worker_runs SET status=?,result=?,result_sha256=?
                        WHERE id=? AND status='RUNNING' AND grant_sha256=?""",
                        (result['status'],_json(result),_hash(result),job,row['grant_sha256']))
            if changed.rowcount!=1:raise ValueError('WORKER_STATE_CHANGED')
        return result

    def status(self,db,job):
        row=_row(db,job);_binding(row)
        if row['status']=='WAITING_APPROVAL':
            return {'id':job,'status':row['status'],'grant_sha256':row['grant_sha256'],
                    'request_sha256':row['request_sha256'],'execution_authority':False}
        if row['status']=='RUNNING':
            return _result(row,'UNKNOWN',reason='WORKER_UNRECEIPTED_INVOCATION')
        result=json.loads(row['result'])
        if not _same(row['result_sha256'],_hash(result)):
            raise ValueError('WORKER_LEDGER_MISMATCH')
        expected=_result(row,row['status'],result.get('attempt'),result.get('reason'))
        if result!=expected or row['status'] not in ('PROPOSED_UNVERIFIED','REJECTED','UNKNOWN'):
            raise ValueError('WORKER_LEDGER_MISMATCH')
        return result

    def _proposal(self,db,plan,job):
        row=_row(db,job);stored,desc=_binding(row)
        if stored!=plan:raise ValueError('WORKER_PLAN_MISMATCH')
        request,project=_request(plan,row['card_id'],desc)
        result=self.status(db,job)
        if (result['status']!='PROPOSED_UNVERIFIED' or request['request_sha256']!=row['request_sha256']):
            raise ValueError('WORKER_RECEIPT_NOT_ADMITTED')
        attempt=result['attempt']
        proposal=attempt['proposal']
        raw={'outcome':'PROPOSED','change':{k:proposal[k] for k in ('path','before','after')}}
        if dag._admit(request['card'],raw,project.files,1)!=attempt:
            raise ValueError('WORKER_RECEIPT_NOT_ADMITTED')
        return request,raw,result['receipt_sha256']

    def receipt_callback(self,db,plan,jobs):
        """Revalidate exact advisory proposals immediately before DAG reuse.

        No adapter calls, execution authority, or test verdict. The existing
        DAG stores a detached proposal receipt, not durable worker lineage.
        A fresh DAG approval and copy/test approvals remain mandatory.
        """
        records=[r for r in db.execute('PRAGMA database_list') if r[1]=='main']
        if len(records)!=1 or not records[0][2]:raise ValueError('WORKER_FILE_LEDGER_REQUIRED')
        dbpath=Path(records[0][2])
        if dbpath.name!='chef.sqlite3' or dbpath.is_symlink():
            raise ValueError('WORKER_FILE_LEDGER_REQUIRED')
        plan=json.loads(_json(plan))
        proposals={}
        for job in jobs:
            request,raw,receipt_sha256=self._proposal(db,plan,job)
            card_id=request['card']['card_id']
            if card_id in proposals:raise ValueError('WORKER_RECEIPT_NOT_ADMITTED')
            proposals[card_id]=(job,request,raw,receipt_sha256)
        def callback(card,source,deps,cancel):
            if cancel.is_set() or deps or card['card_id'] not in proposals:
                return {'outcome':'FAILED','reason':'WORKER_RECEIPT_UNAVAILABLE'}
            job,expected,expected_raw,expected_hash=proposals[card['card_id']]
            try:
                # A separate query-only connection is required in the DAG's
                # worker threads. BEGIN gives a consistent local ledger view.
                with connect(dbpath.parent,read_only=True) as reader:
                    reader.execute('BEGIN')
                    request,raw,receipt_sha256=self._proposal(reader,plan,job)
                    if (request!=expected or raw!=expected_raw or not _same(receipt_sha256,expected_hash)
                            or request['card']!=card or request['source'].encode('utf-8')!=source
                            or cancel.is_set()):
                        raise ValueError('WORKER_RECEIPT_CHANGED')
            except (ValueError,OSError,sqlite3.Error,KeyError,TypeError,AttributeError):
                return {'outcome':'FAILED','reason':'WORKER_RECEIPT_CHANGED'}
            return json.loads(_json(raw))
        return callback
