"""Shared explicit trust and durable approval broker for standalone mission CLIs."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading

from . import codex_sol,next_check
from .real_document import canonical,digest

def ask(label,payload):
    print(label,file=sys.stderr)
    print(json.dumps(payload,ensure_ascii=True,indent=2),file=sys.stderr)
    print('Type YES: ',end='',file=sys.stderr,flush=True)
    return sys.stdin.readline().strip()=='YES'

class Broker:
    def __init__(self,root,node=None,codex=None,approve=ask):
        self.root=Path(root).resolve(strict=True)
        self.node_path=node
        self.codex_path=codex
        self.ask=approve
        self.node_identity=None
        self.transport=None
        self._approval_lock=threading.Lock()
        self._approved=set()
    def preflight(self,root,tests,node=None):
        if self.node_identity is None:
            selected=Path(node or self.node_path or shutil.which('node') or '')
            if not selected.is_absolute() or selected.name!='node' or not selected.is_file() or not os.access(selected,os.X_OK):
                raise ValueError('NODE_EXECUTABLE_INVALID')
            exe=selected.resolve(strict=True)
            tag=next_check.hash_file(exe)
            if not self.ask('Approve the exact trusted Node executable before local preflight',dict(executable=str(exe),sha256=tag)):
                raise ValueError('MISSION_NODE_NOT_APPROVED')
            self.node_identity=(str(exe),tag)
        exe,tag=self.node_identity
        return next_check.preflight(root,tests,node=exe,expected_toolchain_sha256=tag)
    def approve(self,role,packet):
        if not self.ask('Approve exact external transfer to OpenAI Codex via existing ChatGPT login',dict(role=role,model=codex_sol.MODEL,packet_sha256=digest(packet),packet=json.loads(packet))):
            return False
        if self.transport is None:
            candidate=codex_sol.CodexTransport(executable=self.codex_path,source=self.root)
            if not self.ask('Approve exact Codex executable identity',dict(executable=str(candidate.executable),sha256=candidate.executable_sha256)):
                return False
            candidate.verify_executable();candidate.authenticate();self.transport=candidate
        self.transport.verify_executable()
        with self._approval_lock:self._approved.add((role,digest(packet)))
        return True
    def model(self,role,packet):
        if self.transport is None:raise ValueError('MISSION_EXECUTABLE_NOT_APPROVED')
        with self._approval_lock:
            key=(role,digest(packet))
            if key not in self._approved:raise ValueError('MISSION_PACKET_NOT_APPROVED')
            self._approved.remove(key)
        self.transport.verify_executable()
        answer,receipt=self.transport(role,packet)
        if receipt is not None:receipt['executable_sha256']=self.transport.executable_sha256
        return answer,receipt

class DraftLedger:
    """Persist each approved dispatch before sending; unknown outcomes never replay."""
    def __init__(self,out,root,identity,broker):
        self.out=Path(out).absolute();self.root=Path(root).resolve(strict=True);self.identity=identity;self.broker=broker;self.lock=None
        if self.out.resolve()!=self.out or self.out==self.root or self.root in self.out.parents or self.out in self.root.parents:
            raise ValueError('MISSION_SEPARATE_OUTPUT')
    def save(self):
        with tempfile.NamedTemporaryFile(dir=self.out,prefix='.draft-',delete=False) as f:
            f.write(canonical(self.row));f.flush();os.fsync(f.fileno())
        os.replace(f.name,self.out/'draft.json')
        fd=os.open(self.out,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    def __enter__(self):
        self.out.mkdir(mode=0o700,exist_ok=True)
        if self.out.is_symlink() or not self.out.is_dir():raise ValueError('MISSION_DRAFT_STATE')
        self.lock=os.open(self.out/'lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            path=self.out/'draft.json'
            if path.exists() or path.is_symlink():
                if path.is_symlink() or not path.is_file():raise ValueError('MISSION_DRAFT_STATE')
                self.row=json.loads(path.read_bytes())
                if self.row['identity']!=self.identity:raise ValueError('MISSION_STALE_DRAFT')
            else:
                if any(p.name!='lock' for p in self.out.iterdir()):raise ValueError('MISSION_DRAFT_STATE_NOT_EMPTY')
                self.row=dict(identity=self.identity,inflight=None,answers={},calls=[])
                self.save()
            if self.row['inflight'] is not None:raise ValueError('MISSION_DRAFT_UNCERTAIN_NO_AUTO_REPLAY')
            return self
        except BaseException:
            os.close(self.lock);self.lock=None;raise
    def __exit__(self,*args):
        os.close(self.lock);self.lock=None
    def approve(self,role,packet):
        tag=digest(packet)
        if tag in self.row['answers']:
            cached=self.row['answers'][tag]
            if cached.get('role')!=role or not isinstance(cached.get('answer'),str) or not codex_sol.receipt_ok(cached.get('receipt'),tag,message=cached.get('answer')):raise ValueError('MISSION_DRAFT_RECEIPT')
            return True
        return self.broker.approve(role,packet)
    def model(self,role,packet):
        tag=digest(packet)
        if tag in self.row['answers']:
            answer=self.row['answers'][tag]
            if answer.get('role')!=role or not isinstance(answer.get('answer'),str) or not codex_sol.receipt_ok(answer.get('receipt'),tag,message=answer.get('answer')):raise ValueError('MISSION_DRAFT_RECEIPT')
            if next_check.project_fingerprint(self.root)!=self.identity['source_sha256']:raise ValueError('MISSION_STALE_DRAFT')
            return answer['answer'],answer['receipt']
        if self.row['inflight'] is not None:raise ValueError('MISSION_DRAFT_UNCERTAIN_NO_AUTO_REPLAY')
        if next_check.project_fingerprint(self.root)!=self.identity['source_sha256']:raise ValueError('MISSION_STALE_DRAFT')
        self.row['inflight']=tag;self.row['calls'].append(dict(role=role,input_sha256=tag));self.save()
        answer,receipt=self.broker.model(role,packet)
        if not isinstance(answer,str) or not codex_sol.receipt_ok(receipt,tag,message=answer):raise ValueError('MISSION_DRAFT_RECEIPT')
        if next_check.project_fingerprint(self.root)!=self.identity['source_sha256']:raise ValueError('MISSION_STALE_DRAFT')
        self.row['answers'][tag]=dict(role=role,answer=answer,receipt=receipt);self.row['inflight']=None;self.save()
        return answer,receipt
