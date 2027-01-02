"""Opt-in generic public-test Docker policy. Official Harbor policy unchanged.

The operator provisions root-owned, non-writable public tests and explicit
nonroot-owned writable sibling directories in both worker and verifier images.
The worker cannot change the approved test tree through normal Linux DAC;
pre/post runtime inventory checks and Docker controls are additional evidence,
not an assertion of complete OS confinement or vulnerability resistance.
Public mode requires writable sibling *directories*, no root-level source
files or arbitrary file write prefixes. Immutable tests are not evidence that
the tests themselves establish the semantic correctness of a solution.
"""
import copy
import json
import re
import time
from .harbor_worker import DockerTransport,validate_docker_inspection,_IMAGE_ID,_CONTAINER_PROGRAM
from .real_document import canonical,digest

_SEG=re.compile(r'[a-zA-Z0-9_.-]{1,100}\Z')
_SHA=re.compile(r'[a-f0-9]{64}\Z')
_MODES={0o644,0o755}

def _path(p):return type(p) is str and p!='.' and 0<len(p)<=1024 and all(_SEG.fullmatch(x) and not x.startswith('.') for x in p.split('/'))
def _inside(p,roots):return any(p==r or p.startswith(r+'/') for r in roots)

def validate_public_scope(cfg,files,write_prefixes):
    if (type(cfg) is not dict or set(cfg)!={'roots','files','worker_uid','worker_gid'} or type(cfg['roots']) is not list
        or not cfg['roots'] or len(set(cfg['roots']))!=len(cfg['roots']) or any(r not in ('test','tests') for r in cfg['roots'])
        or any(type(cfg[k]) is not int or not 1<=cfg[k]<=65534 for k in ('worker_uid','worker_gid'))
        or type(cfg['files']) is not list or not cfg['files'] or len(cfg['files'])>512
        or not write_prefixes or any(not _path(p) or _inside(p,cfg['roots']) or _inside(cfg['roots'][0],[p]) for p in write_prefixes)):
        raise ValueError('PROJECT_PUBLIC_TEST_SCOPE')
    roots=cfg['roots']
    if any(_inside(r,write_prefixes) for r in roots):raise ValueError('PROJECT_PUBLIC_TEST_WRITE_SCOPE')
    expected=[]
    for f in files:
        if _inside(f['path'],roots):
            if f['path'] in roots or f['mode'] not in _MODES:raise ValueError('PROJECT_PUBLIC_TEST_MODE')
            expected.append(dict(f)|{'uid':0,'gid':0})
        elif any(x in ('test','tests') for x in f['path'].split('/')) or not _inside(f['path'],write_prefixes):raise ValueError('PROJECT_PUBLIC_TEST_SIBLING_SCOPE')
    if sorted(expected,key=lambda f:f['path'])!=cfg['files'] or set(r for r in roots if any(f['path'].startswith(r+'/') for f in expected))!=set(roots):
        raise ValueError('PROJECT_PUBLIC_TEST_INVENTORY')
    return cfg

def inspect_public_controls(value,cfg):
    c=value.get('Config',{});h=value.get('HostConfig',{})
    if c.get('User')!=f"{cfg['worker_uid']}:{cfg['worker_gid']}" or h.get('CapDrop')!=['ALL'] or h.get('SecurityOpt') not in (['no-new-privileges'],['no-new-privileges=true']):
        raise ValueError('PROJECT_PUBLIC_TEST_RUNTIME_CONTROLS')
    # Reuse unchanged official common checks. Only the exact positive NNP
    # setting is normalized here; no other security option is accepted.
    clean=copy.deepcopy(value);clean['HostConfig']['SecurityOpt']=[]
    return clean

def check_artifact_public(cfg,files):
    actual=[]
    for path,(b,mode) in files.items():
        if _inside(path,cfg['roots']):actual.append({'path':path,'sha256':digest(b),'bytes':len(b),'mode':mode,'uid':0,'gid':0})
    if sorted(actual,key=lambda f:f['path'])!=cfg['files']:raise ValueError('PROJECT_PUBLIC_TEST_ARTIFACT_CHANGED')

# Identical fixed official program with only the two literal *public* names
# removed from its path denylist. All host scope checks below remain strict.
_marker="DENY={'tests','test',"
if _CONTAINER_PROGRAM.count(_marker)!=1:raise RuntimeError('PROJECT_PUBLIC_TEST_WRAPPER_DRIFT')
PUBLIC_PROGRAM=_CONTAINER_PROGRAM.replace(_marker,'DENY={',1)

# Shared fixed probe fragment; tested independently with local inert files.
OWNERSHIP_PROBE=r'''
def check_nonpublic(rootfd,roots,write,uid,gid):
 def inside(path,prefixes):return any(path==r or path.startswith(r+'/') for r in prefixes)
 for d,dirs,files,fd in os.fwalk('.',dir_fd=rootfd,follow_symlinks=False,onerror=lambda e:(_ for _ in ()).throw(e)):
  rel=os.path.normpath(d)
  if rel=='.':dirs[:]=[name for name in dirs if name not in roots]
  elif not inside(rel,write) and not any(x.startswith(rel+'/') for x in write):raise SystemExit(2)
  for name in dirs+files:
   if name.startswith('.') or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',name):raise SystemExit(2)
   st=os.stat(name,dir_fd=fd,follow_symlinks=False);child=os.path.normpath(os.path.join(rel,name))
   if stat.S_ISLNK(st.st_mode):raise SystemExit(2)
   if name in files:
    if not inside(child,write) or not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_uid!=uid or st.st_gid!=gid or stat.S_IMODE(st.st_mode) not in (0o600,0o644,0o700,0o755):raise SystemExit(2)
   elif inside(child,write):
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=uid or st.st_gid!=gid or stat.S_IMODE(st.st_mode)&0o7022:raise SystemExit(2)
   elif not stat.S_ISDIR(st.st_mode) or st.st_uid!=0 or st.st_gid!=0 or stat.S_IMODE(st.st_mode)&0o7022:raise SystemExit(2)
'''
# Fixed trusted probe receives only already-approved manifest metadata. No
# filesystem content leaves container; it returns a single status bit.
PROBE=r'''
import json,os,stat,sys,hashlib,re
''' + OWNERSHIP_PROBE + r'''
p=json.loads(sys.stdin.buffer.read(300000));root=p['root'];cfg=p['public'];uid=cfg['worker_uid'];gid=cfg['worker_gid']
if os.getuid()!=uid or os.geteuid()!=uid or os.getgid()!=gid or os.getegid()!=gid or any(g!=gid for g in os.getgroups()):raise SystemExit(2)
status={line.split(':',1)[0]:line.split(':',1)[1].strip() for line in open('/proc/self/status') if ':' in line}
if status.get('NoNewPrivs')!='1' or any(int(status.get(k,'1'),16)!=0 for k in ('CapEff','CapPrm','CapInh','CapAmb','CapBnd')):raise SystemExit(2)
if any(int(x)!=uid for x in status.get('Uid','0').split()) or any(int(x)!=gid for x in status.get('Gid','0').split()):raise SystemExit(2)
if not os.path.isabs(root) or os.path.realpath(root)!=root:raise SystemExit(2)
forbidden=('/tests','/solution','/solutions','/verifier','/root/.codex','/root/.ssh','/run/secrets','/var/run/docker.sock','/run/docker.sock','/run/containerd/containerd.sock','/run/podman/podman.sock')
forbidden+=tuple(root+'/'+x for x in ('test','tests','solution','solutions','verifier','oracle','.codex','.ssh','.env','secrets','credentials') if x not in cfg['roots'])
if any(os.path.lexists(x) for x in forbidden):raise SystemExit(2)
def locked(fd):
 s=os.fstat(fd)
 return stat.S_ISDIR(s.st_mode) and s.st_uid==0 and s.st_gid==0 and not (stat.S_IMODE(s.st_mode)&0o7022)
def descend(fd,path):
 for part in path.split('/'):
  if not part or part.startswith('.') or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',part):raise SystemExit(2)
  child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=child
 return fd
rootfd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 if not locked(rootfd) or os.access('/',os.W_OK,effective_ids=True) or not os.access('/',os.X_OK,effective_ids=True):raise SystemExit(2)
 prefix=''
 for part in root.split('/')[1:]:
  child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=rootfd);os.close(rootfd);rootfd=child
  prefix+='/'+part
  if not locked(rootfd) or os.access(prefix,os.W_OK,effective_ids=True) or not os.access(prefix,os.X_OK,effective_ids=True):raise SystemExit(2)
 expected={x['path']:x for x in cfg['files']};actual={};dirs_seen=set();dirs_expected=set()
 for rel in expected:
  parent=os.path.dirname(rel)
  while parent:dirs_expected.add(parent);parent=os.path.dirname(parent)
 for name in cfg['roots']:
  testfd=descend(os.dup(rootfd),name)
  try:
   if not locked(testfd):raise SystemExit(2)
   for d,dirs,files,fd in os.fwalk('.',dir_fd=testfd,follow_symlinks=False,onerror=lambda e:(_ for _ in ()).throw(e)):
    parent=os.path.normpath(os.path.join(name,d));dirs_seen.add(parent)
    if not locked(fd) or os.access(root+'/'+parent,os.W_OK,effective_ids=True):raise SystemExit(2)
    for item in dirs+files:
     if not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',item) or item.startswith('.') or stat.S_ISLNK(os.stat(item,dir_fd=fd,follow_symlinks=False).st_mode):raise SystemExit(2)
    for item in files:
     rel=parent+'/'+item
     if rel not in expected:raise SystemExit(2)
     f=os.open(item,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
     try:
      s=os.fstat(f);x=expected[rel]
      if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0 or s.st_gid!=0 or stat.S_IMODE(s.st_mode)!=x['mode'] or s.st_size!=x['bytes'] or os.access(root+'/'+rel,os.W_OK,effective_ids=True):raise SystemExit(2)
      with os.fdopen(f,'rb',closefd=False) as stream:b=stream.read(s.st_size+1)
      after=os.fstat(f)
      if (s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns)!=(after.st_mode,after.st_size,after.st_mtime_ns,after.st_ctime_ns) or len(b)!=s.st_size or hashlib.sha256(b).hexdigest()!=x['sha256']:raise SystemExit(2)
      actual[rel]=True
     finally:os.close(f)
  finally:os.close(testfd)
 if set(actual)!=set(expected) or dirs_seen!=dirs_expected:raise SystemExit(2)
 for rel in p['write']:
  f=descend(os.dup(rootfd),rel)
  try:
   s=os.fstat(f)
   if s.st_uid!=uid or s.st_gid!=gid or stat.S_IMODE(s.st_mode)&0o7022 or not os.access(root+'/'+rel,os.W_OK|os.X_OK,effective_ids=True):raise SystemExit(2)
  finally:os.close(f)
 check_nonpublic(rootfd,cfg['roots'],p['write'],uid,gid)
finally:os.close(rootfd)
'''

class PublicTestsDockerTransport(DockerTransport):
    """Only generic manifest-authorized public test workspaces."""
    def __init__(self,*a,public,write_prefixes,**kw):
        super().__init__(*a,**kw);self.public=public;self.write_prefixes=tuple(write_prefixes)
    async def verify(self):
        raw=await self._call(['inspect','--type','container',self.container_id],limit=1024*1024)
        value=json.loads(raw)
        if type(value) is not list or len(value)!=1:raise ValueError('DOCKER_INSPECTION_MISMATCH')
        sanitized=inspect_public_controls(value[0],self.public)
        validate_docker_inspection(sanitized,self.container_id)
        image_id=value[0].get('Image')
        if type(image_id) is not str or not _IMAGE_ID.fullmatch(image_id):raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
        raw_image=await self._call(['image','inspect',image_id],limit=1024*1024);images=json.loads(raw_image)
        if type(images) is not list or len(images)!=1:raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
        validate_docker_inspection(sanitized,self.container_id,expected_image=self.expected_image,image_inspection=images[0])
        if self.image_id is not None and self.image_id!=image_id:raise ValueError('TASK_IMAGE_IDENTITY_MISMATCH')
        self.image_id=image_id
        payload=canonical({'root':self.scope.workspace_root,'public':self.public,'write':self.write_prefixes})
        await self._call(['exec','-i',self.container_id,self.scope.python_executable,'-I','-S','-c',PROBE],payload,15000,4096)
        return True
    async def run(self,payload,timeout_ms):
        deadline=time.monotonic()+timeout_ms/1000
        def remaining():
            value=int((deadline-time.monotonic())*1000)
            if value<1:raise TimeoutError('project public test deadline')
            return value
        packet=json.loads(payload);argv=packet['argv'];cwd=packet['cwd']
        if argv[0] in ('read','list','write','mkdir'):
            rel=argv[1] if cwd=='.' else cwd+'/'+argv[1]
            if any(x in ('test','tests') for x in rel.split('/')) and not _inside(rel,self.public['roots']):raise ValueError('PROJECT_PUBLIC_TEST_READ_SCOPE')
            if argv[0] in ('write','mkdir') and (_inside(rel,self.public['roots']) or not _inside(rel,self.write_prefixes)):raise ValueError('PROJECT_PUBLIC_TEST_WRITE_SCOPE')
        if packet['root']!=self.scope.workspace_root:raise ValueError('PROJECT_PUBLIC_TEST_ROOT')
        await self.verify();prior=await self._pids(remaining())
        raw=await self._call(['exec','-i',self.container_id,self.scope.python_executable,'-I','-S','-c',PUBLIC_PROGRAM],payload,remaining())
        value=json.loads(raw)
        if await self._pids(remaining())!=prior:raise ValueError('CONTAINER_TERMINATION_UNVERIFIED')
        await self.verify();remaining()
        return value

# Independent verifier has the same protected public tests plus pre-created
# writable sibling directories. Import only non-test files into those dirs.
IMPORT_PUBLIC=r'''
import os,sys,json,base64,re
p=json.loads(sys.stdin.buffer.read(24000000));root=p['root'];items=p['items'];prefixes=p['write'];tests=p['tests'];modes={0o600,0o644,0o700,0o755}
def inside(path,roots):return any(path==r or path.startswith(r+'/') for r in roots)
if not os.path.isabs(root) or os.path.realpath(root)!=root:raise SystemExit(2)
rootfd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in root.split('/')[1:]:
  child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=rootfd);os.close(rootfd);rootfd=child
 total=0
 if not isinstance(items,dict) or len(items)>512:raise SystemExit(2)
 for rel,value in items.items():
  if not rel or rel.startswith('/') or inside(rel,tests) or not inside(rel,prefixes) or any(not x or x.startswith('.') or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',x) for x in rel.split('/')):raise SystemExit(2)
  if not isinstance(value,dict) or set(value)!={'data','mode'} or type(value['mode']) is not int or value['mode'] not in modes:raise SystemExit(2)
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
