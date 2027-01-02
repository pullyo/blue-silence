"""Opt-in generic protected project terminal controller.

The manifest and command grants are trusted operator inputs. The disposable
synthetic backend runs fixed static checks, never host executables. The opt-in
Docker adapter requires two already provisioned, independently pinned containers;
it observes Docker isolation controls, not complete OS filesystem confinement.
The explicitly selected visible source inventory excludes .git, hidden/private
paths and unsupported file modes. This is not an official benchmark path.
"""
from dataclasses import asdict,replace,dataclass
import ast
import asyncio
import base64
import json
from pathlib import Path,PurePosixPath
import os
import re
import stat
import secrets
import time
from types import MappingProxyType,SimpleNamespace

from .benchmark_model_loop import Limits,run as run_loop,_command,_text,MAX_INSTRUCTION
from .real_document import canonical,digest
from .harbor_worker import DockerTransport,_IMAGE_REF
from .project_public_tests import PublicTestsDockerTransport,validate_public_scope,check_artifact_public,IMPORT_PUBLIC
from .terminal_policy import RunnerProof,TaskEnvelope,CommandIntent,CommandGrant,TerminalPolicy
from .project_sol import _scan

_MAX_FILES=512
_MAX_BYTES=16*1024*1024
_FILE_MODES={0o600,0o644,0o700,0o755}
_SHA=re.compile(r'[a-f0-9]{64}\Z')
_CHECK=re.compile(r'[a-zA-Z0-9_]{1,80}\Z')
_FIELDS={'schema','source','instruction','files','snapshot_sha256','read_prefixes','write_prefixes','run_commands',
         'verifier_contract_sha256','limits','max_repairs','backend','manifest_sha256'}

def _hash(x):return type(x) is str and _SHA.fullmatch(x) is not None

def _root(path):
    p=Path(path)
    if not p.is_absolute() or p.resolve(strict=True)!=p or not p.is_dir():raise ValueError('PROJECT_ROOT_UNTRUSTED')
    return p

def _file_entry(root,rel):
    if not _safe_rel(rel) or rel=='.':raise ValueError('PROJECT_FILE_PATH')
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        parts=rel.split('/')
        for component in parts[:-1]:
            child=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=child
        f=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        try:
            a=os.fstat(f)
            if not stat.S_ISREG(a.st_mode) or a.st_size>_MAX_BYTES or a.st_nlink!=1 or stat.S_IMODE(a.st_mode) not in _FILE_MODES:raise ValueError('PROJECT_FILE_UNTRUSTED')
            with os.fdopen(f,'rb',closefd=False) as stream:data=stream.read(_MAX_BYTES+1)
            b=os.fstat(f)
            if len(data)!=a.st_size or (a.st_size,a.st_mode,a.st_mtime_ns,a.st_ctime_ns)!=(b.st_size,b.st_mode,b.st_mtime_ns,b.st_ctime_ns):raise ValueError('PROJECT_FILE_CHANGED')
            return data,stat.S_IMODE(a.st_mode)
        finally:os.close(f)
    finally:os.close(fd)

def _read_files(root,files):
    if type(files) not in (tuple,list) or not 1<=len(files)<=_MAX_FILES or len(set(files))!=len(files):raise ValueError('PROJECT_FILE_LIMIT')
    data={};size=0
    for rel in sorted(files):
        b,mode=_file_entry(root,rel);size+=len(b)
        if size>_MAX_BYTES:raise ValueError('PROJECT_TOTAL_BYTES_LIMIT')
        data[rel]=(b,mode)
    return data

def _inventory(root):
    found=[]
    def fail(exc):raise exc
    for directory,dirs,files in os.walk(root,followlinks=False,onerror=fail):
        d=Path(directory)
        for name in dirs+files:
            entry=d/name;rel=entry.relative_to(root).as_posix()
            if rel=='.git':continue
            if not _safe_rel(rel) or entry.is_symlink():raise ValueError('PROJECT_UNAPPROVED_ENTRY')
        if d==root and '.git' in dirs:dirs.remove('.git')
        for name in files:
            rel=(d/name).relative_to(root).as_posix()
            if rel=='.git':continue
            found.append(rel)
            if len(found)>_MAX_FILES:raise ValueError('PROJECT_FILE_LIMIT')
    return sorted(found)

def _manifest_files(data):return [{'path':p,'sha256':digest(b),'bytes':len(b),'mode':mode} for p,(b,mode) in sorted(data.items())]
def _snapshot(data):return digest(canonical(_manifest_files(data)))
def _body_hash(value,key):return digest(canonical({k:v for k,v in value.items() if k!=key}))

_PRIVATE={'secret','secrets','credentials','auth.json','verifier','oracle','solution','solutions','docker.sock','proc','sys','dev','root'}
_EXEC_DENIED={'sh','bash','dash','zsh','fish','ksh','sudo','su','docker','podman','nsenter','mount','chroot','env'}
_COMPONENT=re.compile(r'[A-Za-z0-9_.-]{1,100}\Z')
def _safe_rel(value):
    return value=='.' or (type(value) is str and len(value)<=1024 and not value.startswith('/') and
             all(_COMPONENT.fullmatch(x) and not x.startswith('.') and x.lower() not in _PRIVATE for x in value.split('/')))
def _within(path,prefixes):return any(x=='.' or path==x or path.startswith(x+'/') for x in prefixes)

@dataclass(frozen=True)
class ProjectScope:
    read_prefixes:tuple
    write_prefixes:tuple
    commands:tuple
    @property
    def scope_sha256(self):return digest(canonical(asdict(self)))
    def check(self,argv,cwd):
        if not _safe_rel(cwd) or type(argv) not in (tuple,list) or not argv:raise ValueError('PROJECT_COMMAND_SCOPE')
        if argv[0]=='run':
            if cwd!='.' or tuple(argv) not in self.commands:raise ValueError('PROJECT_EXACT_COMMAND_REQUIRED')
            return
        if argv[0] not in ('read','list','write','mkdir') or len(argv)!=(3 if argv[0]=='write' else 2) or not _safe_rel(argv[1]):raise ValueError('PROJECT_COMMAND_SCOPE')
        rel=argv[1] if cwd=='.' else cwd if argv[1]=='.' else cwd+'/'+argv[1]
        if argv[0] in ('read','list'):
            if not _within(rel,self.read_prefixes):raise ValueError('PROJECT_READ_SCOPE')
        else:
            if rel=='.' or not _within(rel,self.write_prefixes):raise ValueError('PROJECT_WRITE_SCOPE')
            if argv[0]=='write':
                # Match the frozen text-loop grammar: empty writes are not
                # currently expressible (neither empty arg nor '-' sentinel).
                if not argv[2] or argv[2]=='-':raise ValueError('PROJECT_EMPTY_WRITE_UNSUPPORTED')
                b=base64.b64decode(argv[2],validate=True)
                if len(b)>32768 or base64.b64encode(b).decode()!=argv[2]:raise ValueError('PROJECT_WRITE_BYTES')

def _scope(read,write,commands,limits):
    if any(type(x) not in (list,tuple) for x in (read,write,commands)) or not commands or len(commands)>32:raise ValueError('PROJECT_COMMANDS')
    for prefixes in (read,write):
        if len(prefixes)>64 or len(set(prefixes))!=len(prefixes) or any(not _safe_rel(x) for x in prefixes):raise ValueError('PROJECT_PATH_SCOPE')
    for cmd in commands:
        if type(cmd) not in (list,tuple) or len(cmd)<2 or cmd[0]!='run':raise ValueError('PROJECT_COMMANDS')
        _command({'action':'COMMAND','argv':list(cmd),'cwd':'.','timeout_ms':250,'max_output_bytes':128},limits)
        exe=PurePosixPath(cmd[1])
        if not cmd[1].startswith(('/usr/bin/','/usr/local/bin/','/bin/')) or exe.name in _EXEC_DENIED or any(not _COMPONENT.fullmatch(x) for x in exe.parts[1:]):raise ValueError('PROJECT_EXECUTABLE_SCOPE')
    if len({tuple(c) for c in commands})!=len(commands):raise ValueError('PROJECT_COMMANDS')
    return ProjectScope(tuple(read),tuple(write),tuple(tuple(c) for c in commands))

def _backend_config(value,contract,max_repairs):
    if value is None or value=={'mode':'synthetic'}:return {'mode':'synthetic'}
    keys={'mode','worker_id','worker_image','verifier_id','verifier_image','verifier_argv','workspace_root','trusted_linux_vm'}
    if (type(value) is not dict or not keys<=set(value)<=keys|{'worker_python','verifier_python','repair_verifier_id','public_tests'} or value['mode']!='docker' or value['trusted_linux_vm'] is not True
        or not all(_hash(value[k]) for k in ('worker_id','verifier_id')) or value['worker_id']==value['verifier_id']
        or not all(type(value[k]) is str and _IMAGE_REF.fullmatch(value[k]) for k in ('worker_image','verifier_image'))
        or value['worker_image']==value['verifier_image'] or value['workspace_root'] not in ('/workspace','/app','/task')
        or any(value.get(k,'/usr/bin/python3') not in ('/usr/bin/python3','/usr/local/bin/python3') for k in ('worker_python','verifier_python'))
        or type(value['verifier_argv']) is not list or not value['verifier_argv']
        or (max_repairs==0 and 'repair_verifier_id' in value)
        or (max_repairs==1 and (not _hash(value.get('repair_verifier_id')) or value['repair_verifier_id'] in (value['worker_id'],value['verifier_id'])))):raise ValueError('PROJECT_DOCKER_MANIFEST')
    # Exact trusted verification command and immutable separate image bound to contract.
    _scope(('.',),(),[('run',*value['verifier_argv'])],Limits())
    if digest(canonical({k:v for k,v in value.items() if k.startswith('verifier_')}))!=contract:raise ValueError('PROJECT_VERIFIER_CONTRACT_MISMATCH')
    return dict(value)

def preview(source,instruction,*,files,read_prefixes,write_prefixes,run_commands,verifier_contract_sha256,limits=Limits(),max_repairs=1,backend=None):
    p=_root(source)
    if (not _text(instruction,MAX_INSTRUCTION-300,multiline=True) or not instruction.strip() or not _hash(verifier_contract_sha256)
        or type(max_repairs) is not int or max_repairs not in (0,1) or not isinstance(limits,Limits)):
        raise ValueError('PROJECT_MANIFEST_INPUT')
    _scope(read_prefixes,write_prefixes,run_commands,limits)
    backend=_backend_config(backend,verifier_contract_sha256,max_repairs)
    if sorted(files)!=_inventory(p):raise ValueError('PROJECT_SNAPSHOT_NOT_COMPLETE')
    data=_read_files(p,files)
    if 'public_tests' in backend:validate_public_scope(backend['public_tests'],_manifest_files(data),write_prefixes)
    body={'schema':'blusil-project-terminal/v1','source':str(p),'instruction':instruction,'files':_manifest_files(data),
          'snapshot_sha256':_snapshot(data),'read_prefixes':list(read_prefixes),'write_prefixes':list(write_prefixes),
          'run_commands':[list(c) for c in run_commands],'verifier_contract_sha256':verifier_contract_sha256,
          'limits':asdict(limits),'max_repairs':max_repairs,'backend':backend}
    return body|{'manifest_sha256':digest(canonical(body))}

def _validate(plan,approval):
    if type(plan) is not dict or set(plan)!=_FIELDS or not _hash(approval) or plan.get('manifest_sha256')!=approval or _body_hash(plan,'manifest_sha256')!=approval:
        raise ValueError('PROJECT_APPROVAL_MISMATCH')
    limits=Limits(**plan['limits']);files=tuple(x['path'] for x in plan['files'])
    expected=preview(plan['source'],plan['instruction'],files=files,read_prefixes=plan['read_prefixes'],write_prefixes=plan['write_prefixes'],
          run_commands=plan['run_commands'],verifier_contract_sha256=plan['verifier_contract_sha256'],limits=limits,max_repairs=plan['max_repairs'],backend=plan['backend'])
    if expected!=plan:raise ValueError('PROJECT_SNAPSHOT_STALE')
    data=_read_files(_root(plan['source']),files)
    if _snapshot(data)!=plan['snapshot_sha256'] or _inventory(_root(plan['source']))!=list(files):raise ValueError('PROJECT_SNAPSHOT_STALE')
    return limits,_scope(plan['read_prefixes'],plan['write_prefixes'],plan['run_commands'],limits),data

class SyntheticBackend:
    """Disposable fixture only. Public static build/test commands are simulated."""
    def __init__(self,workspace,files):
        self.workspace=workspace
        workspace.mkdir(mode=0o700)
        for rel,(b,mode) in files.items():
            path=workspace/rel;path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as f:f.write(b);os.fchmod(f.fileno(),mode)
        self.workspace_id=digest(canonical({'workspace':str(workspace),'snapshot':_snapshot(files)}))
        self.closed=False
    async def snapshot(self):
        if self.closed:raise ValueError('PROJECT_BACKEND_CLOSED')
        files=_inventory(self.workspace)
        return _read_files(self.workspace,files)
    async def execute(self,intent):
        if self.closed:raise ValueError('PROJECT_BACKEND_CLOSED')
        if intent.argv[0]=='run':
            # These are fixed fixture checks, not invocation of these executable
            # names. Never interpret model code; parse Python source only.
            if intent.argv not in (('run','/usr/bin/build'),('run','/usr/bin/test')):raise ValueError('SYNTHETIC_EXECUTABLE_DENIED')
            ok=True
            try:
                data=await self.snapshot()
                for rel,(b,mode) in data.items():
                    if rel.endswith('.py'):ast.parse(b,filename=rel)
            except (ValueError,SyntaxError,UnicodeError):ok=False
            return {'return_code':0 if ok else 1,'stdout':'synthetic static check passed' if ok else '',
                    'stderr':'' if ok else 'synthetic static check failed','termination_verified':True}
        verb=intent.argv[0];rel=intent.argv[1] if intent.cwd=='.' else intent.cwd if intent.argv[1]=='.' else intent.cwd+'/'+intent.argv[1]
        if not _safe_rel(rel):raise ValueError('PROJECT_FILE_PATH')
        path=self.workspace/rel
        if path.resolve()!=path or path.is_symlink():raise ValueError('PROJECT_FILE_PATH')
        try:
            if verb=='read':out=_file_entry(self.workspace,rel)[0].decode('utf-8')
            elif verb=='list':out='\n'.join(sorted(x.name for x in path.iterdir()))
            elif verb=='mkdir':path.mkdir(mode=0o700);out='created'
            elif verb=='write':
                if rel=='.':raise ValueError('PROJECT_FILE_PATH')
                b=base64.b64decode(intent.argv[2],validate=True)
                tmp=path.parent/('.write-'+secrets.token_hex(8))
                try:
                    mode=_file_entry(self.workspace,rel)[1] if path.exists() else 0o600
                    with tmp.open('xb') as f:f.write(b);os.fchmod(f.fileno(),mode)
                    os.replace(tmp,path)
                finally:
                    if tmp.exists():tmp.unlink()
                out='written'
            else:raise ValueError('PROJECT_COMMAND_SCOPE')
            return {'return_code':0,'stdout':out,'stderr':'','termination_verified':True}
        except (OSError,UnicodeError):return {'return_code':1,'stdout':'','stderr':'synthetic file operation failed','termination_verified':True}
    async def close(self):self.closed=True

class _Broker:
    def __init__(self,plan,scope,backend,instruction,journal,deadline_ns,limits,output_budget,round_no):
        self.scope=scope;self.plan=plan;self.backend=backend;self.closed=False
        bound=digest(canonical({'manifest':plan['manifest_sha256'],'scope':scope.scope_sha256,'round':round_no,'workspace':backend.workspace_id}))
        instruction_hash=digest(instruction.encode())
        # Synthetic-only runner metadata: never interpreted as actual OS proof.
        proof=RunnerProof.create(task_id='generic-project',revision=f'round-{round_no}',instruction_sha256=instruction_hash,
            container_id=backend.workspace_id,scope_sha256=bound,network_blocked=True,host_mounts_blocked=True,
            host_credentials_blocked=True,verifier_separate=True)
        self.envelope=TaskEnvelope('generic-project',f'round-{round_no}',instruction_hash,bound,backend.workspace_id,
            proof.proof_sha256,deadline_ns,limits.max_commands,output_budget)
        self.policy=TerminalPolicy(self.envelope,proof,journal_path=journal);self.lock=asyncio.Lock()
    async def propose(self,*,argv,cwd,timeout_ms,output_limit):
        if self.closed or self.policy.status()['state']!='READY':raise ValueError('PROJECT_SESSION_FENCED')
        self.scope.check(argv,cwd)
        if argv[0]=='run' and (cwd!='.' or argv not in self.plan['run_commands']):raise ValueError('PROJECT_EXACT_COMMAND_REQUIRED')
        if timeout_ms<250:raise ValueError('PROJECT_TIMEOUT_LIMIT')
        i=CommandIntent(self.envelope.task_sha256,self.policy.status()['calls']+1,tuple(argv),cwd,timeout_ms,output_limit);i.validate();return i
    async def execute(self,intent,grant):
        async with self.lock:
            if self.closed:raise ValueError('PROJECT_SESSION_FENCED')
            self.scope.check(intent.argv,intent.cwd)
            if intent.argv[0]=='run' and (intent.cwd!='.' or list(intent.argv) not in self.plan['run_commands']):raise ValueError('PROJECT_EXACT_COMMAND_REQUIRED')
            self.policy.consume(intent,grant)
            stdout=stderr=None
            try:
                v=await asyncio.wait_for(self.backend.execute(intent),intent.timeout_ms/1000)
                if type(v) is not dict or set(v)!={'stdout','stderr','return_code','termination_verified'} or v['termination_verified'] is not True or type(v['return_code']) is not int or not 0<=v['return_code']<=255 or type(v['stdout']) is not str or type(v['stderr']) is not str:raise ValueError('PROJECT_EXECUTION_EVIDENCE')
                stdout,stderr=v['stdout'],v['stderr'];_scan(stdout);_scan(stderr);output=canonical({'stdout':stdout,'stderr':stderr})
                if len(output)>intent.max_output_bytes:raise ValueError('PROJECT_OUTPUT_LIMIT')
                receipt=self.policy.settle(intent,confirmed=True,exit_code=v['return_code'],output=output,termination_verified=True)
            except asyncio.CancelledError:
                self.closed=True;self.policy.settle(intent,confirmed=False,exit_code=None,output=None,termination_verified=False);raise
            except Exception:
                self.closed=True;receipt=self.policy.settle(intent,confirmed=False,exit_code=None,output=None,termination_verified=False)
            if receipt.status!='COMPLETED':stdout=stderr=None;self.closed=True
            body={'status':receipt.status,'intent_sha256':receipt.intent_sha256,'task_sha256':intent.task_sha256,
                    'return_code':receipt.exit_code,'stdout':stdout,'stderr':stderr,'termination_verified':receipt.termination_verified,
                    'output_sha256':receipt.output_sha256,'output_bytes':receipt.output_bytes,'task_verified':False}
            return body|{'receipt_sha256':digest(canonical(body))}


def verification_receipt(request,*,status,checks,evidence_sha256=None):
    if (type(checks) is not dict or not checks or len(checks)>64 or any(type(k) is not str or not _CHECK.fullmatch(k) or type(v) is not bool for k,v in checks.items())
        or (evidence_sha256 is not None and not _hash(evidence_sha256)) or status not in ('PASS','FAIL','UNKNOWN') or (status=='PASS' and not all(checks.values())) or (status=='FAIL' and all(checks.values()))):raise ValueError('PROJECT_VERIFIER_RESULT')
    body={'schema':'project-terminal-verification/v1','request_sha256':request['request_sha256'],'status':status,'checks':dict(checks),'evidence_sha256':evidence_sha256}
    return body|{'receipt_sha256':digest(canonical(body))}


async def run_project(plan,*,approved_sha256,run_dir,provider,backend_factory,approve,verifier,approve_repair=None):
    """Run the exact approved snapshot in a new private run.

    The provider proposes commands; trusted approve echoes the exact intent hash.
    Independent verifier sees immutable workspace snapshot bytes, not model DONE.
    Synthetic verification callback is trusted; the live route instead uses
    the exact separate pinned verifier command and bound artifact. Docker
    controls are observed, not proof of complete OS containment. One live repair requires an explicit second preprovisioned empty
    verifier container with the same pinned verifier image and command. The inherited Harbor transport denies tests/ and other hidden
    verifier paths in live workspaces even if public tests are listed in a
    manifest unless separately opted in to the protected public-test policy
    with exact root-owned test inventory and nonroot writable siblings.
    """
    plan=json.loads(canonical(plan))
    limits,scope,files=_validate(plan,approved_sha256)
    mode=plan['backend']['mode']
    if (mode=='synthetic' and backend_factory is not SyntheticBackend) or (mode=='docker' and (backend_factory is not LiveDockerBackend or verifier is not None)):
        raise ValueError('PROJECT_BACKEND_AUTHORITY')
    p=Path(run_dir)
    if not p.is_absolute() or p.parent.resolve()!=p.parent:raise ValueError('PROJECT_RUN_PATH')
    parent=p.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.getuid() or parent.st_mode&0o077:raise ValueError('PROJECT_RUN_PRIVATE_PARENT')
    if p==Path(plan['source']) or Path(plan['source']) in p.parents:raise ValueError('PROJECT_RUN_INSIDE_SOURCE')
    try:p.mkdir(mode=0o700)
    except FileExistsError as e:raise ValueError('PROJECT_RUN_ALREADY_CLAIMED') from e
    deadline_ns=time.monotonic_ns()+int(limits.deadline_seconds*1e9)
    async with asyncio.timeout(limits.deadline_seconds):
        backend=backend_factory(p/'workspace',files) if mode=='synthetic' else await LiveDockerBackend.open(plan,scope,files)
    rounds=[];verifications=[];repair_approvals=[];repair_count=0;model_left=limits.max_model_calls;cmd_left=limits.max_commands
    remaining_output=limits.max_commands*limits.max_output_bytes
    instruction=plan['instruction'];status='UNKNOWN';reason='RUN_INTERRUPTED'
    if mode=='docker':verifier=backend.verify_artifact
    try:
        while True:
            remaining=(deadline_ns-time.monotonic_ns())/1e9
            if remaining<=0 or model_left<=0 or cmd_left<=0 or remaining_output<128:status,reason='BUDGET_EXHAUSTED','PROJECT_TOTAL_LIMIT';break
            round_limits=replace(limits,max_model_calls=model_left,max_commands=cmd_left,deadline_seconds=remaining,
                max_output_bytes=min(limits.max_output_bytes,remaining_output))
            broker=_Broker(plan,scope,backend,instruction,p/f'round-{repair_count}.sqlite',deadline_ns,round_limits,remaining_output,repair_count)
            async def grant(i):
                ans=await approve(i)
                return CommandGrant(i.intent_sha256,deadline_ns,True) if ans==i.intent_sha256 else None
            result=await run_loop(instruction,task_sha256=broker.envelope.task_sha256,provider=provider,broker=broker,approve=grant,limits=round_limits)
            broker.closed=True;rounds.append(result);model_left-=result['model_calls'];cmd_left-=result['command_calls']
            remaining_output-=sum(r['output_bytes'] or 0 for r in result['command_receipts'])
            if result['status']!='AWAITING_INDEPENDENT_VERIFICATION':status,reason=result['status'],result['reason'];break
            if time.monotonic_ns()>=deadline_ns:status,reason='BUDGET_EXHAUSTED','PROJECT_VERIFY_DEADLINE';break
            try:
                async with asyncio.timeout(max(0,(deadline_ns-time.monotonic_ns())/1e9)):
                    snapshot=await backend.snapshot()
                if any(not _within(path,scope.write_prefixes) and snapshot.get(path)!=value for path,value in files.items()) or any(path not in files and not _within(path,scope.write_prefixes) for path in snapshot):
                    raise ValueError('PROJECT_ARTIFACT_WRITE_SCOPE')
            except Exception:status,reason='UNKNOWN','PROJECT_ARTIFACT_UNCONFIRMED';break
            request={'manifest_sha256':approved_sha256,'contract_sha256':plan['verifier_contract_sha256'],'workspace_sha256':_snapshot(snapshot),
                     'loop_sha256':result['result_sha256'],'round':repair_count,'artifact_files':_manifest_files(snapshot)}
            request=request|{'request_sha256':digest(canonical(request))}
            try:
                async with asyncio.timeout(max(0,(deadline_ns-time.monotonic_ns())/1e9)):
                    artifact_view=snapshot if mode=='docker' else {path:b for path,(b,mode_bits) in snapshot.items()}
                    # Independent verifier receives immutable files; source mode metadata is bound in the request.
                    receipt=await verifier(json.loads(canonical(request)),MappingProxyType(artifact_view))
                    after_verify=await backend.snapshot()
                if time.monotonic_ns()>=deadline_ns:raise TimeoutError('PROJECT_VERIFY_DEADLINE')
                if (mode=='docker' and not _hash(receipt.get('evidence_sha256')) or receipt!=verification_receipt(request,status=receipt['status'],checks=receipt['checks'],evidence_sha256=receipt.get('evidence_sha256')) or _snapshot(after_verify)!=request['workspace_sha256']):
                    raise ValueError('PROJECT_VERIFIER_EVIDENCE')
            except Exception:status,reason='UNKNOWN','PROJECT_VERIFIER_UNCONFIRMED';break
            verifications.append(receipt)
            if receipt['status']=='PASS':status,reason=('SYNTHETIC_VERIFIED','INDEPENDENT_FIXTURE_PASS') if mode=='synthetic' else ('VERIFIED_ARTIFACT','INDEPENDENT_PINNED_VERIFIER_PASS');break
            if receipt['status']=='UNKNOWN':status,reason='UNKNOWN','PROJECT_VERIFIER_UNKNOWN';break
            status,reason='FAILED_VERIFICATION','INDEPENDENT_FIXTURE_FAIL'
            if repair_count>=plan['max_repairs'] or approve_repair is None:break
            failure_ids=sorted(k for k,v in receipt['checks'].items() if not v)
            repair={'manifest_sha256':approved_sha256,'workspace_sha256':request['workspace_sha256'],'verification_sha256':receipt['receipt_sha256'],
                    'remaining_model_calls':model_left,'remaining_command_calls':cmd_left,'remaining_output_bytes':remaining_output}
            repair=repair|{'repair_sha256':digest(canonical(repair))}
            try:
                async with asyncio.timeout(max(0,(deadline_ns-time.monotonic_ns())/1e9)):
                    ans=await approve_repair(dict(repair))
                    if time.monotonic_ns()>=deadline_ns:raise TimeoutError('PROJECT_REPAIR_DEADLINE')
                    if ans!=repair['repair_sha256']:break
                    if _snapshot(await backend.snapshot())!=repair['workspace_sha256']:raise ValueError('PROJECT_REPAIR_SNAPSHOT_STALE')
                    if mode=='docker':await backend.authorize_repair(repair)
                if time.monotonic_ns()>=deadline_ns:raise TimeoutError('PROJECT_REPAIR_DEADLINE')
                repair_approvals.append(repair)
            except Exception:status,reason='UNKNOWN','PROJECT_REPAIR_APPROVAL_UNCONFIRMED';break
            repair_count+=1
            instruction=plan['instruction']+'\nIndependent verifier failed checks: '+', '.join(failure_ids)+'. Repair only the approved scope; verify again.'
            if not _text(instruction,MAX_INSTRUCTION,multiline=True):status,reason='HELD','PROJECT_REPAIR_CONTEXT_LIMIT';break
    except asyncio.CancelledError:status,reason='UNKNOWN','PROJECT_RUN_CANCELLED'
    finally:await backend.close()
    try:source_unchanged=_snapshot(_read_files(_root(plan['source']),tuple(x['path'] for x in plan['files'])))==plan['snapshot_sha256'] and _inventory(_root(plan['source']))==[x['path'] for x in plan['files']]
    except (ValueError,OSError):source_unchanged=False
    if not source_unchanged:status,reason='UNKNOWN','PROJECT_ORIGINAL_CHANGED'
    if status in ('VERIFIED_ARTIFACT','SYNTHETIC_VERIFIED') and time.monotonic_ns()>=deadline_ns:status,reason='UNKNOWN','PROJECT_FINAL_DEADLINE'
    body={'schema':'project-terminal-result/v1','manifest_sha256':approved_sha256,'status':status,'reason':reason,'rounds':rounds,
          'verifications':verifications,'repair_approvals':repair_approvals,'repair_count':repair_count,'source_unchanged':source_unchanged,'synthetic_only':mode=='synthetic',
          'os_sandbox_verified':False,'container_isolation_observed':mode=='docker','task_verified':mode=='docker' and status=='VERIFIED_ARTIFACT',
          'task_success':True if mode=='docker' and status=='VERIFIED_ARTIFACT' else None}
    report=body|{'result_sha256':digest(canonical(body))}
    with (p/'receipt.json').open('xb') as f:f.write(canonical(report)+b'\n');f.flush();os.fsync(f.fileno())
    return report

# These fixed trusted scripts never execute project code. Only the exact pinned
# worker/verifier images run a separately approved executable through the
# existing DockerTransport termination and output controls. No host mounts.
_EXPORT=r'''
import os,sys,stat,json,base64,re
root=sys.argv[1];result={};total=0;MODES={0o600,0o644,0o700,0o755}
if not os.path.isabs(root) or os.path.realpath(root)!=root:raise SystemExit(2)
rootfd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in root.split('/')[1:]:
  if not part or part in ('.','..'):raise SystemExit(2)
  child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=rootfd);os.close(rootfd);rootfd=child
 for d,dirs,files,fd in os.fwalk('.',dir_fd=rootfd,follow_symlinks=False,onerror=lambda e:(_ for _ in ()).throw(e)):
  for name in dirs+files:
   if not name or name.startswith('.') or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',name) or stat.S_ISLNK(os.stat(name,dir_fd=fd,follow_symlinks=False).st_mode):raise SystemExit(2)
  for name in files:
   rel=os.path.normpath(os.path.join(d,name));fdesc=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
   try:
    st=os.fstat(fdesc);mode=stat.S_IMODE(st.st_mode)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or mode not in MODES or st.st_size>16777216-total:raise SystemExit(2)
    with os.fdopen(fdesc,'rb',closefd=False) as f:b=f.read(st.st_size+1)
    after=os.fstat(fdesc)
    if len(b)!=st.st_size or (st.st_size,st.st_mode,st.st_mtime_ns,st.st_ctime_ns)!=(after.st_size,after.st_mode,after.st_mtime_ns,after.st_ctime_ns):raise SystemExit(2)
    total+=len(b);result[rel]={'data':base64.b64encode(b).decode(),'mode':mode}
    if len(result)>512:raise SystemExit(2)
   finally:os.close(fdesc)
finally:os.close(rootfd)
print(json.dumps(result,separators=(',',':')))
'''
_IMPORT=r'''
import os,sys,json,base64,re
root=sys.argv[1];MODES={0o600,0o644,0o700,0o755}
if not os.path.isabs(root) or os.path.realpath(root)!=root:raise SystemExit(2)
rootfd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in root.split('/')[1:]:
  if not part or part in ('.','..'):raise SystemExit(2)
  child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=rootfd);os.close(rootfd);rootfd=child
 if os.listdir(rootfd):raise SystemExit(2)
 items=json.loads(sys.stdin.buffer.read(24000000));total=0
 if not isinstance(items,dict) or len(items)>512:raise SystemExit(2)
 for rel,value in items.items():
  if not rel or rel.startswith('/') or any(not x or x.startswith('.') or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',x) for x in rel.split('/')):raise SystemExit(2)
  if not isinstance(value,dict) or set(value)!={'data','mode'} or type(value['mode']) is not int or value['mode'] not in MODES:raise SystemExit(2)
  b=base64.b64decode(value['data'],validate=True);total+=len(b)
  if total>16777216:raise SystemExit(2)
  fd=os.dup(rootfd)
  try:
   parts=rel.split('/')
   for part in parts[:-1]:
    try:os.mkdir(part,mode=0o700,dir_fd=fd)
    except FileExistsError:pass
    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=child
   output=os.open(parts[-1],os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=fd)
   with os.fdopen(output,'wb') as f:f.write(b);f.flush();os.fchmod(f.fileno(),value['mode'])
  finally:os.close(fd)
finally:os.close(rootfd)
'''

class LiveDockerBackend:
    """Opt-in already-provisioned Linux Docker worker and **separate** verifier.

    Operator must prepare exact approved source in worker workspace and an
    empty verifier workspace. Their distinct immutable image and container IDs
    plus exact verifier command are manifest-bound. No container create, Docker
    image pull, host mount, credential copy or host shell is performed here.
    Existing Harbor transport's literal-path/probe limits remain fail closed.
    One repair is optional: manifest pins a second, separately provisioned
    empty verifier container using the same immutable image and exact command.
    No verifier is reused after a verdict or uncertain transfer/execution.
    """
    def __init__(self,*_):raise ValueError('PROJECT_LIVE_FACTORY_REQUIRED')
    @classmethod
    async def open(cls,plan,scope,files):
        cfg=_backend_config(plan['backend'],plan['verifier_contract_sha256'],plan['max_repairs'])
        self=object.__new__(cls);self.plan=plan;self.scope=scope;self.root=cfg['workspace_root'];self.closed=False
        worker_scope=SimpleNamespace(workspace_root=self.root,python_executable=cfg.get('worker_python','/usr/bin/python3'))
        verifier_scope=SimpleNamespace(workspace_root=self.root,python_executable=cfg.get('verifier_python','/usr/bin/python3'))
        self.public=cfg.get('public_tests')
        transport_cls=PublicTestsDockerTransport if self.public is not None else DockerTransport
        extra={'public':self.public,'write_prefixes':scope.write_prefixes} if self.public is not None else {}
        self.worker=transport_cls(cfg['worker_id'],worker_scope,expected_image=cfg['worker_image'],trusted_linux_vm=cfg['trusted_linux_vm'],**extra)
        self.verifier=transport_cls(cfg['verifier_id'],verifier_scope,expected_image=cfg['verifier_image'],trusted_linux_vm=cfg['trusted_linux_vm'],**extra)
        self.verifiers=[self.verifier]
        if cfg.get('repair_verifier_id') is not None:
            self.verifiers.append(transport_cls(cfg['repair_verifier_id'],verifier_scope,expected_image=cfg['verifier_image'],trusted_linux_vm=cfg['trusted_linux_vm'],**extra))
        self._used_rounds=set();self._first_receipt=None;self._first_request=None;self._repair_approved=False
        await self._verify_separation()
        self.workspace_id=digest(canonical({'worker_id':self.worker.container_id,'worker_image_id':self.worker.image_id,
            'verifiers':[{'id':v.container_id,'image_id':v.image_id} for v in self.verifiers],'snapshot':plan['snapshot_sha256']}))
        initial=await self.snapshot()
        if initial!=files:raise ValueError('PROJECT_PROVISIONED_WORKSPACE_MISMATCH')
        expected_tests={path:value for path,value in files.items() if self.public and self._is_public(path)}
        for verifier in self.verifiers:
            if await self._snapshot(verifier,allow_empty=True)!=expected_tests:raise ValueError('PROJECT_PROVISIONED_WORKSPACE_MISMATCH')
        return self
    def _is_public(self,path):return self.public is not None and any(path==r or path.startswith(r+'/') for r in self.public['roots'])

    async def _verify_separation(self):
        containers=[self.worker,*self.verifiers];namespaces=[]
        for container in containers:
            await container.verify();namespaces.append(await container.namespace())
        if (len(set(namespaces))!=len(containers) or any(v.image_id==self.worker.image_id for v in self.verifiers)
             or any(v.image_id!=self.verifier.image_id for v in self.verifiers)):
            raise ValueError('PROJECT_VERIFIER_NOT_SEPARATE')

    async def authorize_repair(self,repair):
        if (self.closed or self._used_rounds!={0} or self._repair_approved or len(self.verifiers)!=2 or not self._first_receipt
            or self._first_receipt['status']!='FAIL' or repair.get('verification_sha256')!=self._first_receipt['receipt_sha256']
            or repair.get('workspace_sha256')!=self._first_request['workspace_sha256']
            or repair.get('manifest_sha256')!=self.plan['manifest_sha256'] or repair.get('repair_sha256')!=_body_hash(repair,'repair_sha256')):
            raise ValueError('PROJECT_REPAIR_AUTHORITY')
        if _snapshot(await self.snapshot())!=repair['workspace_sha256']:raise ValueError('PROJECT_REPAIR_SNAPSHOT_STALE')
        self._repair_approved=True

    async def _snapshot(self,transport,*,allow_empty=False):
        if self.closed:raise ValueError('PROJECT_BACKEND_CLOSED')
        await transport.verify();prior=await transport._pids(5000)
        raw=await transport._call(['exec',transport.container_id,transport.scope.python_executable,'-I','-S','-c',_EXPORT,self.root],timeout_ms=15000,limit=24_000_000)
        if await transport._pids(5000)!=prior:raise ValueError('PROJECT_ARTIFACT_PROCESS_UNCONFIRMED')
        data=json.loads(raw)
        if type(data) is not dict or len(data)>_MAX_FILES or not allow_empty and not data:raise ValueError('PROJECT_ARTIFACT_INVALID')
        files={};size=0;source_paths={x['path'] for x in self.plan['files']}
        for path,v in data.items():
            if not _safe_rel(path) or path=='.' or (path not in source_paths and not _within(path,self.scope.write_prefixes)):raise ValueError('PROJECT_ARTIFACT_PATH_SCOPE')
            if type(v) is not dict or set(v)!={'data','mode'} or type(v['mode']) is not int or v['mode'] not in _FILE_MODES:raise ValueError('PROJECT_ARTIFACT_MODE')
            b=base64.b64decode(v['data'],validate=True);size+=len(b)
            if size>_MAX_BYTES or base64.b64encode(b).decode()!=v['data']:raise ValueError('PROJECT_ARTIFACT_LIMIT')
            files[path]=(b,v['mode'])
        if self.public is not None:
            check_artifact_public(self.public,files);await transport.verify()
        return files
    async def snapshot(self):return await self._snapshot(self.worker)
    async def execute(self,intent):
        if self.closed or self._used_rounds and (self._used_rounds!={0} or not self._repair_approved):raise ValueError('PROJECT_BACKEND_CLOSED')
        self.scope.check(intent.argv,intent.cwd);await self.worker.verify()
        return await self.worker.run(canonical({'root':self.root,'cwd':intent.cwd,'argv':list(intent.argv),
            'limit':intent.max_output_bytes,'timeout':max(.05,intent.timeout_ms/1000-.1)}),intent.timeout_ms)
    async def verify_artifact(self,request,files):
        round_no=request.get('round')
        if (type(round_no) is not int or not 0<=round_no<len(self.verifiers) or round_no in self._used_rounds
            or round_no==1 and (self._used_rounds!={0} or not self._repair_approved)
            or request.get('request_sha256')!=_body_hash(request,'request_sha256')
            or request.get('manifest_sha256')!=self.plan['manifest_sha256'] or request.get('contract_sha256')!=self.plan['verifier_contract_sha256']):
            raise ValueError('PROJECT_VERIFIER_ROUND_AUTHORITY')
        # Claim this fresh verifier before any transfer. Even UNKNOWN burns it;
        # the enclosing one-use run directory blocks restart replay.
        self._used_rounds.add(round_no)
        v=self.verifiers[round_no]
        if round_no==1:self._repair_approved=False
        await self._verify_separation()
        expected_tests={path:value for path,value in files.items() if self._is_public(path)}
        if _snapshot(files)!=request['workspace_sha256'] or await self._snapshot(v,allow_empty=True)!=expected_tests:raise ValueError('PROJECT_VERIFIER_ARTIFACT_MISMATCH')
        prior=await v._pids(5000)
        artifact=canonical({p:{'data':base64.b64encode(b).decode(),'mode':mode} for p,(b,mode) in files.items()})
        if self.public is not None:
            transferred=canonical({'root':self.root,'tests':self.public['roots'],'write':list(self.scope.write_prefixes),'items':{p:{'data':base64.b64encode(b).decode(),'mode':mode} for p,(b,mode) in files.items() if not self._is_public(p)}})
            await v._call(['exec','-i',v.container_id,v.scope.python_executable,'-I','-S','-c',IMPORT_PUBLIC],transferred,15000,4096)
        else:
            transferred=artifact
            await v._call(['exec','-i',v.container_id,v.scope.python_executable,'-I','-S','-c',_IMPORT,self.root],artifact,15000,4096)
        if await v._pids(5000)!=prior or await self._snapshot(v)!=dict(files):raise ValueError('PROJECT_VERIFIER_ARTIFACT_MISMATCH')
        result=await v.run(canonical({'root':self.root,'cwd':'.','argv':['run',*self.plan['backend']['verifier_argv']],
            'limit':1024,'timeout':30.0}),31000)
        if (type(result) is not dict or result.get('termination_verified') is not True or type(result.get('return_code')) is not int
                or not 0<=result['return_code']<=255):raise ValueError('PROJECT_VERIFIER_UNCONFIRMED')
        good=result['return_code']==0
        proof=digest(canonical({'request_sha256':request['request_sha256'],'round':round_no,'verifier_id':v.container_id,
            'verifier_image_id':v.image_id,'artifact_sha256':digest(artifact),'transfer_sha256':digest(transferred),'result_sha256':digest(canonical(result)),'termination_verified':True}))
        receipt=verification_receipt(request,status='PASS' if good else 'FAIL',checks={'pinned_verifier_exit_zero':good},evidence_sha256=proof)
        if round_no==0:self._first_receipt=receipt;self._first_request=dict(request)
        return receipt
    async def close(self):self.closed=True
