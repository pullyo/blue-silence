"""Bounded container-only Harbor Terminal worker, opt-in and fail closed.

The live factory is Linux Docker only, with explicit trusted operator inputs.
Offline fixtures demonstrate interfaces, not OS isolation or benchmark score.
The host never interprets model text as a shell program and never opens a
task's verifier, test, or solution artifacts. No provider credentials are
copied into the task. Official verifier execution is Harbor's separate stage.
"""
import asyncio
import base64
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import sys
import time
import tomllib

from .real_document import canonical, digest
from .terminal_policy import RunnerProof, TaskEnvelope, CommandIntent, TerminalPolicy

_HEX=re.compile(r'[0-9a-f]{64}\Z')
_IMAGE_REF=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,250}@sha256:[0-9a-f]{64}\Z')
_IMAGE_ID=re.compile(r'sha256:[0-9a-f]{64}\Z')
_COMPONENT=re.compile(r'[A-Za-z0-9_.-]{1,100}\Z')
_FORBIDDEN={'tests','test','verifier','solution','solutions','oracle','secrets','secret','credentials','auth.json',
            'docker.sock','host','proc','sys','dev','root','.codex','.ssh','.env'}
_SHELLS={'sh','bash','dash','zsh','fish','ksh','sudo','su','docker','podman','nsenter','mount','chroot','env'}
_ENV_KEYS={'PATH','LANG','LC_ALL','LC_CTYPE','TZ','HOME','USER','LOGNAME','HOSTNAME','TERM','PWD',
           'PYTHON_VERSION','PYTHON_SHA256','PYTHONUNBUFFERED','PYTHONDONTWRITEBYTECODE',
           'PYTHONHASHSEED','GPG_KEY','DEBIAN_FRONTEND'}
_MAX_WRITE=32768
_MAX_WIRE=262144
_LIVE_BIND=object()


def _safe_rel(value):
    if value=='.':return True
    return (type(value) is str and len(value)<=1024 and not value.startswith('/')
            and all(_COMPONENT.fullmatch(part) and not part.startswith('.') and part.lower() not in _FORBIDDEN
                    for part in value.split('/')))


def _within(path,prefixes):
    return any(prefix=='.' or path==prefix or path.startswith(prefix+'/') for prefix in prefixes)


@dataclass(frozen=True)
class TaskSpec:
    task_id:str
    revision:str
    instruction_sha256:str
    config_sha256:str
    instruction_bytes:bytes|None=field(default=None,repr=False)
    config_bytes:bytes|None=field(default=None,repr=False)
    pinned_image:str|None=None

    @classmethod
    def from_public_metadata(cls,task_id,revision,instruction,config,*,expected_instruction_sha256,expected_config_sha256):
        if type(instruction) is not bytes or type(config) is not bytes or max(len(instruction),len(config))>65536:
            raise ValueError('UNVERIFIED_TASK_METADATA')
        if digest(instruction)!=expected_instruction_sha256 or digest(config)!=expected_config_sha256:
            raise ValueError('TASK_METADATA_MISMATCH')
        parsed=tomllib.loads(config.decode())
        if (parsed.get('task',{}).get('name')!=task_id
                or parsed.get('verifier',{}).get('environment_mode')!='separate'
                or parsed.get('environment',{}).get('gpus',0)!=0):
            raise ValueError('TASK_VERIFIER_OR_ENVIRONMENT_UNSUPPORTED')
        if parsed.get('environment',{}).get('env') or parsed.get('environment',{}).get('environment_variables'):
            raise ValueError('TASK_CREDENTIALS_UNSUPPORTED')
        image=parsed.get("environment",{}).get("docker_image")
        if image is not None and (type(image) is not str or not _IMAGE_REF.fullmatch(image)):
            raise ValueError("UNPINNED_TASK_IMAGE")
        return cls(task_id,revision,digest(instruction),digest(config),instruction,config,image)

    def validate_live(self):
        # Re-derive from the trusted public bytes at the live boundary; a
        # synthetic/hand-constructed descriptor is not sufficient.
        expected=self.from_public_metadata(self.task_id,self.revision,self.instruction_bytes,self.config_bytes,
                     expected_instruction_sha256=self.instruction_sha256,expected_config_sha256=self.config_sha256)
        if expected!=self:raise ValueError("UNVERIFIED_TASK_METADATA")
        if self.pinned_image is None:raise ValueError("UNPINNED_TASK_IMAGE")


@dataclass(frozen=True)
class CommandScope:
    workspace_root:str
    read_prefixes:tuple[str,...]
    write_prefixes:tuple[str,...]
    executables:tuple[str,...]
    python_executable:str='/usr/bin/python3'

    def validate(self):
        if self.workspace_root not in ('/app','/workspace','/task'):
            raise ValueError('UNSUPPORTED_CONTAINER_WORKSPACE')
        if any(type(paths) is not tuple or len(paths)>64 or len(set(paths))!=len(paths)
               or any(not _safe_rel(p) for p in paths) for paths in (self.read_prefixes,self.write_prefixes)):
            raise ValueError('INVALID_TERMINAL_SCOPE')
        if type(self.executables) is not tuple or len(self.executables)>32 or len(set(self.executables))!=len(self.executables):
            raise ValueError("EXECUTABLE_SCOPE_DENIED")
        for exe in (*self.executables,self.python_executable):
            if (type(exe) is not str or not exe.startswith(('/usr/bin/','/usr/local/bin/','/bin/'))
                    or PurePosixPath(exe).as_posix()!=exe or '..' in PurePosixPath(exe).parts
                    or PurePosixPath(exe).name in _SHELLS or any(not _COMPONENT.fullmatch(p) for p in PurePosixPath(exe).parts[1:])):
                raise ValueError('EXECUTABLE_SCOPE_DENIED')
        if PurePosixPath(self.python_executable).name not in ('python3','python3.11','python3.12','python3.13','python3.14'):
            raise ValueError('CONTAINER_PYTHON_REQUIRED')

    @property
    def scope_sha256(self):
        self.validate()
        return digest(canonical(asdict(self)))

    def check(self,argv,cwd):
        self.validate()
        if type(argv) not in (list,tuple) or not argv or not _safe_rel(cwd):
            raise ValueError('COMMAND_SCOPE_DENIED')
        verb=argv[0]
        if verb in ('list','read','mkdir','write'):
            if len(argv)!=(3 if verb=='write' else 2) or not _safe_rel(argv[1]):
                raise ValueError('COMMAND_PATH_DENIED')
            rel=argv[1] if cwd=='.' else cwd if argv[1]=='.' else cwd+'/'+argv[1]
            if verb in ('list','read'):
                if not _within(rel,self.read_prefixes):raise ValueError('READ_SCOPE_DENIED')
            else:
                if rel=='.' or not _within(rel,self.write_prefixes):raise ValueError('WRITE_SCOPE_DENIED')
                if verb=='write':
                    try:data=b'' if argv[2]=='-' else base64.b64decode(argv[2],validate=True)
                    except (ValueError,TypeError) as exc:raise ValueError('INVALID_WRITE_BYTES') from exc
                    if len(data)>_MAX_WRITE or (argv[2]!='-' and base64.b64encode(data).decode()!=argv[2]):
                        raise ValueError('WRITE_BYTES_LIMIT')
        elif verb=='run':
            if len(argv)<2 or argv[1] not in self.executables:
                raise ValueError('EXECUTABLE_SCOPE_DENIED')
            if not _within(cwd,self.read_prefixes+self.write_prefixes):raise ValueError('CWD_SCOPE_DENIED')
            # Literal paths naming forbidden resources are not forwarded. The
            # real security boundary for approved executables is the isolated
            # container; arbitrary programs are not per-file OS confined.
            for arg in argv[2:]:
                parts=re.split(r'[/=\\\\]',arg.lower())
                if any(p in _FORBIDDEN or p.startswith('.codex') or p=='..' for p in parts):
                    raise ValueError('RUN_ARGUMENT_SCOPE_DENIED')
        else:raise ValueError('COMMAND_TOOL_UNSUPPORTED')


def _repo_digest(reference):
    if type(reference) is not str or not _IMAGE_REF.fullmatch(reference):
        raise ValueError('UNPINNED_TASK_IMAGE')
    repo,sha=reference.rsplit('@',1)
    # Docker RepoDigests omit a tag, but retain registry port. Strip a
    # colon only from the final repository path component.
    if repo.rfind(':')>repo.rfind('/'):
        repo=repo.rsplit(':',1)[0]
    return repo+'@'+sha


def validate_docker_inspection(value,container_id,*,expected_image=None,image_inspection=None):
    """Validate actual Docker inspect facts; never expose config values."""
    if type(value) is not dict or type(container_id) is not str or not _HEX.fullmatch(container_id) or value.get('Id')!=container_id:
        raise ValueError('CONTAINER_ID_MISMATCH')
    hc=value.get('HostConfig');config=value.get('Config')
    if type(hc) is not dict or type(config) is not dict or value.get('State',{}).get('Running') is not True:
        raise ValueError('CONTAINER_NOT_RUNNING')
    network_settings=value.get('NetworkSettings')
    if type(network_settings) is not dict or 'Networks' not in network_settings:
        raise ValueError('UNVERIFIED_DOCKER_ISOLATION')
    networks=network_settings['Networks']
    if (type(networks) is not dict or set(networks)-{'none'}
        or value.get('Mounts')!=[] or hc.get('Binds') not in (None,[]) or hc.get('Mounts') not in (None,[]) or hc.get('VolumesFrom') not in (None,[])
        or hc.get('Privileged') is not False or hc.get('NetworkMode')!='none'
        or hc.get('PidMode') not in ('','private') or hc.get('IpcMode') not in ('','private')
        or hc.get('UTSMode') not in ('','private') or hc.get('CgroupnsMode') not in ('','private')
        or hc.get('CapAdd') not in (None,[]) or hc.get('Devices') not in (None,[])
        or hc.get('DeviceRequests') not in (None,[]) or hc.get('DeviceCgroupRules') not in (None,[])
        or hc.get('SecurityOpt') not in (None,[]) or hc.get('ExtraHosts') not in (None,[])
        or hc.get('Links') not in (None,[]) or hc.get('PortBindings') not in (None,{}) or hc.get('Runtime','runc') not in ('runc','io.containerd.runc.v2')):
        raise ValueError('UNVERIFIED_DOCKER_ISOLATION')
    if expected_image is not None:
        resolved=value.get('Image')
        if (type(expected_image) is not str or not _IMAGE_REF.fullmatch(expected_image)
                or config.get('Image') not in (expected_image,_repo_digest(expected_image))
                or type(resolved) is not str or not _IMAGE_ID.fullmatch(resolved)
                or type(image_inspection) is not dict or image_inspection.get('Id')!=resolved
                or type(image_inspection.get('RepoDigests')) is not list
                or _repo_digest(expected_image) not in image_inspection['RepoDigests']):
            raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
    env=config.get('Env')
    if type(env) is not list or any(type(v) is not str or '=' not in v or v.split('=',1)[0] not in _ENV_KEYS for v in env):
        raise ValueError('UNVERIFIED_CONTAINER_CREDENTIALS')
    # PATH/HOME are task-image defaults, not host-provided credentials.
    for item in env:
        key,val=item.split('=',1)
        if len(val)>512 or any(ord(c)<32 for c in val) or re.search(r'(?i)(api[_-]?key|secret|password|token|Bearer )',val):
            raise ValueError('UNVERIFIED_CONTAINER_CREDENTIALS')
        if key=='GPG_KEY' and not re.fullmatch(r'[A-Fa-f0-9]{40}',val):raise ValueError('UNVERIFIED_CONTAINER_CREDENTIALS')
        if key=='HOME' and val not in ('/root','/home/agent','/tmp','/nonexistent','/home/app'):
            raise ValueError('UNVERIFIED_CONTAINER_CREDENTIALS')
    return True


# Fixed Python program, sent by the trusted host as a literal argv element;
# all model inputs travel as JSON via stdin. Inside-container command output
# is bounded before it ever reaches Harbor/Docker or the model.
_CONTAINER_PROGRAM=r'''
import base64,json,os,pathlib,selectors,signal,stat,subprocess,sys,tempfile,time
DENY={'tests','test','verifier','solution','solutions','oracle','secrets','secret','credentials','auth.json','docker.sock','host','proc','sys','dev','root','.codex','.ssh','.env'}
def safe(rel):
    if rel=='.':return True
    return isinstance(rel,str) and len(rel)<=1024 and all(x and x not in ('.','..') and not x.startswith('.') and x.lower() not in DENY and all(c.isascii() and (c.isalnum() or c in '_.-') for c in x) for x in rel.split('/'))
def directory(root,rel):
    if not safe(rel):raise ValueError('unsafe path')
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        if rel!='.':
            for seg in rel.split('/'):
                new=os.open(seg,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                os.close(fd);fd=new
        return fd
    except BaseException:
        os.close(fd);raise
def encoded(stdout,stderr):
    return json.dumps({'stdout':stdout,'stderr':stderr},sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def result(stdout='',stderr='',code=0,terminated=True):
    if len(encoded(stdout,stderr))>limit:return {'stdout':None,'stderr':None,'return_code':None,'termination_verified':False}
    return {'stdout':stdout,'stderr':stderr,'return_code':code,'termination_verified':terminated}
def run():
    verb=argv[0]
    path=argv[1]
    if verb in ('list','read','write','mkdir'):
        rel=path if cwd=='.' else cwd if path=='.' else cwd+'/'+path
        if not safe(rel):raise ValueError('unsafe path')
        if verb=='list':
            fd=directory(root,rel)
            try:
                items=[]
                # bounded directory listing, no hidden/forbidden entries
                for item in os.listdir(fd):
                    if safe(item):
                        items.append(item)
                        if len(items)>512:return result(stderr='directory listing limit',code=2)
                return result(stdout='\n'.join(sorted(items)))
            finally:os.close(fd)
        parent,name=os.path.split(rel);fd=directory(root,parent or '.')
        try:
            if verb=='read':
                f=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                try:
                    if not stat.S_ISREG(os.fstat(f).st_mode):raise ValueError('not a regular file')
                    with os.fdopen(f,'rb',closefd=False) as stream:data=stream.read(limit+1)
                    if len(data)>limit:return result(stderr='file read limit',code=2)
                    try:text=data.decode('utf-8')
                    except UnicodeError:return result(stderr='file is not UTF-8',code=2)
                    if len(encoded(text,''))>limit:return result(stderr='file read limit',code=2)
                    return result(stdout=text)
                finally:os.close(f)
            if verb=='mkdir':
                os.mkdir(name,mode=0o700,dir_fd=fd)
                return result()
            if verb=='write':
                data=b'' if argv[2]=='-' else base64.b64decode(argv[2],validate=True)
                if len(data)>32768:raise ValueError('write limit')
                try:info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                except FileNotFoundError:info=None
                if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1):
                    raise ValueError('file type denied')
                temp='.blusil-write-'+os.urandom(12).hex()
                out=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
                try:
                    try:
                        with os.fdopen(out,'wb',closefd=False) as stream:
                            stream.write(data);stream.flush();os.fsync(out)
                        if info is not None:os.fchmod(out,stat.S_IMODE(info.st_mode)&0o777)
                    finally:os.close(out)
                    os.replace(temp,name,src_dir_fd=fd,dst_dir_fd=fd)
                finally:
                    try:os.unlink(temp,dir_fd=fd)
                    except FileNotFoundError:pass
                return result()
        finally:os.close(fd)
    if verb!='run':raise ValueError('unknown tool')
    wd=directory(root,cwd)
    child=None
    stdout=bytearray();stderr=bytearray();clean=False
    end=time.monotonic()+max(0.05,timeout-.25)
    try:
        # Linux /proc/self/fd anchors cwd to the checked directory descriptor.
        actual_cwd='/proc/self/fd/'+str(wd) if os.path.isdir('/proc/self/fd') else os.path.join(root,cwd)
        child=subprocess.Popen(argv[1:],cwd=actual_cwd,env={'PATH':'/usr/bin:/bin:/usr/local/bin','HOME':'/tmp','LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'},
                     stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        with selectors.DefaultSelector() as sel:
            sel.register(child.stdout,selectors.EVENT_READ,stdout);sel.register(child.stderr,selectors.EVENT_READ,stderr)
            while sel.get_map():
                remaining=end-time.monotonic()
                if remaining<=0:raise TimeoutError()
                for key,_ in sel.select(min(remaining,.1)):
                    chunk=os.read(key.fd,4096)
                    if not chunk:sel.unregister(key.fileobj);continue
                    key.data.extend(chunk)
                    if len(stdout)+len(stderr)>limit:raise ValueError('command output limit')
        # Wait without reaping so group signal cannot target reused PID.
        if not hasattr(os,'waitid'):raise ValueError('non-reaping wait unavailable')
        while os.waitid(os.P_PID,child.pid,os.WEXITED|os.WNOWAIT|os.WNOHANG) is None:
            if time.monotonic()>=end:raise TimeoutError()
            time.sleep(.005)
        clean=True
    except BaseException:
        clean=False
    finally:
        os.close(wd)
        if child is not None:
            try:
                os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            except OSError:clean=False
            try:
                rc=child.wait(timeout=max(.05,min(.2,end-time.monotonic()+.2)))
                until=time.monotonic()+.1
                while True:
                    try:os.killpg(child.pid,0)
                    except ProcessLookupError:break
                    except OSError:clean=False;break
                    if time.monotonic()>=until:clean=False;break
                    time.sleep(.005)
            except BaseException:clean=False;rc=None
            finally:
                for stream in (child.stdout,child.stderr):
                    if stream is not None:stream.close()
        else:rc=None
    if not clean or type(rc) is not int or not 0<=rc<=255:
        return {'stdout':None,'stderr':None,'return_code':None,'termination_verified':False}
    return result(stdout.decode('utf-8','replace'),stderr.decode('utf-8','replace'),rc)
try:
    packet=json.loads(sys.stdin.buffer.read(100000))
    root,cwd,argv,limit,timeout=(packet[k] for k in ('root','cwd','argv','limit','timeout'))
    answer=run()
except (ValueError,TypeError,KeyError,OSError,UnicodeError):
    answer=result(stderr='container operation denied or unavailable',code=2) if 'limit' in globals() else {'stdout':None,'stderr':None,'return_code':None,'termination_verified':False}
print(json.dumps(answer,ensure_ascii=False,separators=(',',':')))
'''

# A synthetic fixture runs the fixed helper only with trusted test inputs.
async def _bounded_host(argv,payload,timeout_ms,limit,*,env):
    proc=await asyncio.create_subprocess_exec(*argv,stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,start_new_session=True,env=env)
    total=0
    async def read(stream):
        nonlocal total
        out=bytearray()
        while chunk:=await stream.read(8192):
            total+=len(chunk)
            if total>limit:raise ValueError('DOCKER_OUTPUT_LIMIT')
            out.extend(chunk)
        return bytes(out)
    async def write():
        if payload is not None:
            proc.stdin.write(payload);await proc.stdin.drain();proc.stdin.close()
    jobs=[asyncio.create_task(read(proc.stdout)),asyncio.create_task(read(proc.stderr)),
          asyncio.create_task(write()),asyncio.create_task(proc.wait())]
    try:
        out,err,_,rc=await asyncio.wait_for(asyncio.gather(*jobs),timeout_ms/1000)
        return rc,out,err
    except BaseException:
        for job in jobs:job.cancel()
        if proc.returncode is None:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        try:await asyncio.wait_for(proc.wait(),.5)
        except (TimeoutError,ProcessLookupError):pass
        await asyncio.gather(*jobs,return_exceptions=True)
        raise


async def _fixture_program(payload,timeout_ms):
    if json.loads(payload).get("argv",[None])[0] not in ("list","read","write","mkdir"):
        raise ValueError("SYNTHETIC_HOST_EXECUTION_DENIED")
    rc,out,err=await _bounded_host([sys.executable,'-I','-S','-c',_CONTAINER_PROGRAM],payload,timeout_ms,_MAX_WIRE,env={'PATH':'/usr/bin:/bin'})
    if rc!=0 or err:raise ValueError('SYNTHETIC_WRAPPER_FAILED')
    return json.loads(out)


class DockerTransport:
    """Trusted Docker CLI argv transport; never use model-supplied container ID."""
    def __init__(self,container_id,scope,*,expected_image,trusted_linux_vm=False):
        if trusted_linux_vm is not True or not sys.platform.startswith('linux') or not _HEX.fullmatch(container_id):
            raise ValueError('ISOLATED_LINUX_DOCKER_REQUIRED')
        if type(expected_image) is not str or not _IMAGE_REF.fullmatch(expected_image):raise ValueError("UNPINNED_TASK_IMAGE")
        self.container_id=container_id
        self.scope=scope
        self.expected_image=expected_image
        self.image_id=None
        path=Path('/usr/bin/docker')
        info=path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o022 or info.st_uid!=0:
            raise ValueError('UNTRUSTED_DOCKER_EXECUTABLE')
        self.docker=str(path)
        self.env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','DOCKER_HOST':'unix:///var/run/docker.sock'}

    async def _call(self,args,payload=None,timeout_ms=5000,limit=_MAX_WIRE):
        rc,out,err=await _bounded_host([self.docker,*args],payload,timeout_ms,limit,env=self.env)
        if rc!=0 or err:raise ValueError('DOCKER_CONTROL_UNVERIFIED')
        return out

    async def verify(self):
        raw=await self._call(['inspect','--type','container',self.container_id],limit=1024*1024)
        value=json.loads(raw)
        if type(value) is not list or len(value)!=1:raise ValueError('DOCKER_INSPECTION_MISMATCH')
        # Check isolation before addressing the inspected immutable image ID.
        validate_docker_inspection(value[0],self.container_id)
        image_id=value[0].get('Image')
        if type(image_id) is not str or not _IMAGE_ID.fullmatch(image_id):raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
        image_raw=await self._call(['image','inspect',image_id],limit=1024*1024)
        image=json.loads(image_raw)
        if type(image) is not list or len(image)!=1:raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
        validate_docker_inspection(value[0],self.container_id,expected_image=self.expected_image,image_inspection=image[0])
        if self.image_id is not None and self.image_id!=image_id:raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
        self.image_id=image_id
        # A fixed trusted probe detects known hidden verifier/credential mount
        # paths; no file contents are read. This is not an image-wide oracle.
        forbidden=('/tests','/solution','/solutions','/verifier','/root/.codex','/root/.ssh',
                   '/run/secrets','/var/run/docker.sock','/run/docker.sock','/run/containerd/containerd.sock',
                   '/run/podman/podman.sock')
        forbidden+=tuple(self.scope.workspace_root+'/'+p for p in ('tests','solution','solutions','verifier','oracle',
                           '.codex','.ssh','.env','secrets','credentials'))
        probe="import os,sys; paths="+repr(forbidden)+";sys.exit(1 if any(os.path.lexists(p) for p in paths) else 0)"
        await self._call(['exec',self.container_id,self.scope.python_executable,'-I','-S','-c',probe])
        return True

    async def namespace(self):
        script="import os;print(os.readlink('/proc/self/ns/pid'))"
        return (await self._call(['exec',self.container_id,self.scope.python_executable,'-I','-S','-c',script])).decode().strip()

    async def _pids(self,timeout_ms):
        raw=await self._call(['top',self.container_id,'-eo','pid'],timeout_ms=timeout_ms)
        lines=raw.decode().splitlines()
        if not lines or lines[0].strip()!='PID' or any(not line.strip().isdigit() for line in lines[1:]):
            raise ValueError('CONTAINER_PROCESS_INVENTORY_UNVERIFIED')
        return set(int(line.strip()) for line in lines[1:])

    async def run(self,payload,timeout_ms):
        deadline=time.monotonic()+timeout_ms/1000
        def remaining():
            value=int((deadline-time.monotonic())*1000)
            if value<1:raise TimeoutError('container deadline')
            return value
        prior=await self._pids(remaining())
        raw=await self._call(['exec','-i',self.container_id,self.scope.python_executable,'-I','-S','-c',_CONTAINER_PROGRAM],payload,remaining())
        value=json.loads(raw)
        # Detect surviving escaped process groups via Docker's container-wide
        # process inventory. A mismatching image service also fails closed.
        if await self._pids(remaining())!=prior:
            raise ValueError('CONTAINER_TERMINATION_UNVERIFIED')
        return value


class HarborWorker:
    """One isolated, bounded task broker. Grants come only from host operator."""
    def __init__(self,spec,scope,transport,proof,*,journal_path,deadline_ns,max_calls,max_output_bytes,_live_token=None):
        self.spec=spec;self.scope=scope;self.transport=transport
        self.container_isolation_observed=_live_token is _LIVE_BIND
        # Docker controls were observed, not a complete OS-isolation proof.
        self.os_sandbox_verified=False
        # Metadata-only proof does not create actual authority. Synthetic
        # construction is explicit and never reports real sandbox proof.
        self.envelope=TaskEnvelope(spec.task_id,spec.revision,spec.instruction_sha256,
                    _bound_scope(spec,scope,transport),
                    transport.container_id,proof.proof_sha256,deadline_ns,max_calls,max_output_bytes)
        self.policy=TerminalPolicy(self.envelope,proof,journal_path=journal_path)
        self._lock=asyncio.Lock()
        self._closed=False

    @classmethod
    def synthetic_for_test(cls,spec,scope,transport,**kw):
        proof=_proof(spec,scope,transport)
        return cls(spec,scope,transport,proof,**kw)

    @property
    def task_sha256(self):return self.envelope.task_sha256

    @property
    def instruction_sha256(self):return self.envelope.instruction_sha256

    async def propose(self,*,argv,cwd,timeout_ms,output_limit):
        if self._closed or self.policy.status()['state']!='READY':
            raise ValueError('TERMINAL_SESSION_FENCED')
        self.scope.check(argv,cwd)
        status=self.policy.status()
        intent=CommandIntent(self.envelope.task_sha256,status['calls']+1,tuple(argv),cwd,timeout_ms,output_limit)
        intent.validate()
        if not 250<=timeout_ms or output_limit<64:
            raise ValueError('TERMINAL_BUDGET_TOO_SMALL')
        return intent

    async def execute(self,intent,grant):
        async with self._lock:
            if self._closed or self.policy.status()['state']!='READY':raise ValueError('TERMINAL_SESSION_FENCED')
            self.scope.check(intent.argv,intent.cwd)
            try:
                if await self.transport.verify() is not True:raise ValueError("RUNNER_PROOF_CHANGED")
            except (ValueError,OSError,RuntimeError,TimeoutError):
                self._closed=True
                raise ValueError("RUNNER_PROOF_CHANGED") from None
            self.policy.consume(intent,grant)
            stdout=stderr=None
            result=None
            end=time.monotonic()+intent.timeout_ms/1000
            try:
                payload=canonical({'root':self.scope.workspace_root,'cwd':intent.cwd,'argv':list(intent.argv),
                                   'limit':intent.max_output_bytes,'timeout':max(.05,intent.timeout_ms/1000-.1)})
                value=await asyncio.wait_for(self.transport.run(payload,intent.timeout_ms),intent.timeout_ms/1000)
                if (type(value) is not dict or set(value)!={'stdout','stderr','return_code','termination_verified'}
                        or value['termination_verified'] is not True or type(value['return_code']) is not int
                        or type(value['stdout']) is not str or type(value['stderr']) is not str):
                    raise ValueError('CONTAINER_RESULT_UNVERIFIED')
                stdout,stderr=value['stdout'],value['stderr']
                output=canonical({'stdout':stdout,'stderr':stderr})
                # No credential-like data is returned to models or persisted.
                from .project_sol import _scan
                _scan(stdout);_scan(stderr)
                if len(output)>intent.max_output_bytes or time.monotonic()>end:
                    raise ValueError('COMMAND_RESULT_LIMIT')
                result=self.policy.settle(intent,confirmed=True,exit_code=value['return_code'],
                                          output=output,termination_verified=True)
            except asyncio.CancelledError:
                self._closed=True
                self.policy.settle(intent,confirmed=False,exit_code=None,output=None,termination_verified=False)
                raise
            except (ValueError,OSError,TypeError,KeyError,TimeoutError,RuntimeError):
                self._closed=True
                result=self.policy.settle(intent,confirmed=False,exit_code=None,output=None,termination_verified=False)
            if result.status!='COMPLETED':
                self._closed=True;stdout=stderr=None
            body={'status':result.status,'intent_sha256':result.intent_sha256,'task_sha256':self.envelope.task_sha256,
                  'return_code':result.exit_code,'stdout':stdout,'stderr':stderr,'termination_verified':result.termination_verified,
                  'output_sha256':result.output_sha256,'output_bytes':result.output_bytes,'task_verified':False}
            return body|{'receipt_sha256':digest(canonical(body))}

    async def close(self):
        self._closed=True


def _bound_scope(spec,scope,transport):
    return digest(canonical({'scope':scope.scope_sha256,'config_sha256':spec.config_sha256,
                             'pinned_image':spec.pinned_image,'resolved_image_id':getattr(transport,'image_id',None)}))


def _proof(spec,scope,transport):
    return RunnerProof.create(task_id=spec.task_id,revision=spec.revision,instruction_sha256=spec.instruction_sha256,
          container_id=transport.container_id,scope_sha256=_bound_scope(spec,scope,transport),
          network_blocked=True,host_mounts_blocked=True,host_credentials_blocked=True,verifier_separate=True)


async def bind_harbor(environment,*,spec,scope,container_id,journal_path,deadline_ns,max_calls,max_output_bytes,
                      trusted_linux_vm=False):
    """Live entry: require actual pinned Harbor DockerEnvironment and identity.

    The caller supplies trusted public metadata and a container ID from Harbor
    orchestration, never from model text. Confirm exact environment PID
    namespace against independently addressed Docker ID before any inference.
    """
    from importlib.metadata import version
    from harbor.environments.docker.docker import DockerEnvironment
    if type(environment) is not DockerEnvironment or version('harbor')!='0.32.0':
        raise ValueError('HARBOR_BACKEND_VERSION_UNVERIFIED')
    if not isinstance(spec,TaskSpec) or not isinstance(scope,CommandScope):
        raise ValueError('TYPED_HARBOR_SCOPE_REQUIRED')
    spec.validate_live()
    scope.validate()
    transport=DockerTransport(container_id,scope,expected_image=spec.pinned_image,trusted_linux_vm=trusted_linux_vm)
    await transport.verify()
    import shlex
    script="import os;print(os.readlink('/proc/self/ns/pid'))"
    observed=await environment.exec(shlex.join([scope.python_executable,'-I','-S','-c',script]),timeout_sec=5)
    actual=await transport.namespace()
    if (observed.return_code!=0 or observed.stderr or not re.fullmatch(r'pid:\[\d+\]',actual)
            or str(observed.stdout).strip()!=actual):
        raise ValueError('HARBOR_CONTAINER_IDENTITY_MISMATCH')
    return HarborWorker(spec,scope,transport,_proof(spec,scope,transport),journal_path=journal_path,
                        deadline_ns=deadline_ns,max_calls=max_calls,max_output_bytes=max_output_bytes,_live_token=_LIVE_BIND)


async def run_trial(instruction,*,broker,provider,approve,limits):
    """Trusted Harbor controller entry; not a verifier and never auto-approves."""
    if not isinstance(broker,HarborWorker) or digest(instruction.encode())!=broker.spec.instruction_sha256:
        raise ValueError('HARBOR_TASK_INSTRUCTION_MISMATCH')
    from .benchmark_model_loop import run
    try:
        return await run(instruction,task_sha256=broker.envelope.task_sha256,provider=provider,
                         broker=broker,approve=approve,limits=limits)
    finally:
        await broker.close()
