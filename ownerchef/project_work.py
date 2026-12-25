"""Approval-bound multi-file copy workflow and separate trusted unittest run.

The original worktree is never written. The model cannot supply a command or
choose a destination. Test execution is explicit and NOT an OS sandbox.
"""
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import subprocess
import sys
import tempfile
import time

from . import file_tools, project_cake as cake
from .real_document import canonical, digest
from .approval_gate import APPROVAL_TTL

SCHEMA="""
CREATE TABLE IF NOT EXISTS project_jobs (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, seal TEXT NOT NULL,
 approval TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL,
 receipt TEXT, test_approval TEXT, test_expires REAL, test_receipt TEXT, reason TEXT
);
"""
MAX_EDITS=4
TEST_COMMAND=('-B','-s','-m','unittest','discover','-s','tests','-v')

def _json(x):
    return canonical(x).decode('utf-8')

def _row(db,job):
    row=db.execute('SELECT * FROM project_jobs WHERE id=?',(job,)).fetchone()
    if row is None:
        raise ValueError('unknown project job')
    return row

def _token():
    return secrets.token_hex(32)

def _valid(token,expected):
    return isinstance(token,str) and isinstance(expected,str) and hmac.compare_digest(token,expected)

def _plan(row):
    plan=json.loads(row['plan'])
    if digest(canonical(plan))!=row['seal']:
        raise ValueError('PLAN_MISMATCH')
    return plan

def _block(db,job,reason):
    with db:
        db.execute("UPDATE project_jobs SET status='BLOCKED',reason=? WHERE id=?",(reason,job))
    return _view(_row(db,job))

def _view(row):
    plan=_plan(row)
    return {'id':row['id'],'status':row['status'],'reason':row['reason'],'plan':plan,'plan_sha256':row['seal'],
            'approval':row['approval'] if row['status']=='WAITING_APPROVAL' else None,
            'receipt':json.loads(row['receipt']) if row['receipt'] else None,
            'test_approval':row['test_approval'] if row['status']=='VERIFIED_COPY' else None,
            'test_receipt':json.loads(row['test_receipt']) if row['test_receipt'] else None,
            'execution_authority':False,'os_sandbox_verified':False,
            'test_warning':'Only explicitly trusted project code may run; no OS isolation.'}

def create(db,root,output,paths,request,*,infer=None,snapshot=None):
    from .agent_runtime import infer_local,parse_selection,_valid_request
    _valid_request(request)
    p=cake.load_project(root)
    if snapshot is not None and snapshot != p.snapshot_sha256:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    output=Path(output).expanduser().resolve(strict=True)
    if not output.is_dir() or output==p.root or p.root in output.parents:
        raise ValueError('select existing output directory outside source project')
    if not 1<=len(paths)<=MAX_EDITS or len(set(paths))!=len(paths) or any(x not in p.files for x in paths):
        raise ValueError('invalid explicitly selected write scope')
    tool={'name':'project.replace','description':'Propose exact unique replacement within one selected file; no execution.',
          'input_schema':{'type':'object','properties':{k:{'type':'string'} for k in ('path','before','after')},'required':['path','before','after'],'additionalProperties':False}}
    packet={'request':request,'tools':[tool],'project_edit_scope':[],'source_trust':'untrusted_project'}
    tokens=cake._tokens(request)
    for path in paths:
        lines=p.files[path].decode('utf-8').splitlines()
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
    if len(canonical(packet))>8000:
        raise ValueError('project edit input budget exceeded')
    selected=parse_selection((infer or infer_local)(canonical(packet)))
    if cake.load_project(p.root).snapshot_sha256!=p.snapshot_sha256:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    if 'clarify' in selected:
        return {'status':'CLARIFY','question':selected['clarify'],'execution_authority':False}
    changes=[]
    used=set()
    for call in selected['calls']:
        args=call['arguments']
        if (call['tool']!='project.replace' or args.keys()!={'path','before','after'} or
            any(not isinstance(v,str) or len(v.encode('utf-8'))>4096 for v in args.values())):
            raise ValueError('invalid project edit arguments')
        path=args['path']
        if path not in paths or path in used:
            raise ValueError('PROJECT_SCOPE_DENIED')
        used.add(path)
        original=p.files[path]
        target,syntax=file_tools.expected(original,args,Path(path).suffix.lower())
        changes.append(args|{'source_sha256':digest(original),'output_sha256':digest(target),'syntax':syntax})
    if not 1<=len(changes)<=MAX_EDITS:
        raise ValueError('project edit limit exceeded')
    plan={'schema':'project-copy/v1','root':str(p.root),'output':str(output),'snapshot_sha256':p.snapshot_sha256,
          'coverage':p.coverage,'write_scope':sorted(paths),'changes':changes,'request':request,
          'model_input_bytes':len(canonical(packet)),'test_command':[sys.executable,*TEST_COMMAND],
          'test_scope':'copied indexed files only; omitted assets are not available'}
    job='project-'+secrets.token_hex(12)
    with db:
        db.execute('INSERT INTO project_jobs(id,plan,seal,approval,expires,status) VALUES(?,?,?,?,?,?)',
                   (job,_json(plan),digest(canonical(plan)),_token(),time.time()+APPROVAL_TTL,'WAITING_APPROVAL'))
    return _view(_row(db,job))

def _expected(plan):
    p=cake.load_project(plan['root'])
    if p.snapshot_sha256!=plan['snapshot_sha256']:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    result=dict(p.files)
    for change in plan['changes']:
        path=change['path']
        if path not in plan['write_scope'] or digest(p.files[path])!=change['source_sha256']:
            raise ValueError('PROJECT_SCOPE_DENIED')
        candidate=file_tools.replace(p.files[path],change)
        verified,syntax=file_tools.expected(p.files[path],change,Path(path).suffix.lower())
        if candidate!=verified or digest(verified)!=change['output_sha256'] or syntax!=change['syntax']:
            raise ValueError('PROJECT_VERIFICATION_FAILED')
        result[path]=candidate
    return result

def _manifest(files):
    return {p:digest(data) for p,data in files.items()}

def _check_artifact(plan,receipt,expected):
    artifact=Path(receipt['artifact'])
    if (artifact.resolve()!=artifact or artifact.parent!=Path(plan['output']) or
        not artifact.name.startswith('blusil-project-') or not artifact.is_dir()):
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
    if set(paths)!=set(expected) or any(cake._read(artifact,p)!=expected[p] for p in paths):
        raise ValueError('ARTIFACT_MISMATCH')
    if (receipt['manifest_sha256']!=digest(canonical(_manifest(expected))) or
        receipt['changed_paths']!=[c['path'] for c in plan['changes']] or
        receipt.get('original_preserved') is not True or receipt.get('executed') is not False):
        raise ValueError('ARTIFACT_MISMATCH')
    return artifact

def status(db,job):
    row=_row(db,job)
    plan=_plan(row)
    if row['status'] in {'RUNNING','TEST_RUNNING'}:
        return _block(db,job,'UNRECEIPTED_EXECUTION')
    if row['status'] in {'VERIFIED_COPY','TESTS_PASSED','TESTS_FAILED'}:
        try:
            _check_artifact(plan,json.loads(row['receipt']),_expected(plan))
        except (ValueError,OSError,KeyError,TypeError):
            return _block(db,job,'ARTIFACT_OR_SOURCE_MISMATCH')
    return _view(row)

def run(db,job,approval):
    row=_row(db,job)
    plan=_plan(row)
    if row['status']!='WAITING_APPROVAL' or not _valid(approval,row['approval']) or time.time()>=row['expires']:
        raise ValueError('project approval missing, expired, mismatched or consumed')
    try:
        expected=_expected(plan)
        output=Path(plan['output'])
        if output.resolve()!=output or not output.is_dir():
            raise ValueError('STALE_OUTPUT')
    except (ValueError,OSError):
        return _block(db,job,'STALE_PROJECT_SNAPSHOT')
    with db:
        db.execute("UPDATE project_jobs SET status='RUNNING' WHERE id=?",(job,))
    try:
        artifact=Path(tempfile.mkdtemp(prefix='blusil-project-',dir=output))
        for path,content in expected.items():
            dest=artifact/path
            dest.parent.mkdir(parents=True,exist_ok=True)
            with dest.open('xb') as stream:
                stream.write(content)
        receipt={'artifact':str(artifact),'manifest_sha256':digest(canonical(_manifest(expected))),
                 'changed_paths':[c['path'] for c in plan['changes']],
                 'original_preserved':True,'executed':False,'scope':'indexed tracked text only'}
        _check_artifact(plan,receipt,_expected(plan))
    except (ValueError,OSError,KeyError,TypeError):
        return _block(db,job,'COPY_VERIFICATION_FAILED')
    with db:
        db.execute("UPDATE project_jobs SET status='VERIFIED_COPY',receipt=?,test_approval=?,test_expires=? WHERE id=?",
                   (_json(receipt),_token(),time.time()+APPROVAL_TTL,job))
    return status(db,job)

def _tests(artifact,command):
    env={k:os.environ[k] for k in ('PATH','LANG','TMPDIR') if k in os.environ}
    deadline=time.monotonic()+120
    log=bytearray()
    with subprocess.Popen(command,cwd=artifact,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          start_new_session=True) as child:
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout,selectors.EVENT_READ)
            try:
                while selector.get_map():
                    remaining=deadline-time.monotonic()
                    if remaining<=0:
                        raise ValueError('TEST_TIMEOUT')
                    for key,_ in selector.select(min(remaining,0.5)):
                        chunk=os.read(key.fileobj.fileno(),8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        log.extend(chunk)
                        if len(log)>65536:
                            raise ValueError('TEST_OUTPUT_LIMIT')
                code=child.wait(timeout=max(0.1,deadline-time.monotonic()))
            except (ValueError,subprocess.TimeoutExpired):
                try:
                    os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
                raise
    text=log.decode('utf-8','replace')
    counts=re.findall(r'^Ran (\d+) tests? in ',text,re.MULTILINE)
    count=int(counts[-1]) if counts else 0
    return {'returncode':code,'reported_tests':count,'output_sha256':digest(bytes(log)),
            'output_tail':bytes(log)[-4096:].decode('utf-8','replace'),'output_trust':'untrusted_test_output'}

def test_run(db,job,approval,*,trusted=False):
    row=_row(db,job)
    plan=_plan(row)
    if (trusted is not True or row['status']!='VERIFIED_COPY' or
        not _valid(approval,row['test_approval']) or time.time()>=row['test_expires']):
        raise ValueError('exact test approval and explicit trust required')
    try:
        expected=_expected(plan)
        artifact=_check_artifact(plan,json.loads(row['receipt']),expected)
        if not any(p.startswith('tests/') and Path(p).name.startswith('test') and p.endswith('.py') for p in expected):
            raise ValueError('no tracked unittest files')
        if plan['test_command']!=[sys.executable,*TEST_COMMAND]:
            raise ValueError('test interpreter changed')
    except (ValueError,OSError,KeyError,TypeError):
        return _block(db,job,'TEST_PREFLIGHT_FAILED')
    with db:
        db.execute("UPDATE project_jobs SET status='TEST_RUNNING' WHERE id=?",(job,))
    try:
        proof=_tests(artifact,plan['test_command'])
        _check_artifact(plan,json.loads(row['receipt']),_expected(plan))
    except (ValueError,OSError,subprocess.SubprocessError):
        return _block(db,job,'TEST_EXECUTION_OR_ARTIFACT_FAILED')
    outcome='TESTS_PASSED' if proof['returncode']==0 and proof['reported_tests']>0 else 'TESTS_FAILED'
    proof|={'manifest_sha256':json.loads(row['receipt'])['manifest_sha256'],'command':plan['test_command'],
            'os_sandbox_verified':False}
    with db:
        db.execute('UPDATE project_jobs SET status=?,test_receipt=? WHERE id=?',(outcome,_json(proof),job))
    return status(db,job)

def pause(db,job):
    row=_row(db,job)
    pending={'WAITING_APPROVAL':'PAUSED_BEFORE_EDIT','VERIFIED_COPY':'PAUSED_BEFORE_TEST'}
    if row['status'] not in pending:
        raise ValueError('pause is only supported at a safe review boundary')
    with db:
        db.execute('UPDATE project_jobs SET status=? WHERE id=?',(pending[row['status']],job))
    return _view(_row(db,job))

def resume(db,job):
    row=_row(db,job)
    plan=_plan(row)
    if row['status'] not in {'PAUSED_BEFORE_EDIT','PAUSED_BEFORE_TEST'}:
        raise ValueError('no paused project review')
    try:
        expected=_expected(plan)
        if row['status']=='PAUSED_BEFORE_TEST':
            _check_artifact(plan,json.loads(row['receipt']),expected)
    except (ValueError,OSError,TypeError,KeyError):
        return _block(db,job,'STALE_PROJECT_SNAPSHOT')
    with db:
        if row['status']=='PAUSED_BEFORE_EDIT':
            db.execute("UPDATE project_jobs SET status='WAITING_APPROVAL',approval=?,expires=? WHERE id=?",
                       (_token(),time.time()+APPROVAL_TTL,job))
        else:
            db.execute("UPDATE project_jobs SET status='VERIFIED_COPY',test_approval=?,test_expires=? WHERE id=?",
                       (_token(),time.time()+APPROVAL_TTL,job))
    return status(db,job)

def cancel(db,job):
    row=_row(db,job)
    if row['status'] not in {'WAITING_APPROVAL','VERIFIED_COPY','PAUSED_BEFORE_EDIT','PAUSED_BEFORE_TEST'}:
        raise ValueError('project job cannot be cancelled at this boundary')
    with db:
        db.execute("UPDATE project_jobs SET status='CANCELLED' WHERE id=?",(job,))
    return _view(_row(db,job))

def configure(sub):
    p=sub.add_parser('edit-plan')
    p.add_argument('root'); p.add_argument('--output-dir',required=True)
    p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--snapshot',help='require the reviewed project snapshot before proposing edits')
    for action in ('edit-run','test-run','edit-status','edit-cancel','edit-pause','edit-resume'):
        p=sub.add_parser(action); p.add_argument('id')
        if action in {'edit-run','test-run'}:
            p.add_argument('--approval',required=True)
        if action=='test-run':
            p.add_argument('--trust-project-code',action='store_true')

def cli(args):
    from .store import state_root,locked,connect
    state=state_root(args.state,create=args.project_action=='edit-plan')
    with locked(state),connect(state) as db:
        if args.project_action=='edit-plan':
            return create(db,args.root,args.output_dir,args.file,args.request,snapshot=args.snapshot)
        if args.project_action=='edit-run':
            return run(db,args.id,args.approval)
        if args.project_action=='test-run':
            return test_run(db,args.id,args.approval,trusted=args.trust_project_code)
        if args.project_action=='edit-pause':
            return pause(db,args.id)
        if args.project_action=='edit-resume':
            return resume(db,args.id)
        if args.project_action=='edit-cancel':
            return cancel(db,args.id)
        return status(db,args.id)
