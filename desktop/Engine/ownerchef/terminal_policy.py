"""Host-side terminal command authorization metadata; never executes commands.

RunnerProof is a commitment to facts supplied by an independently trusted runner,
not an attestation verifier. Typed data alone is not proof of actual isolation.
Do not construct these objects from model text. The runner must enforce the
command allowlist, container cwd/path scope, real termination, and all isolation
facts; the journal protects against accidental duplicate dispatch, not a
malicious host or journal writer. UNKNOWN never grants replay or task success.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass, asdict
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

_HEX=re.compile(r"[0-9a-f]{64}\Z")
_ID=re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_INT_MAX=(1<<63)-1
_MAX_CALLS=64
_MAX_OUTPUT=1024*1024
_MAX_COMMAND=64*1024
_MAX_MS=300_000


def _sha(value):return type(value) is str and _HEX.fullmatch(value) is not None

def _id(value):return type(value) is str and _ID.fullmatch(value) is not None

def _task_id(value):
    return type(value) is str and 1<=len(value.split("/"))<=2 and all(_id(x) for x in value.split("/"))

def _integer(value,low,high):return type(value) is int and low<=value<=high

def _digest(domain,fields):
    raw=json.dumps([domain,fields],sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def _same(a,b):return _sha(a) and _sha(b) and hmac.compare_digest(a,b)

def _text(s,limit):
    if type(s) is not str or not s or any(ord(c)<32 or ord(c)==127 for c in s):return False
    try:return len(s.encode("utf-8"))<=limit
    except UnicodeError:return False

def _cwd(value):
    return type(value) is str and (value=="." or (_text(value,1024) and not value.startswith("/") and "\\" not in value
        and all(part not in ("",".","..") for part in value.split("/"))))

@dataclass(frozen=True)
class RunnerProof:
    task_id:str
    revision:str
    instruction_sha256:str
    container_id:str
    scope_sha256:str
    network_blocked:bool
    host_mounts_blocked:bool
    host_credentials_blocked:bool
    verifier_separate:bool
    proof_sha256:str

    @classmethod
    def create(cls,*,task_id,revision,instruction_sha256,container_id,scope_sha256,
               network_blocked,host_mounts_blocked,host_credentials_blocked,verifier_separate):
        fields=dict(task_id=task_id,revision=revision,instruction_sha256=instruction_sha256,
                    container_id=container_id,scope_sha256=scope_sha256,network_blocked=network_blocked,
                    host_mounts_blocked=host_mounts_blocked,host_credentials_blocked=host_credentials_blocked,
                    verifier_separate=verifier_separate)
        return cls(**fields,proof_sha256=_digest("terminal-runner-proof/v1",fields))

    def validate(self):
        fields=asdict(self);actual=fields.pop("proof_sha256")
        if (not _task_id(self.task_id) or not all(_id(x) for x in (self.revision,self.container_id))
            or not all(_sha(x) for x in (self.instruction_sha256,self.scope_sha256))
            or not all(x is True for x in (self.network_blocked,self.host_mounts_blocked,
                                            self.host_credentials_blocked,self.verifier_separate))
            or not _same(actual,_digest("terminal-runner-proof/v1",fields))):
            raise ValueError("UNVERIFIED_RUNNER_PROOF")

@dataclass(frozen=True)
class TaskEnvelope:
    task_id:str
    revision:str
    instruction_sha256:str
    scope_sha256:str
    container_id:str
    runner_proof_sha256:str
    deadline_ns:int
    max_calls:int
    max_output_bytes:int

    def validate(self):
        if (not _task_id(self.task_id) or not all(_id(x) for x in (self.revision,self.container_id))
            or not all(_sha(x) for x in (self.instruction_sha256,self.scope_sha256,self.runner_proof_sha256))
            or not _integer(self.deadline_ns,1,_INT_MAX)
            or not _integer(self.max_calls,1,_MAX_CALLS)
            or not _integer(self.max_output_bytes,1,_MAX_OUTPUT)):
            raise ValueError("INVALID_TERMINAL_TASK")

    @property
    def task_sha256(self):
        self.validate();return _digest("terminal-task/v1",asdict(self))

@dataclass(frozen=True)
class CommandIntent:
    task_sha256:str
    sequence:int
    argv:tuple[str,...]
    cwd:str
    timeout_ms:int
    max_output_bytes:int

    def validate(self):
        if (not _sha(self.task_sha256) or not _integer(self.sequence,1,_MAX_CALLS)
            or type(self.argv) is not tuple or not 1<=len(self.argv)<=128
            or not all(_text(v,_MAX_COMMAND) for v in self.argv)
            or sum(len(v.encode("utf-8")) for v in self.argv)>_MAX_COMMAND
            or not _cwd(self.cwd) or not _integer(self.timeout_ms,1,_MAX_MS)
            or not _integer(self.max_output_bytes,1,_MAX_OUTPUT)):
            raise ValueError("INVALID_TERMINAL_INTENT")

    @property
    def intent_sha256(self):
        self.validate();return _digest("terminal-command/v1",asdict(self))

@dataclass(frozen=True)
class CommandGrant:
    intent_sha256:str
    deadline_ns:int
    approved:bool

@dataclass(frozen=True)
class CommandReceipt:
    intent_sha256:str
    status:str
    output_sha256:str|None
    output_bytes:int|None
    exit_code:int|None
    termination_verified:bool
    task_verified:bool=False

    @property
    def receipt_sha256(self):return _digest("terminal-command-receipt/v1",asdict(self))


class TerminalPolicy:
    """Atomic private single-task journal. Only owning live instance settles.

    No raw command or output bytes are recorded. A pending command on restart
    is reported UNKNOWN, even before the first external side effect. A new
    policy may inspect but cannot settle or reissue it, nor resume a completed
    task after restart. Never reuse this journal
    path as a new task; a fresh trusted task approval needs a distinct journal.
    """
    def __init__(self,envelope,proof,*,journal_path,clock=time.monotonic_ns):
        if type(envelope) is not TaskEnvelope or type(proof) is not RunnerProof or not callable(clock):
            raise ValueError("TYPED_TERMINAL_AUTHORITY_REQUIRED")
        envelope.validate();proof.validate()
        if ((envelope.task_id,envelope.revision,envelope.instruction_sha256,envelope.container_id,
             envelope.scope_sha256,envelope.runner_proof_sha256)!=(proof.task_id,proof.revision,
             proof.instruction_sha256,proof.container_id,proof.scope_sha256,proof.proof_sha256)):
            raise ValueError("RUNNER_SCOPE_MISMATCH")
        self.envelope=envelope
        self._proof=proof
        self._task=envelope.task_sha256
        self._clock=clock
        self._pid=os.getpid();self._owned=None
        self._owner=hashlib.sha256(os.urandom(32)).hexdigest()
        self._path=Path(journal_path).absolute()
        self._parent_id=self._parent()
        try:fd=os.open(self._path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        except FileExistsError:pass
        else:os.close(fd)
        self._file_id=self._file()
        self._initialized=False
        with self._tx() as db:
            version=db.execute("PRAGMA user_version").fetchone()[0]
            names={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if (version,names)==(0,set()):
                db.execute("CREATE TABLE terminal_task(singleton INTEGER PRIMARY KEY CHECK(singleton=1),task_sha256 TEXT NOT NULL,owner_sha256 TEXT)")
                db.execute("""CREATE TABLE terminal_commands(sequence INTEGER PRIMARY KEY,
                    intent_sha256 TEXT UNIQUE NOT NULL, start_ns INTEGER NOT NULL,
                    cutoff_ns INTEGER NOT NULL, output_cap INTEGER NOT NULL,
                    state TEXT NOT NULL, receipt TEXT, receipt_sha256 TEXT)""")
                db.execute("INSERT INTO terminal_task VALUES(1,?,NULL)",(self._task,))
                db.execute("PRAGMA user_version=1")
            elif version!=1 or names!={"terminal_task","terminal_commands"}:
                raise ValueError("TERMINAL_JOURNAL_SCHEMA")
            self._validate(db)
        self._initialized=True

    def _parent(self):
        d=self._path.parent
        i=d.lstat()
        if (not stat.S_ISDIR(i.st_mode) or i.st_uid!=os.getuid() or i.st_mode&0o077
            or d.resolve(strict=True)!=d):
            raise ValueError("UNTRUSTED_TERMINAL_JOURNAL_DIRECTORY")
        return i.st_dev,i.st_ino

    def _file(self):
        i=self._path.lstat()
        if not stat.S_ISREG(i.st_mode) or i.st_uid!=os.getuid() or i.st_mode&0o077 or i.st_nlink!=1:
            raise ValueError("UNTRUSTED_TERMINAL_JOURNAL")
        return i.st_dev,i.st_ino

    def _paths(self):
        if self._parent()!=self._parent_id or self._file()!=self._file_id:
            raise ValueError("TERMINAL_JOURNAL_REPLACED")

    @contextmanager
    def _tx(self):
        self._paths()
        with closing(sqlite3.connect(str(self._path),isolation_level=None,timeout=5)) as db:
            self._paths();db.execute("BEGIN IMMEDIATE")
            try:
                if self._initialized:self._validate(db)
                yield db
                self._validate(db);self._paths();db.execute("COMMIT")
            except BaseException:
                db.rollback();raise

    def _now(self):
        now=self._clock()
        if not _integer(now,0,_INT_MAX):raise ValueError("INVALID_TRUSTED_CLOCK")
        return now

    def _validate(self,db):
        binding=db.execute("SELECT singleton,task_sha256,owner_sha256 FROM terminal_task").fetchall()
        if (len(binding)!=1 or binding[0][:2]!=(1,self._task)
            or binding[0][2] is not None and not _sha(binding[0][2])):
            raise ValueError("TERMINAL_JOURNAL_TASK_MISMATCH")
        rows=db.execute("SELECT * FROM terminal_commands ORDER BY sequence").fetchall()
        used=0
        if len(rows)>self.envelope.max_calls:raise ValueError("TERMINAL_JOURNAL_QUOTA")
        if bool(rows)!=(binding[0][2] is not None):raise ValueError("TERMINAL_JOURNAL_OWNER")
        for ix,row in enumerate(rows,1):
            seq,intent,start,cutoff,cap,state,raw,seal=row
            if (seq!=ix or not _sha(intent) or not _integer(start,0,_INT_MAX)
                or not _integer(cutoff,start+1,self.envelope.deadline_ns)
                or cutoff-start>_MAX_MS*1_000_000
                or not _integer(cap,1,self.envelope.max_output_bytes-used)
                or state not in ("RESERVED","COMPLETED","UNKNOWN")):
                raise ValueError("TERMINAL_JOURNAL_INVALID")
            if state!="COMPLETED" and ix!=len(rows):
                raise ValueError("TERMINAL_JOURNAL_REPLAY")
            if state=="RESERVED":
                if raw is not None or seal is not None:raise ValueError("TERMINAL_JOURNAL_INVALID")
                continue
            try:r=CommandReceipt(**json.loads(raw))
            except (TypeError,ValueError):raise ValueError("TERMINAL_JOURNAL_RECEIPT") from None
            if (r.intent_sha256!=intent or r.status!=state or r.task_verified is not False
                or r.receipt_sha256!=seal):
                raise ValueError("TERMINAL_JOURNAL_RECEIPT")
            if state=="COMPLETED":
                if (not _sha(r.output_sha256) or not _integer(r.output_bytes,0,cap)
                    or not _integer(r.exit_code,0,255) or r.termination_verified is not True):
                    raise ValueError("TERMINAL_JOURNAL_RECEIPT")
                used+=r.output_bytes
            elif (r.output_sha256,r.output_bytes,r.exit_code,r.termination_verified)!=(None,None,None,False):
                raise ValueError("TERMINAL_JOURNAL_RECEIPT")
        return rows,used

    def consume(self,intent,grant):
        """Commit admission before dispatch. Never execute or approve here."""
        if type(intent) is not CommandIntent or type(grant) is not CommandGrant:
            raise ValueError("TYPED_COMMAND_REQUIRED")
        sha=intent.intent_sha256
        if (intent.task_sha256!=self._task or grant.approved is not True
            or not _same(grant.intent_sha256,sha) or grant.deadline_ns!=self.envelope.deadline_ns
            or type(grant.deadline_ns) is not int or os.getpid()!=self._pid):
            raise ValueError("COMMAND_APPROVAL_MISMATCH")
        with self._tx() as db:
            rows,used=self._validate(db)
            owner=db.execute("SELECT owner_sha256 FROM terminal_task WHERE singleton=1").fetchone()[0]
            if owner is not None and owner!=self._owner:
                raise ValueError("TERMINAL_TASK_ALREADY_OWNED")
            now=self._now();cutoff=now+intent.timeout_ms*1_000_000
            if (rows and rows[-1][5]!="COMPLETED" or self._owned is not None
                or intent.sequence!=len(rows)+1 or intent.sequence>self.envelope.max_calls
                or cutoff>self.envelope.deadline_ns
                or used+intent.max_output_bytes>self.envelope.max_output_bytes):
                raise ValueError("TERMINAL_CAPACITY_OR_FENCE")
            if owner is None:db.execute("UPDATE terminal_task SET owner_sha256=? WHERE singleton=1",(self._owner,))
            db.execute("INSERT INTO terminal_commands VALUES(?,?,?,?,?,'RESERVED',NULL,NULL)",
                       (intent.sequence,sha,now,cutoff,intent.max_output_bytes))
        self._owned=(intent.sequence,sha)
        return sha

    def settle(self,intent,*,confirmed,exit_code,output,termination_verified):
        """Record a confirmed result only with exact owned command and bounds."""
        if type(intent) is not CommandIntent:raise ValueError("TYPED_COMMAND_REQUIRED")
        sha=intent.intent_sha256
        if (intent.task_sha256!=self._task or self._owned!=(intent.sequence,sha)
            or os.getpid()!=self._pid):
            raise ValueError("TERMINAL_SETTLEMENT_NOT_OWNED")
        with self._tx() as db:
            row=db.execute("SELECT * FROM terminal_commands WHERE sequence=?",(intent.sequence,)).fetchone()
            owner=db.execute("SELECT owner_sha256 FROM terminal_task WHERE singleton=1").fetchone()[0]
            if not row or row[1]!=sha or row[5]!="RESERVED" or owner!=self._owner:
                raise ValueError("TERMINAL_SETTLEMENT_NOT_OWNED")
            now=self._now()
            valid=(confirmed is True and termination_verified is True and _integer(exit_code,0,255)
                   and type(output) is bytes and len(output)<=row[4] and row[2]<=now<=row[3])
            if valid:r=CommandReceipt(sha,"COMPLETED",hashlib.sha256(output).hexdigest(),len(output),exit_code,True)
            else:r=CommandReceipt(sha,"UNKNOWN",None,None,None,False)
            raw=json.dumps(asdict(r),sort_keys=True,separators=(",",":"))
            db.execute("UPDATE terminal_commands SET state=?,receipt=?,receipt_sha256=? WHERE sequence=?",
                       (r.status,raw,r.receipt_sha256,intent.sequence))
        self._owned=None
        return r

    def status(self):
        with self._tx() as db:
            rows,used=self._validate(db)
            state="READY"
            if rows:
                last=rows[-1]
                if last[5]=="RESERVED":
                    state="RESERVED" if self._owned==(last[0],last[1]) and os.getpid()==self._pid else "UNKNOWN"
                elif last[5]=="UNKNOWN":state="UNKNOWN"
                elif db.execute("SELECT owner_sha256 FROM terminal_task WHERE singleton=1").fetchone()[0]!=self._owner:
                    state="READ_ONLY"
            if state=="READY" and self._now()>=self.envelope.deadline_ns:state="EXPIRED"
            return dict(task_sha256=self._task,state=state,calls=len(rows),output_bytes=used,
                        execution_authority=False,task_verified=False)
