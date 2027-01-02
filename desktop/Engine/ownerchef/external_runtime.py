"""Optional public-neutral external runtime request/receipt adapter.

No endpoint, credentials, package, discovery, networking, fallback, or private
engine reference. A trusted application must explicitly inject a transport and
an independent proof verifier. Supported capabilities only return untrusted
answer text or a bounded project proposal; neither executes tools or verifies a
project. Proof verification authenticates the supplied protocol evidence, not
semantic correctness. Unknown invocation results permanently fence this
single-owner durable session; no automatic replay.
"""
from dataclasses import dataclass,asdict,field
import hmac
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import stat
import threading
import time
from uuid import uuid4

from .project_sol import _scan
from .real_document import canonical,digest
from .mcp_bridge import _decode

VERSION='external-runtime/v1'
_CAPABILITIES={'answer','project-proposal'}
_ID=re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_HASH=re.compile(r'[0-9a-f]{64}\Z')
_MAX_PAYLOAD=16384
_MAX_WIRE=65536
_MAX_OUTPUT=8192
_MAX_NS=300_000_000_000
_REASONS={'DECLINED','UNSUPPORTED','PROPOSAL_UNAVAILABLE','RUNTIME_FAILURE'}
_REGISTRY_FIELDS={'schema','worker','capability','task_type','plan_sha256','snapshot_sha256','card','source','request_sha256','execution_authority'}

def _hash(v):return type(v) is str and _HASH.fullmatch(v) is not None
def _same(a,b):return _hash(a) and _hash(b) and hmac.compare_digest(a,b)
def _id(v):return type(v) is str and _ID.fullmatch(v) is not None
def _field_hash(value,key):return digest(canonical({k:v for k,v in value.items() if k!=key}))
def _text(v,max_bytes):
    return type(v) is str and bool(v) and len(v.encode('utf-8'))<=max_bytes and not any(ord(x)<32 and x not in '\n\r\t' or ord(x)==127 for x in v)

@dataclass(frozen=True)
class RuntimeProfile:
    runtime_id:str
    runtime_version:str
    capabilities:tuple[str,...]
    transport_identity_sha256:str
    def __post_init__(self):
        if (not _id(self.runtime_id) or not _id(self.runtime_version) or type(self.capabilities) is not tuple or not self.capabilities
            or len(set(self.capabilities))!=len(self.capabilities) or not set(self.capabilities)<=_CAPABILITIES or not _hash(self.transport_identity_sha256)):
            raise ValueError('EXTERNAL_RUNTIME_PROFILE')
    @property
    def profile_sha256(self):return digest(canonical([VERSION,asdict(self)]))

@dataclass(frozen=True)
class RuntimeRequest:
    runtime_id:str
    runtime_version:str
    profile_sha256:str
    invocation_id:str
    capability:str
    intent_sha256:str
    scope_sha256:str
    payload_sha256:str
    payload:bytes=field(repr=False)
    deadline_ns:int=field(repr=False)
    max_output_bytes:int=1024
    def body(self):
        return {'schema':VERSION+'-request','runtime_id':self.runtime_id,'runtime_version':self.runtime_version,
                'profile_sha256':self.profile_sha256,'invocation_id':self.invocation_id,'capability':self.capability,
                'intent_sha256':self.intent_sha256,'scope_sha256':self.scope_sha256,'payload_sha256':self.payload_sha256,
                'payload':_decode(self.payload),'deadline_ns':self.deadline_ns,'max_output_bytes':self.max_output_bytes,'execution_authority':False}
    @property
    def request_sha256(self):return digest(canonical(self.body()))
    def wire(self):return canonical(self.body()|{'request_sha256':self.request_sha256})

@dataclass(frozen=True)
class RuntimeGrant:
    request_sha256:str
    expires_ns:int
    approved:bool

@dataclass(frozen=True)
class RuntimeResult:
    status:str
    output:str|None
    receipt:dict

class RuntimeUnknown(TimeoutError):pass


def _screen(value):
    # Scan decoded leaves as well as canonical wire; escaped quote delimiters
    # must not hide common credential patterns from the heuristic screen.
    if type(value) is str:_scan(value)
    elif type(value) is list:
        for item in value:_screen(item)
    elif type(value) is dict:
        for key,item in value.items():_screen(key);_screen(item)

def _registry_payload(value):
    if (type(value) is not dict or set(value)!=_REGISTRY_FIELDS or value.get('schema')!='project-worker-request/v1' or
        value.get('capability')!='project-proposal' or value.get('task_type')!='project-function-edit' or value.get('execution_authority') is not False or
        not all(_hash(value.get(k)) for k in ('plan_sha256','snapshot_sha256','request_sha256')) or
        not _same(value['request_sha256'],_field_hash(value,'request_sha256')) or type(value.get('worker')) is not dict or
        type(value.get('card')) is not dict or not _text(value.get('source'),_MAX_PAYLOAD)):
        raise ValueError('EXTERNAL_RUNTIME_PROPOSAL_REQUEST')
    from .project_dynamic import _CARD_FIELDS,_editable,_scope_valid,_test_path,MAX_RELATED_TESTS
    worker=value['worker'];card=value['card'];source=value['source'].encode('utf-8')
    if (set(worker)!={'schema','worker_id','version','capabilities','task_types'} or worker['schema']!='project-worker-descriptor/v1'
        or type(worker['worker_id']) is not str or not re.fullmatch('[a-z][a-z0-9_-]{0,47}',worker['worker_id'])
        or type(worker['version']) is not str or not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}',worker['version'])
        or worker['capabilities']!=['project-proposal'] or worker['task_types']!=['project-function-edit']
        or set(card)!=_CARD_FIELDS or type(card['card_id']) is not str or not re.fullmatch(r'card-[1-8]',card['card_id'])
        or not _editable(card['path']) or card['write_scope']!=[card['path']] or not _hash(card['source_sha256'])
        or card['status']!='UNCONFIRMED' or card['execution_authority'] is not False or card['depends_on']!=[]
        or card['scope'] is None or not _scope_valid(card['scope'])
        or len(source)!=card['scope']['stop']-card['scope']['start'] or not _same(digest(source),card['scope']['sha256'])
        or type(card['related_tests']) is not list or len(card['related_tests'])>MAX_RELATED_TESTS
        or any(not _test_path(path) for path in card['related_tests']) or sorted(set(card['related_tests']))!=card['related_tests']):
        raise ValueError('EXTERNAL_RUNTIME_PROPOSAL_SCOPE')
    return value

def _proposal_scope(value):
    return digest(canonical({'plan_sha256':value['plan_sha256'],'snapshot_sha256':value['snapshot_sha256'],'card':value['card']}))

def response_envelope(request,*,status,output=None,reason=None,evidence):
    """Protocol encoding helper only; never creates authenticated proof.

    The host proof verifier must independently authenticate the opaque evidence;
    constructing these hash fields does not itself create authority.
    """
    body={'schema':VERSION+'-response','runtime_id':request['runtime_id'],'runtime_version':request['runtime_version'],
          'invocation_id':request['invocation_id'],'profile_sha256':request['profile_sha256'],'request_sha256':request['request_sha256'],
          'capability':request['capability'],'status':status,'output':output,'reason':reason,
          'output_sha256':digest(output.encode()) if output is not None else None,'execution_authority':False,'task_verified':False}
    response_hash=digest(canonical(body))
    return body|{'response_sha256':response_hash,'proof':{'schema':VERSION+'-proof','request_sha256':request['request_sha256'],
               'response_sha256':response_hash,'evidence_sha256':evidence}}

class ExternalRuntimeAdapter:
    """Exact one-use approvals, no mutable execution and durable UNKNOWN fence.

    `transport(wire:bytes)->bytes` and `verify_proof(profile,request_sha256,
    response_sha256,proof)->True` are explicitly host-injected trusted callbacks.
    A deadline cannot terminate an arbitrary injected transport thread; UNKNOWN
    fences this session even if that thread later returns. No claim of remote
    cancellation is made. Never use this adapter for side-effecting operations.
    """
    def __init__(self,profile,transport,verify_proof,*,journal_path):
        if type(profile) is not RuntimeProfile or not callable(transport) or not callable(verify_proof):raise ValueError('EXTERNAL_RUNTIME_HOST_AUTHORITY')
        self.profile=profile;self._transport=transport;self._verify=verify_proof;self._p=Path(journal_path)
        if not self._p.is_absolute() or self._p.parent.resolve()!=self._p.parent:raise ValueError('EXTERNAL_RUNTIME_JOURNAL_PATH')
        info=self._p.parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:raise ValueError('EXTERNAL_RUNTIME_JOURNAL_PRIVATE')
        try:fd=os.open(self._p,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        except FileExistsError as exc:raise ValueError('EXTERNAL_RUNTIME_JOURNAL_ALREADY_CLAIMED') from exc
        try:st=os.fstat(fd);self._file_id=(st.st_dev,st.st_ino);self._parent_id=(info.st_dev,info.st_ino)
        finally:os.close(fd)
        self._lock=threading.Lock();self._prepared={};self._fenced=False;self._pid=os.getpid()
        with self._db() as con:
            con.execute('CREATE TABLE session(profile_sha256 TEXT NOT NULL,state TEXT NOT NULL)')
            con.execute('INSERT INTO session VALUES(?,?)',(profile.profile_sha256,'READY'))
            con.execute('CREATE TABLE calls(invocation_id TEXT PRIMARY KEY,request_sha256 TEXT UNIQUE NOT NULL,state TEXT NOT NULL,receipt TEXT,receipt_sha256 TEXT)')

    def _db(self):
        from contextlib import contextmanager
        @contextmanager
        def open_db():
            st=self._p.lstat();parent=self._p.parent.lstat()
            if (self._pid!=os.getpid() or not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_nlink!=1 or
                (st.st_dev,st.st_ino)!=self._file_id or (parent.st_dev,parent.st_ino)!=self._parent_id or parent.st_mode&0o077):raise ValueError('EXTERNAL_RUNTIME_JOURNAL_CHANGED')
            db=sqlite3.connect(self._p,timeout=1)
            try:
                db.execute('PRAGMA synchronous=FULL');db.execute('BEGIN IMMEDIATE');yield db;db.commit()
            except BaseException:db.rollback();raise
            finally:db.close()
        return open_db()

    def status(self):
        with self._db() as db:
            states=db.execute('SELECT profile_sha256,state FROM session').fetchall()
            rows=db.execute('SELECT invocation_id,request_sha256,state,receipt,receipt_sha256 FROM calls ORDER BY rowid').fetchall()
        if len(states)!=1 or states[0][0]!=self.profile.profile_sha256 or states[0][1] not in ('READY','FENCED'):raise ValueError('EXTERNAL_RUNTIME_JOURNAL_CHANGED')
        receipts=[]
        for invocation_id,request_hash,status,raw,tag in rows:
            if raw is None:
                if status!='PENDING' or tag is not None or not _hash(request_hash) or not _id(invocation_id):raise ValueError('EXTERNAL_RUNTIME_JOURNAL_CHANGED')
                continue
            value=_decode(raw)
            if (type(value) is not dict or not _same(tag,_field_hash(value,'receipt_sha256')) or not _same(tag,value.get('receipt_sha256'))
                or value.get('schema')!=VERSION+'-receipt' or value.get('invocation_id')!=invocation_id or not _same(value.get('request_sha256'),request_hash)
                or value.get('status')!=status or status not in ('ANSWERED','PROPOSED_UNVERIFIED','FAILED','UNKNOWN')
                or value.get('profile_sha256')!=self.profile.profile_sha256 or value.get('runtime_id')!=self.profile.runtime_id
                or value.get('runtime_version')!=self.profile.runtime_version or value.get('task_verified') is not False
                or value.get('execution_authority') is not False or value.get('task_success') is not None):raise ValueError('EXTERNAL_RUNTIME_JOURNAL_CHANGED')
            receipts.append(value)
        return {'state':'FENCED' if self._fenced or any(r[2] in ('PENDING','UNKNOWN') for r in rows) else states[0][1],
                'calls':len(rows),'receipts':receipts}

    def prepare(self,capability,payload,*,intent_sha256,scope_sha256,deadline_ns,max_output_bytes):
        with self._lock:
            if self._fenced or self.status()['state']!='READY':raise ValueError('EXTERNAL_RUNTIME_FENCED')
            now=time.monotonic_ns()
            if (capability not in self.profile.capabilities or not _hash(intent_sha256) or not _hash(scope_sha256) or
                type(deadline_ns) is not int or not now<deadline_ns<=now+_MAX_NS or type(max_output_bytes) is not int or not 1<=max_output_bytes<=_MAX_OUTPUT):raise ValueError('EXTERNAL_RUNTIME_REQUEST')
            if capability=='answer':
                if type(payload) is not dict or set(payload)!={'text'} or not _text(payload['text'],_MAX_PAYLOAD):raise ValueError('EXTERNAL_RUNTIME_ANSWER_REQUEST')
            else:
                _registry_payload(payload)
                if not _same(payload['request_sha256'],intent_sha256) or not _same(_proposal_scope(payload),scope_sha256):raise ValueError('EXTERNAL_RUNTIME_INTENT_MISMATCH')
            raw=canonical(payload)
            if len(raw)>_MAX_PAYLOAD:raise ValueError('EXTERNAL_RUNTIME_PAYLOAD_LIMIT')
            _scan(raw.decode('utf-8'));_screen(payload)
            request=RuntimeRequest(self.profile.runtime_id,self.profile.runtime_version,self.profile.profile_sha256,str(uuid4()),capability,
                intent_sha256,scope_sha256,digest(raw),raw,deadline_ns,max_output_bytes)
            if len(self._prepared)>=64:raise ValueError('EXTERNAL_RUNTIME_PREPARED_LIMIT')
            self._prepared[request.request_sha256]=request
            return request

    def _response(self,request,raw):
        if type(raw) is not bytes or len(raw)>_MAX_WIRE:raise RuntimeUnknown('EXTERNAL_RUNTIME_RESPONSE_LIMIT')
        value=_decode(raw)
        keys={'schema','runtime_id','runtime_version','invocation_id','profile_sha256','request_sha256','capability','status','output','reason',
              'output_sha256','execution_authority','task_verified','response_sha256','proof'}
        if (type(value) is not dict or set(value)!=keys or value['schema']!=VERSION+'-response' or
            any(value[k]!=getattr(request,k) for k in ('runtime_id','runtime_version','invocation_id','profile_sha256','request_sha256','capability')) or
            value['execution_authority'] is not False or value['task_verified'] is not False or value['status'] not in ('COMPLETED','FAILED')):
            raise RuntimeUnknown('EXTERNAL_RUNTIME_RESPONSE_BINDING')
        body={k:v for k,v in value.items() if k not in ('response_sha256','proof')}
        if not _same(value['response_sha256'],digest(canonical(body))):raise RuntimeUnknown('EXTERNAL_RUNTIME_RESPONSE_HASH')
        if value['status']=='COMPLETED':
            if value['reason'] is not None or not _text(value['output'],request.max_output_bytes) or not _same(value['output_sha256'],digest(value['output'].encode())):raise RuntimeUnknown('EXTERNAL_RUNTIME_OUTPUT')
            _scan(value['output'])
            if request.capability=='project-proposal':_screen(_decode(value['output']))
        elif value['output'] is not None or value['output_sha256'] is not None or value['reason'] not in _REASONS:raise RuntimeUnknown('EXTERNAL_RUNTIME_FAILURE')
        p=value['proof']
        if (type(p) is not dict or set(p)!={'schema','request_sha256','response_sha256','evidence_sha256'} or p['schema']!=VERSION+'-proof'
            or not _same(p['request_sha256'],request.request_sha256) or not _same(p['response_sha256'],value['response_sha256']) or not _hash(p['evidence_sha256'])
            or self._verify(self.profile,request.request_sha256,value['response_sha256'],dict(p)) is not True):raise RuntimeUnknown('EXTERNAL_RUNTIME_PROOF')
        return value

    def execute(self,request,grant):
        if not self._lock.acquire(blocking=False):raise ValueError('EXTERNAL_RUNTIME_BUSY')
        try:
            now=time.monotonic_ns()
            if self._fenced or self.status()['state']!='READY' or type(request) is not RuntimeRequest or self._prepared.get(request.request_sha256)!=request:
                raise ValueError('EXTERNAL_RUNTIME_REQUEST_NOT_PREPARED')
            if (type(grant) is not RuntimeGrant or not _same(grant.request_sha256,request.request_sha256) or grant.approved is not True or
                 type(grant.expires_ns) is not int or not now<grant.expires_ns<=request.deadline_ns):raise ValueError('EXTERNAL_RUNTIME_APPROVAL')
            cutoff=min(request.deadline_ns,grant.expires_ns)
            with self._db() as db:
                if db.execute('SELECT state FROM session').fetchone()!=('READY',):raise ValueError('EXTERNAL_RUNTIME_FENCED')
                db.execute('INSERT INTO calls VALUES(?,?,?,?,?)',(request.invocation_id,request.request_sha256,'PENDING',None,None))
            self._prepared.pop(request.request_sha256)
            started=time.monotonic_ns();result=None
            q=queue.Queue(maxsize=1)
            def invoke():
                try:
                    # Reservation before cutoff is insufficient: scheduling
                    # can delay this thread until after approval expiration.
                    if time.monotonic_ns()>=cutoff:raise RuntimeUnknown('EXTERNAL_RUNTIME_EXPIRED_BEFORE_DISPATCH')
                    q.put((True,self._response(request,self._transport(request.wire()))))
                except BaseException:q.put((False,None))
            if started<cutoff:
                t=threading.Thread(target=invoke,daemon=True,name='external-runtime-once');t.start()
                try:
                    ok,value=q.get(timeout=max(0,(cutoff-time.monotonic_ns())/1e9))
                    if ok and time.monotonic_ns()<cutoff:result=value
                except queue.Empty:pass
            ended=time.monotonic_ns()
            if result is None or ended>=cutoff:
                status='UNKNOWN';reason='EXTERNAL_RUNTIME_UNCONFIRMED';output=None;proof=None;response_hash=None;output_hash=None;verified=False;self._fenced=True
            else:
                status=('ANSWERED' if request.capability=='answer' else 'PROPOSED_UNVERIFIED') if result['status']=='COMPLETED' else 'FAILED'
                reason=result['reason'];output=result['output'];proof=digest(canonical(result['proof']));response_hash=result['response_sha256'];output_hash=result['output_sha256'];verified=True
            receipt={'schema':VERSION+'-receipt','status':status,'reason':reason,'runtime_id':request.runtime_id,'runtime_version':request.runtime_version,
                'profile_sha256':request.profile_sha256,'request_sha256':request.request_sha256,'invocation_id':request.invocation_id,
                'capability':request.capability,'intent_sha256':request.intent_sha256,'scope_sha256':request.scope_sha256,
                'response_sha256':response_hash,'output_sha256':output_hash,'proof_sha256':proof,'proof_verified':verified,
                'started_ns':started,'ended_ns':ended,'execution_authority':False,'task_verified':False,'task_success':None}
            receipt=receipt|{'receipt_sha256':digest(canonical(receipt))}
            with self._db() as db:
                if db.execute('UPDATE calls SET state=?,receipt=?,receipt_sha256=? WHERE invocation_id=? AND state=?',(status,canonical(receipt).decode(),receipt['receipt_sha256'],request.invocation_id,'PENDING')).rowcount!=1:raise RuntimeUnknown('EXTERNAL_RUNTIME_SETTLEMENT')
                if self._fenced:db.execute('UPDATE session SET state=?',('FENCED',))
            return RuntimeResult(status,output,receipt)
        finally:self._lock.release()

class RuntimeProposalWorker:
    """Explicit registry callback returning a proposal, never an edit or proof of success."""
    def __init__(self,adapter,approve,*,timeout_ms=30000,max_output_bytes=8192):
        if type(adapter) is not ExternalRuntimeAdapter or not callable(approve) or type(timeout_ms) is not int or not 1<=timeout_ms<=300000 or type(max_output_bytes) is not int or not 1<=max_output_bytes<=_MAX_OUTPUT:
            raise ValueError('EXTERNAL_RUNTIME_WORKER_CONFIG')
        self.adapter=adapter;self.approve=approve;self.timeout_ms=timeout_ms;self.max_output=max_output_bytes
    def __call__(self,request):
        p=_registry_payload(request)
        scope_hash=_proposal_scope(p)
        r=self.adapter.prepare('project-proposal',p,intent_sha256=p['request_sha256'],scope_sha256=scope_hash,
            deadline_ns=time.monotonic_ns()+self.timeout_ms*1_000_000,max_output_bytes=self.max_output)
        grant=self.approve(r)
        if grant is None:return {'outcome':'FAILED','reason':'RUNTIME_APPROVAL_REQUIRED'}
        result=self.adapter.execute(r,grant)
        if result.status=='UNKNOWN':return {'outcome':'UNKNOWN','reason':'RUNTIME_UNKNOWN'}
        if result.status!='PROPOSED_UNVERIFIED':return {'outcome':'FAILED','reason':'RUNTIME_PROPOSAL_UNAVAILABLE'}
        try:
            proposal=_decode(result.output);_screen(proposal)
            if (type(proposal) is not dict or set(proposal)!={'outcome','change'} or proposal['outcome']!='PROPOSED' or
                type(proposal['change']) is not dict or set(proposal['change'])!={'path','before','after'}):raise ValueError
            change=proposal['change']
            if (change['path']!=p['card']['path'] or not _text(change['before'],_MAX_OUTPUT) or not _text(change['after'],_MAX_OUTPUT) or
                p['source'].count(change['before'])!=1):raise ValueError
        except (ValueError,TypeError,KeyError,RecursionError):return {'outcome':'FAILED','reason':'RUNTIME_PROPOSAL_INVALID'}
        return proposal
