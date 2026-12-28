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

from . import file_tools, project_cake as cake, skill_registry as skills
from .real_document import canonical, digest
from .approval_gate import APPROVAL_TTL

SCHEMA="""
CREATE TABLE IF NOT EXISTS project_jobs (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, seal TEXT NOT NULL,
 approval TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL,
 receipt TEXT, test_approval TEXT, test_expires REAL, test_receipt TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS project_repairs (
 parent_job TEXT PRIMARY KEY REFERENCES project_jobs(id),
 child_job TEXT NOT NULL UNIQUE REFERENCES project_jobs(id)
);
"""
MAX_EDITS=4
_AUTO_SKILL=object()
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

def _view(row):
    plan=_plan(row)
    return {'id':row['id'],'status':row['status'],'reason':row['reason'],'plan':plan,'plan_sha256':row['seal'],
            'approval':row['approval'] if row['status']=='WAITING_APPROVAL' else None,
            'receipt':json.loads(row['receipt']) if row['receipt'] else None,
            'test_approval':row['test_approval'] if row['status']=='VERIFIED_COPY' else None,
            'test_receipt':json.loads(row['test_receipt']) if row['test_receipt'] else None,
            'execution_authority':False,'os_sandbox_verified':False,
            'test_warning':'Only explicitly trusted project code may run; no OS isolation.'}

def _change(files,args):
    if (args.keys()!={'path','before','after'} or
        any(not isinstance(value,str) or len(value.encode('utf-8'))>4096 for value in args.values())):
        raise ValueError('invalid project edit arguments')
    path=args['path']
    original=files[path]
    target,syntax=file_tools.expected(original,args,Path(path).suffix.lower())
    return args|{'source_sha256':digest(original),'output_sha256':digest(target),'syntax':syntax}


def _local_proposal(files,paths,request,skill,prior,infer):
    from .agent_runtime import infer_local,parse_selection
    tool={'name':'project.replace','description':'Propose exact unique replacement within one selected file; no execution.',
          'input_schema':{'type':'object','properties':{k:{'type':'string'} for k in ('path','before','after')},'required':['path','before','after'],'additionalProperties':False}}
    packet={'request':request,'tools':[tool],'project_edit_scope':[],'source_trust':'untrusted_project',
            'skill_guidance':skills.guidance(skill) if skill else None}
    if prior is not None:
        packet['prior_test_failure']=prior
    tokens=cake._tokens(request)
    for path in paths:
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
    if len(canonical(packet))>8000:
        raise ValueError('project edit input budget exceeded')
    selected=parse_selection((infer or infer_local)(canonical(packet)))
    return selected,len(canonical(packet))


def create(db,root,output,paths,request,*,infer=None,snapshot=None,skill_binding=_AUTO_SKILL,_repair=None,_sol=None):
    from .agent_runtime import _valid_request
    _valid_request(request)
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
    skill=(skills.choose('project',request,skills.registered(db)) if skill_binding is _AUTO_SKILL
           else skills.resolve(db,skill_binding,'project'))
    plan={'schema':'project-copy/v1','root':str(p.root),'output':str(output),'snapshot_sha256':p.snapshot_sha256,
          'coverage':p.coverage,'write_scope':sorted(paths),'request':request,
          'skill':skill.metadata() if skill else None,'test_command':[sys.executable,*TEST_COMMAND],
          'test_scope':'copied indexed files only; omitted assets are not available'}
    if _repair is not None:
        plan['repair']=_repair

    def ensure_current():
        if cake.load_project(p.root).snapshot_sha256!=p.snapshot_sha256:
            raise ValueError('STALE_PROJECT_SNAPSHOT')
        if _repair is not None and _repair_basis(db,_repair['parent_job'])[3]!=_repair:
            raise ValueError('REPAIR_EVIDENCE_CHANGED')

    reason=None
    if _sol is not None:
        from . import project_sol
        confirm,independent,executable,transport=_sol
        packets,parallel=project_sol.prepare(p,files,paths,request,independent)
        if confirm(tuple(packets.values()))!='YES':
            return {'status':'CANCELLED','execution_authority':False}
        ensure_current()
        changes,proof,reason=project_sol.execute(plan,p,files,packets,parallel,executable,transport,ensure_current)
        plan['codex_sol']=proof
        plan['model_input_bytes']=sum(map(len,packets.values()))
    else:
        selected,input_bytes=_local_proposal(files,paths,request,skill,prior,infer)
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
            changes.append(_change(files,args))
        if not 1<=len(changes)<=MAX_EDITS:
            raise ValueError('project edit limit exceeded')
        plan['model_input_bytes']=input_bytes
    plan['changes']=changes
    if _sol is not None and not reason:
        project_sol.verify(plan)
    job='project-'+secrets.token_hex(12)
    with db:
        outcome='BLOCKED' if reason else 'WAITING_APPROVAL'
        db.execute('INSERT INTO project_jobs(id,plan,seal,approval,expires,status,reason) VALUES(?,?,?,?,?,?,?)',
                   (job,_json(plan),digest(canonical(plan)),_token(),time.time()+APPROVAL_TTL,outcome,reason))
        if _repair is not None and not reason:
            db.execute('INSERT INTO project_repairs(parent_job,child_job) VALUES(?,?)',(_repair['parent_job'],job))
    return _view(_row(db,job))


def parallel_plan(db,root,output,paths,request,*,confirm,independent=False,executable=None,
                  snapshot=None,transport=None):
    return create(db,root,output,paths,request,snapshot=snapshot,skill_binding=None,
                  _sol=(confirm,independent,executable,transport))


def _repair_basis(db,parent_job):
    """Recheck a failed, receipt-bound original project copy. Only one repair level."""
    row=_row(db,parent_job)
    plan=_plan(row)
    if row['status']!='TESTS_FAILED' or plan.get('repair') is not None:
        raise ValueError('repair requires a completed failed first-round project')
    if not row['receipt'] or not row['test_receipt']:
        raise ValueError('REPAIR_EVIDENCE_MISSING')
    receipt=json.loads(row['receipt'])
    proof=json.loads(row['test_receipt'])
    files=_expected(plan,db)
    _check_artifact(plan,receipt,files)
    if (proof.get('manifest_sha256')!=receipt['manifest_sha256']
        or proof.get('command')!=plan['test_command']
        or type(proof.get('returncode')) is not int
        or type(proof.get('reported_tests')) is not int
        or proof['reported_tests']<0
        or (proof['returncode']==0 and proof['reported_tests']>0)
        or proof.get('output_trust')!='untrusted_test_output'
        or not isinstance(proof.get('output_tail'),str)
        or len(proof['output_tail'].encode('utf-8'))>12288
        or not isinstance(proof.get('output_sha256'),str)
        or re.fullmatch(r'[a-f0-9]{64}',proof['output_sha256']) is None
        or proof.get('os_sandbox_verified') is not False):
        raise ValueError('REPAIR_EVIDENCE_MISMATCH')
    binding={'parent_job':parent_job,'parent_plan_sha256':row['seal'],
             'copy_receipt_sha256':digest(row['receipt'].encode('utf-8')),
             'test_receipt_sha256':digest(row['test_receipt'].encode('utf-8')),
             'parent_manifest_sha256':receipt['manifest_sha256'],'round':2}
    return plan,files,proof,binding


def repair_options(db,parent_job):
    """Read-only repair candidates; a failed test does not identify a faulty file."""
    plan,_,proof,binding=_repair_basis(db,parent_job)
    if db.execute('SELECT 1 FROM project_repairs WHERE parent_job=?',(parent_job,)).fetchone():
        raise ValueError('REPAIR_LIMIT_REACHED')
    return {'parent_job':parent_job,'request':plan['request'],
            'paths':[c['path'] for c in plan['changes']],
            'failure':{'returncode':proof['returncode'],'reported_tests':proof['reported_tests'],
                       'output_tail':proof['output_tail'].encode('utf-8')[-1024:].decode('utf-8','ignore'),
                       'trust':'untrusted_test_output'},
            'evidence':binding,'execution_authority':False}


def repair_plan(db,parent_job,paths,request,*,infer=None,confirm=None,executable=None):
    """Propose exactly one separately approved repair from a verified failed copy."""
    plan,_,_,binding=_repair_basis(db,parent_job)
    if db.execute('SELECT 1 FROM project_repairs WHERE parent_job=?',(parent_job,)).fetchone():
        raise ValueError('REPAIR_LIMIT_REACHED')
    if not paths or not set(paths)<={c['path'] for c in plan['changes']}:
        raise ValueError('REPAIR_SCOPE_DENIED')
    sol=(confirm,False,executable,None) if confirm is not None else None
    return create(db,plan['root'],plan['output'],paths,request,infer=infer,
                  snapshot=plan['snapshot_sha256'],_repair=binding,_sol=sol,
                  skill_binding=None if sol else _AUTO_SKILL)


def _expected(plan,db=None):
    p=cake.load_project(plan['root'])
    if p.snapshot_sha256!=plan['snapshot_sha256']:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    result=dict(p.files)
    binding=plan.get('repair')
    if binding is not None:
        if db is None:
            raise ValueError('REPAIR_EVIDENCE_MISSING')
        parent,result,_,observed=_repair_basis(db,binding['parent_job'])
        if (binding!=observed or parent['root']!=plan['root'] or parent['output']!=plan['output']
            or parent['snapshot_sha256']!=plan['snapshot_sha256']
            or not set(plan['write_scope'])<={c['path'] for c in parent['changes']}):
            raise ValueError('REPAIR_SCOPE_OR_EVIDENCE_CHANGED')
    if 'codex_sol' in plan:
        from .project_sol import worker_packet
        for card in plan['codex_sol']['cards']:
            packet=worker_packet(card['path'],result[card['path']],plan['request'])
            if digest(packet)!=card['input_sha256']:
                raise ValueError('CODEX_INPUT_MISMATCH')
    for change in plan['changes']:
        path=change['path']
        if path not in plan['write_scope'] or digest(result[path])!=change['source_sha256']:
            raise ValueError('PROJECT_SCOPE_DENIED')
        candidate=file_tools.replace(result[path],change)
        verified,syntax=file_tools.expected(result[path],change,Path(path).suffix.lower())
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
            _check_artifact(plan,json.loads(row['receipt']),_expected(plan,db))
        except (ValueError,OSError,KeyError,TypeError):
            return _block(db,job,'ARTIFACT_OR_SOURCE_MISMATCH')
    return _view(row)

def run(db,job,approval):
    row=_row(db,job)
    plan=_plan(row)
    if row['status']!='WAITING_APPROVAL' or not _valid(approval,row['approval']) or time.time()>=row['expires']:
        raise ValueError('project approval missing, expired, mismatched or consumed')
    try:
        skills.resolve(db,plan.get('skill'),'project')
    except (ValueError,TypeError,KeyError):
        return _block(db,job,'SKILL_CHANGED')
    try:
        expected=_expected(plan,db)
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
        _check_artifact(plan,receipt,_expected(plan,db))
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
        skills.resolve(db,plan.get('skill'),'project')
    except (ValueError,TypeError,KeyError):
        return _block(db,job,'SKILL_CHANGED')
    try:
        expected=_expected(plan,db)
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
        _check_artifact(plan,json.loads(row['receipt']),_expected(plan,db))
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
        expected=_expected(plan,db)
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
    p=sub.add_parser('parallel-plan',help='approved external Codex Sol proposals and independent review')
    p.add_argument('root'); p.add_argument('--output-dir',required=True)
    p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--snapshot',help='require the reviewed project snapshot')
    p.add_argument('--independent',action='store_true',help='declare the two requested edits independent')
    p=sub.add_parser('repair-plan',help='propose one scoped repair from a failed project copy')
    p.add_argument('id'); p.add_argument('--file',action='append',required=True); p.add_argument('--request',required=True)
    p.add_argument('--codex-sol',action='store_true',help='ask for fresh external consent for this repair')
    for action in ('edit-run','test-run','edit-status','edit-cancel','edit-pause','edit-resume'):
        p=sub.add_parser(action); p.add_argument('id')
        if action in {'edit-run','test-run'}:
            p.add_argument('--approval',required=True)
        if action=='test-run':
            p.add_argument('--trust-project-code',action='store_true')

def _cli_confirm(packets):
    from .project_sol import consent_lines
    for line in consent_lines(packets):
        print(line,file=sys.stderr)
    print('Type YES: ',end='',file=sys.stderr,flush=True)
    return sys.stdin.readline(16).removesuffix('\n')


def cli(args):
    from .store import state_root,locked,connect
    from .setup_wizard import codex_sol_for,infer_for,require_project_execution
    if args.project_action in {'edit-run','test-run'}:
        require_project_execution(args.state)
    state=state_root(args.state,create=args.project_action in {'edit-plan','parallel-plan'})
    with locked(state),connect(state) as db:
        if args.project_action=='edit-plan':
            return create(db,args.root,args.output_dir,args.file,args.request,snapshot=args.snapshot,
                          infer=infer_for(args.state,'code'))
        if args.project_action=='parallel-plan':
            return parallel_plan(db,args.root,args.output_dir,args.file,args.request,confirm=_cli_confirm,
                                 independent=args.independent,executable=codex_sol_for(args.state),snapshot=args.snapshot)
        if args.project_action=='repair-plan':
            if args.codex_sol:
                return repair_plan(db,args.id,args.file,args.request,confirm=_cli_confirm,
                                   executable=codex_sol_for(args.state))
            return repair_plan(db,args.id,args.file,args.request,infer=infer_for(args.state,'code'))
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
