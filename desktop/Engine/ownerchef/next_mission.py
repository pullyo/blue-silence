"""Explicit requirement coverage, bounded task waves and resumable copy-only Next.js work."""
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import shutil
import unicodedata
from types import SimpleNamespace

from . import codex_sol, next_check, project_sol, studio_tasks
from .real_document import canonical, digest

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_FILE = 262144
MAX_TASKS = 128

def allowed(path):
    if type(path) is not str or not path or len(path)>512 or any(c in path for c in '\r\n\t\\'):
        return False
    p=PurePosixPath(path)
    if p.as_posix()!=path or p.is_absolute() or any(x in ('..','tests','test','node_modules','__tests__') or x.startswith('.') for x in p.parts):
        return False
    return ((p.parts[0]=='src' and p.suffix in ('.ts','.tsx','.css','.js','.jsx') and not studio_tasks.test_file(path))
            or (p.parts[:2] in (('database','v2'),('supabase','migrations')) and p.suffix=='.sql'))

def path_key(path):
    # Conservatively reject case and canonical-Unicode aliases on all platforms:
    # an approved mission may be materialized on a case-insensitive filesystem.
    return tuple(unicodedata.normalize('NFC', x).casefold() for x in PurePosixPath(path).parts)

def unique_paths(paths):
    seen={}
    for path in paths:
        parts=PurePosixPath(path).parts
        for i in range(1,len(parts)+1):
            prefix='/'.join(parts[:i]);key=path_key(prefix)
            if key in seen and seen[key]!=prefix:
                raise ValueError('MISSION_PATH_ALIAS')
            seen[key]=prefix

def validate(plan):
    if type(plan) is not dict or plan.keys()!={'goal','requirements','tasks'}:
        raise ValueError('MISSION_SCHEMA')
    def bounded(v,n): return type(v) is str and bool(v.strip()) and len(v.encode())<=n
    def identifier(v): return type(v) is str and _ID.fullmatch(v) is not None
    if not bounded(plan['goal'],1500) or type(plan['requirements']) is not list or type(plan['tasks']) is not list or not 1<=len(plan['tasks'])<=MAX_TASKS or not 1<=len(plan['requirements'])<=MAX_TASKS:
        raise ValueError('MISSION_LIMIT')
    req={}
    for r in plan['requirements']:
        if type(r) is not dict or r.keys()!={'id','acceptance','tests'} or not identifier(r['id']) or r['id'] in req or not bounded(r['acceptance'],1000) or type(r['tests']) is not list or not 1<=len(r['tests'])<=32 or not all(type(x) is str and re.fullmatch(r'tests/[A-Za-z0-9_.-]+\.test\.ts',x) for x in r['tests']) or len(set(r['tests']))!=len(r['tests']):
            raise ValueError('MISSION_REQUIREMENT')
        req[r['id']]=r
    tasks={}
    for t in plan['tasks']:
        if (type(t) is not dict or t.keys()!={'id','requirement','path','goal','anchor','depends_on','context'}
            or not identifier(t['id']) or t['id'] in tasks or not identifier(t['requirement']) or t['requirement'] not in req
            or not allowed(t['path']) or not bounded(t['goal'],1000) or (t['anchor'] is not None and not bounded(t['anchor'],256))
            or type(t['depends_on']) is not list or not all(identifier(d) for d in t['depends_on']) or len(set(t['depends_on']))!=len(t['depends_on'])
            or type(t['context']) is not list or len(t['context'])>4 or not all(allowed(c) for c in t['context']) or len(set(t['context']))!=len(t['context'])):
            raise ValueError('MISSION_TASK')
        tasks[t['id']]=t
    unique_paths({t['path'] for t in tasks.values()} | {p for t in tasks.values() for p in t['context']} | {p for r in req.values() for p in r['tests']})
    if set(t['requirement'] for t in tasks.values())!=set(req):
        raise ValueError('MISSION_UNCOVERED_REQUIREMENT')
    if any(not set(t['depends_on'])<=tasks.keys() for t in tasks.values()):
        raise ValueError('MISSION_UNKNOWN_DEPENDENCY')
    pending=set(tasks);waves=[];ancestor={}
    while pending:
        wave=sorted(k for k in pending if not pending.intersection(tasks[k]['depends_on']))
        if not wave:
            raise ValueError('MISSION_CYCLE')
        for k in wave:
            deps=tasks[k]['depends_on']
            ancestor[k]=set(deps).union(*(ancestor[d] for d in deps))
        waves.append(wave);pending.difference_update(wave)
    for k,t in tasks.items():
        for other,v in tasks.items():
            if other!=k and v['path']==t['path'] and other not in ancestor[k] and k not in ancestor[other]:
                raise ValueError('MISSION_CONFLICTING_WRITERS')
            if other!=k and v['path'] in t['context'] and other not in ancestor[k] and k not in ancestor[other]:
                raise ValueError('MISSION_UNORDERED_CONTEXT')
    return tasks,req,waves

def read_source(root,path):
    if not allowed(path): raise ValueError('MISSION_SCOPE')
    p=root/path
    # A differently spelled existing entry can alias even if resolve() preserves spelling.
    parent=root
    for part in PurePosixPath(path).parts:
        if parent.is_dir() and not parent.is_symlink():
            matching=[q.name for q in parent.iterdir() if path_key(q.name)==path_key(part)]
            if any(name!=part for name in matching): raise ValueError('MISSION_PATH_ALIAS')
        parent=parent/part
    if p.resolve()!=p or any((root.joinpath(*PurePosixPath(path).parts[:i])).is_symlink() for i in range(1,len(PurePosixPath(path).parts)+1)):
        raise ValueError('MISSION_SOURCE_LINK')
    if not p.exists(): return None
    if not p.is_file() or p.stat().st_size>MAX_FILE: raise ValueError('MISSION_FILE_LIMIT')
    return p.read_bytes().decode('utf8')

def hash_text(v):
    return None if v is None else digest(v.encode())

def excerpt(text,anchor,limit=4000):
    if text is None: return None
    if len(text.encode())<=limit: return text
    if not anchor or text.count(anchor)!=1:
        raise ValueError('MISSION_ANCHOR_REQUIRED')
    idx=text.index(anchor);start=text.rfind('\n',0,idx)+1;stop=text.find('\n',idx+len(anchor))
    stop=len(text) if stop<0 else stop+1
    if len(text[start:stop].encode())>limit: raise ValueError('MISSION_LINE_LIMIT')
    while stop<len(text):
        end=text.find('\n',stop);end=len(text) if end<0 else end+1
        if len(text[start:end].encode())>limit: break
        stop=end
    return text[start:stop]

def context_excerpt(text,goal,limit=1000):
    if text is None or len(text.encode())<=limit:return text
    words=set(re.findall(r'[A-Za-z_$][\w$]+',goal.casefold()))
    candidates=sorted((line.strip() for line in text.splitlines() if line.strip() and 0<len(line.strip().encode())<=160 and text.count(line.strip())==1),
                      key=lambda line:(-len(words & set(re.findall(r'[A-Za-z_$][\w$]+',line.casefold()))),line))
    if not candidates or not words & set(re.findall(r'[A-Za-z_$][\w$]+',candidates[0].casefold())):
        raise ValueError('MISSION_CONTEXT_ANCHOR_REQUIRED')
    return excerpt(text,candidates[0],limit)

def patch_text(old,window,result):
    if type(result) is not dict or result.keys()!={'before','after'} or type(result['after']) is not str:
        raise ValueError('MISSION_INVALID_EDIT')
    before=result['before'];after=result['after']
    if old is None:
        if before is not None or not after.strip(): raise ValueError('MISSION_INVALID_CREATE')
        new=after
    else:
        if type(before) is not str or not before or before not in window or old.count(before)!=1 or before==after:
            raise ValueError('MISSION_EDIT_NOT_UNIQUE')
        new=old.replace(before,after,1)
    if len(new.encode())>MAX_FILE: raise ValueError('MISSION_FILE_LIMIT')
    project_sol._scan(after)
    return new

def fsync_dir(path):
    fd=os.open(path,os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)

def atomic_bytes(dest,data):
    # Only a complete, fsynced file is ever visible at the final name.
    # A crash can leave an unrelated temp file; it never prevents resumption.
    fd,name=tempfile.mkstemp(prefix='.'+dest.name+'.tmp-',dir=dest.parent)
    temp=Path(name)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(temp,dest)
        fsync_dir(dest.parent)
    finally:
        if temp.exists(): temp.unlink()

def write_json(out,row):
    atomic_bytes(out/'mission.json',canonical(row))

def candidate_hashes(candidate):
    if candidate.is_symlink() or not candidate.is_dir(): raise ValueError('MISSION_CANDIDATE_CHANGED')
    found={}
    for p in candidate.rglob('*'):
        if p.is_symlink() or (not p.is_dir() and not p.is_file()):
            raise ValueError('MISSION_CANDIDATE_CHANGED')
        if p.is_file(): found[p.relative_to(candidate).as_posix()]=digest(p.read_bytes())
    return found

def materialize_candidate(candidate,contents):
    if candidate.exists() or candidate.is_symlink(): return
    stage=Path(tempfile.mkdtemp(prefix='.'+candidate.name+'.tmp-',dir=candidate.parent))
    try:
        for path,content in sorted(contents.items()):
            p=stage/path;p.parent.mkdir(parents=True,exist_ok=True)
            with p.open('xb') as f:
                f.write(content.encode());f.flush();os.fsync(f.fileno())
        for directory in sorted((p for p in stage.rglob('*') if p.is_dir()),key=lambda p:-len(p.parts)):
            fsync_dir(directory)
        fsync_dir(stage)
        os.rename(stage,candidate)
        fsync_dir(candidate.parent)
    finally:
        if stage.exists(): shutil.rmtree(stage)

def read_json(out):
    p=out/'mission.json'
    if p.is_symlink() or not p.is_file(): raise ValueError('MISSION_STATE')
    return json.loads(p.read_bytes())

def save_blob(out,new):
    tag=hash_text(new);p=out/'blobs'/tag
    if p.exists() or p.is_symlink():
        if p.is_symlink() or digest(p.read_bytes())!=tag: raise ValueError('MISSION_BLOB_CHANGED')
    else:
        atomic_bytes(p,new.encode())
    return tag

def load_blob(out,tag):
    if type(tag) is not str or not re.fullmatch(r'[0-9a-f]{64}',tag): raise ValueError('MISSION_BLOB_HASH')
    p=out/'blobs'/tag
    if p.is_symlink() or not p.is_file() or digest(p.read_bytes())!=tag: raise ValueError('MISSION_BLOB_CHANGED')
    return p.read_bytes().decode()

def snapshot(root,paths):
    return {p:hash_text(read_source(root,p)) for p in sorted(paths)}

def gate_packet(role,data):
    p=canonical(data);project_sol._check_packet(p)
    return role,p

def run(root,out,plan,model,approve,verify,*,budget=256,jobs=4,resume=False,repair=False,review_repair=False,retry_uncertain=None,on_checkpoint=None,preflight=None,node=None):
    root=Path(root).resolve(strict=True);out=Path(out).absolute()
    if not root.is_dir() or out.resolve()!=out or root==out or root in out.parents or out in root.parents:
        raise ValueError('MISSION_SEPARATE_OUTPUT')
    if type(budget) is not int or not 2<=budget<=512 or type(jobs) is not int or not 1<=jobs<=8:
        raise ValueError('MISSION_BUDGET')
    tasks,req,waves=validate(plan)
    paths={t['path'] for t in tasks.values()}|{p for t in tasks.values() for p in t['context']}
    seen_paths=set()
    for wave in waves:
        for key in wave:
            t=tasks[key]
            # Check the first writer only; later writers may anchor newly created code.
            if t['path'] not in seen_paths: excerpt(read_source(root,t['path']),t['anchor'])
            seen_paths.add(t['path'])
    base=snapshot(root,paths)
    required_tests={p for r in req.values() for p in r['tests']}
    preflight_receipt=(preflight or next_check.preflight)(root,required_tests,node=node)
    if not isinstance(preflight_receipt,dict) or preflight_receipt.get("status")!="READY": raise ValueError("MISSION_PREFLIGHT_NOT_READY")
    project_base=next_check.project_fingerprint(root)
    if (preflight is None or len(str(preflight_receipt.get('source_sha256','')))==64) and preflight_receipt.get('source_sha256')!=project_base: raise ValueError('MISSION_PREFLIGHT_SOURCE_CHANGED')
    if snapshot(root,paths)!=base:raise ValueError('MISSION_PREFLIGHT_SOURCE_CHANGED')
    if (repair or retry_uncertain is not None) and not resume: raise ValueError('MISSION_REPAIR_REQUIRES_RESUME')
    if repair and retry_uncertain is not None: raise ValueError('MISSION_CONFLICTING_RECOVERY')
    from . import mission_scheduler
    if not resume:
        if out.exists() or out.is_symlink(): raise FileExistsError(str(out))
        row=dict(schema=2,review_repair=review_repair,root=str(root),plan_sha256=digest(canonical(plan)),base=base,project_base=project_base,budget=budget,jobs=jobs,
                 waves=waves,completed={},proposals={},inflight=[],calls=[],status='RUNNING',reason=None,preflight=preflight_receipt,
                 requirements={k:'PENDING' for k in req},revision=0,repair_history=[])
        mission_scheduler.init(row,tasks)
        # Publish a complete initial journal and lock together. No calls can
        # happen until the output directory is visible and exclusively locked.
        initial=Path(tempfile.mkdtemp(prefix='.'+out.name+'.init-',dir=out.parent))
        lock=None
        try:
            (initial/'blobs').mkdir(mode=0o700)
            lock=os.open(initial/'lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            write_json(initial,row)
            fsync_dir(initial/'blobs')
            if out.exists() or out.is_symlink(): raise FileExistsError(str(out))
            os.rename(initial,out);fsync_dir(out.parent)
        except BaseException:
            if lock is not None: os.close(lock)
            raise
        finally:
            if initial.exists(): shutil.rmtree(initial)
    else:
        if not out.is_dir() or out.is_symlink() or (out/'blobs').is_symlink() or not (out/'blobs').is_dir():
            raise ValueError('MISSION_STATE')
        lock=os.open(out/'lock',os.O_RDWR|os.O_NOFOLLOW,0o600)
    def persist(row):
        if row['status']=='RUNNING':
            row['requirements']={r:('REVIEWED' if all(k in row['completed'] for k,t in tasks.items() if t['requirement']==r) else 'PENDING') for r in req}
        write_json(out,row)
        if on_checkpoint is not None: on_checkpoint(inspect_status(out))
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if resume:
            row=read_json(out)
            if (row['plan_sha256']!=digest(canonical(plan)) or row['base']!=base or row['project_base']!=project_base or row['root']!=str(root) or row['budget']!=budget or row['jobs']!=jobs):
                raise ValueError('MISSION_STALE_SOURCE_OR_PLAN')
            if row.get('preflight')!=preflight_receipt: raise ValueError('MISSION_PREFLIGHT_CHANGED_OR_LEGACY')
            if row.get('schema')!=2: raise ValueError('MISSION_LEGACY_STATE_USE_ORIGINAL_ENGINE')
            if row.get('review_repair',False)!=review_repair: raise ValueError('MISSION_REVIEW_POLICY_CHANGED')
            from . import mission_scheduler
            mission_scheduler.recover(row,tasks)
            if retry_uncertain is not None:
                if retry_uncertain not in tasks or row['task_status'][retry_uncertain]!='UNCERTAIN' or retry_uncertain in row.get('uncertain_retries',[]):
                    raise ValueError('MISSION_UNCERTAIN_RETRY_NOT_ELIGIBLE')
                # Explicit operator request acknowledges a possibly billed previous attempt.
                # Preserve its receipt and still require fresh exact packet approval.
                row.setdefault('uncertain_retries',[]).append(retry_uncertain)
                mission_scheduler.event(row,retry_uncertain,'PROPOSED' if retry_uncertain in row['proposals'] else 'PENDING','MISSION_OPERATOR_AUTHORIZED_FRESH_ATTEMPT')
            if not repair:
                row.update(status='RUNNING',reason=None)
                if 'verification' in row: row['previous_verification']=row.pop('verification')
            persist(row)
        else:
            persist(row)
        def set_status(status,reason=None):
            row.update(status=status,reason=reason,inflight=[])
            row['requirements']={r:('REVIEWED' if all(k in row['completed'] for k,t in tasks.items() if t['requirement']==r) else 'PENDING') for r in req}
            persist(row);return row
        def current(path):
            tag=None
            for wave in waves:
                for key in wave:
                    if key in row['completed'] and tasks[key]['path']==path: tag=row['completed'][key]['blob']
            return load_blob(out,tag) if tag else read_source(root,path)
        if repair:
            proof=row.get('verification',{});checks=proof.get('checks',{});tested=checks.get('tests',{})
            failed=set(tested.get('failed_files',[]));assertions=set(tested.get('assertion_failed_files',[]))
            mapped={p for r in req.values() for p in r['tests']}
            if (proof.get('preflight')!=preflight_receipt or row['status']!='BLOCKED' or row.get('revision',0)>=1 or set(row['completed'])!=set(tasks)
                or not failed or failed!=assertions or not failed<=mapped or tested.get('complete') is not True
                or not all(checks.get(k,{}).get('ok') is True for k in ('types','build'))):
                raise ValueError('MISSION_REPAIR_NOT_ATTRIBUTABLE')
            old_candidate=out/'candidate'
            if old_candidate.is_symlink() or not old_candidate.is_dir(): raise ValueError('MISSION_CANDIDATE_CHANGED')
            observed=candidate_hashes(old_candidate)
            expected={t['path']:hash_text(current(t['path'])) for t in tasks.values()}
            if observed!=expected or proof.get('changes')!=expected:
                raise ValueError('MISSION_CANDIDATE_CHANGED')
            affected={k for k,t in tasks.items() if failed.intersection(req[t['requirement']]['tests'])}
            while True:
                downstream={k for k,t in tasks.items() if set(t['depends_on'])&affected}
                if downstream<=affected: break
                affected|=downstream
            if len(row['calls'])+2*len(affected)>budget: raise ValueError('MISSION_INSUFFICIENT_REPAIR_BUDGET')
            row['repair_history']=[dict(failed_tests=sorted(failed),affected=sorted(affected),prior=proof,
                                         prior_completed={k:row['completed'][k] for k in affected})]
            for k in affected:
                del row['completed'][k]
                row['task_status'][k]='PENDING'
                row['review_rejections'].pop(k,None)
            row['revision']=1;row.pop('verification',None)
            set_status('RUNNING','MISSION_SELECTIVE_REPAIR')
        if not resume and 2*len(tasks)>budget:
            return set_status('BLOCKED','MISSION_INSUFFICIENT_CALL_BUDGET')
        def bound_approval(role,packet):
            # Bind the exact source/context of this approved packet. Full project
            # integrity is checked at start, resume and before final success.
            # Rehashing the entire project per packet serializes the workers.
            task=tasks[json.loads(packet)['task_id']]
            scope={task['path'],*task['context']}
            expected={path:base[path] for path in scope}
            if snapshot(root,scope)!=expected:
                raise ValueError('MISSION_STALE_SOURCE_BEFORE_APPROVAL')
            allowed=approve(role,packet)
            if snapshot(root,scope)!=expected:
                raise ValueError('MISSION_STALE_SOURCE_AFTER_APPROVAL')
            return allowed
        status,reason=mission_scheduler.execute(row,tasks,req,root,out,model,bound_approval,current,lambda:persist(row),review_repair=review_repair)
        if status!='RUNNING':return set_status(status,reason)
        if set(row['completed'])!=set(tasks): return set_status('BLOCKED','MISSION_INCOMPLETE')
        if snapshot(root,paths)!=base or next_check.project_fingerprint(root)!=project_base: return set_status('BLOCKED','MISSION_STALE_SOURCE')
        candidate=out/('candidate' if not row.get('revision',0) else 'candidate-r1')
        row['artifact']=str(candidate)
        contents={p:current(p) for p in {t['path'] for t in tasks.values()}}
        expected={p:hash_text(v) for p,v in contents.items()}
        materialize_candidate(candidate,contents)
        if candidate_hashes(candidate)!=expected: return set_status('BLOCKED','MISSION_CANDIDATE_CHANGED')
        if row.get('revision') and expected==row['repair_history'][-1]['prior'].get('changes'):
            return set_status('BLOCKED','MISSION_REPAIR_UNCHANGED')
        try:
            proof=verify(root,candidate,plan)
        except (OSError,ValueError,RuntimeError):
            return set_status('BLOCKED','MISSION_VERIFIER_UNAVAILABLE')
        row['verification']=proof
        checks=proof.get('checks',{});test=checks.get('tests',{})
        if (proof.get('status')!='PASSED' or proof.get('preflight')!=preflight_receipt or proof.get('changes')!=expected or candidate_hashes(candidate)!=expected or snapshot(root,paths)!=base or next_check.project_fingerprint(root)!=project_base
            or not all(checks.get(k,{}).get('ok') is True for k in ('types','build','tests'))
            or test.get('complete') is not True or not isinstance(test.get('tests'),int) or test['tests']<1 or test.get('passed')!=test['tests'] or not {p for r in req.values() for p in r['tests']}<=set(test.get('passed_files',[]))):
            return set_status('BLOCKED','MISSION_INTEGRATION_NOT_PASSED')
        row['status']='PASSED';row['reason']=None;row['requirements']={r:'REVIEWED_AND_SUITE_PASSED' for r in req}
        persist(row);return row
    finally:
        os.close(lock)

def discover(root,spec):
    from .mission_discovery import discover as find_scope
    return find_scope(root,spec)

def inspect_status(out):
    from collections import Counter
    row=read_json(Path(out).resolve(strict=True))
    if row.get('schema')!=2 or not isinstance(row.get('task_status'),dict):
        raise ValueError('MISSION_STATUS_SCHEMA')
    status=row['status'];reason=row.get('reason');requirements=row['requirements']
    if status=='PASSED':
        try:
            candidate=Path(row['artifact'])
            expected_dir='candidate-r1' if row.get('revision') else 'candidate'
            valid=(candidate==Path(out).resolve(strict=True)/expected_dir
                   and candidate_hashes(candidate)==row['verification']['changes']
                   and next_check.project_fingerprint(Path(row['root']))==row['project_base'])
        except (OSError,ValueError,KeyError,TypeError): valid=False
        if not valid:
            status='BLOCKED';reason='MISSION_SUCCESS_EVIDENCE_STALE'
            requirements={k:'REVIEWED' for k in requirements}
    return dict(status=status,reason=reason,counts=dict(Counter(row['task_status'].values())),
                tasks=[dict(id=k,status=v,reason=row['task_errors'].get(k)) for k,v in sorted(row['task_status'].items())],
                calls=len(row['calls']),budget=row['budget'],concurrency=row['window'],requirements=requirements,
                provider_pause=row.get('provider_pause'),recent_events=row['events'][-20:])

def register(sub):
    a=sub.add_parser('next-mission',help='Execute an explicitly scoped, resumable multi-requirement Next.js mission')
    a.add_argument('root');a.add_argument('out');a.add_argument('manifest')
    a.add_argument('--resume',action='store_true');a.add_argument('--retry-uncertain',metavar='TASK_ID',help='explicitly permit one new attempt; earlier provider request may have been billed');a.add_argument('--review-repair',action='store_true');a.add_argument('--repair',action='store_true');a.add_argument('--budget',type=int,default=256);a.add_argument('--jobs',type=int,default=4)
    a.add_argument('--plan-only',action='store_true');a.add_argument('--send-sol',action='store_true')
    a.add_argument('--trust-project',action='store_true');a.add_argument('--browser',action='store_true');a.add_argument('--node');a.add_argument('--codex')
    d=sub.add_parser('next-mission-draft',help='Preview or ask Codex to decompose explicit requirement scopes')
    d.add_argument('root');d.add_argument('spec');d.add_argument('--send-sol',action='store_true');d.add_argument('--node');d.add_argument('--codex');d.add_argument('--draft-state',help='separate durable planner journal required for external calls')
    c=sub.add_parser('next-mission-discover',help='Suggest project scope locally; no model calls or approval')
    c.add_argument('root');c.add_argument('spec')
    q=sub.add_parser('next-mission-status',help='Read individual task status and reasons without executing anything')
    q.add_argument('out')

def cli(a):
    plan=json.loads(Path(a.manifest).read_bytes());tasks,req,waves=validate(plan)
    if a.plan_only:
        return dict(status='PLAN_ONLY',tasks=len(tasks),requirements=len(req),waves=waves,minimum_calls=2*len(tasks))
    if not a.send_sol or not a.trust_project: raise ValueError('MISSION_EXPLICIT_APPROVAL_REQUIRED')
    from .mission_cli_security import Broker,ask
    broker=Broker(a.root,node=getattr(a,'node',None),codex=getattr(a,'codex',None))
    def verify(root,candidate,plan):
        if not ask('Execute trusted tests/build on a temporary copy?',dict(root=str(root),candidate=str(candidate),warning='Current-user permissions. No OS sandbox unless explicit sandbox configured.')):
            return dict(status='BLOCKED',checks={})
        exe,tag=broker.node_identity
        return next_check.check(SimpleNamespace(root=root,candidate=candidate,trust_project=True,diagnostic=False,browser=a.browser,mission=True,node=exe,expected_toolchain_sha256=tag))
    return run(a.root,a.out,plan,broker.model,broker.approve,verify,budget=a.budget,jobs=a.jobs,resume=a.resume,repair=a.repair,review_repair=a.review_repair,retry_uncertain=a.retry_uncertain,node=getattr(a,'node',None),preflight=broker.preflight)

def draft_packets(root,spec):
    """Plan one requirement at a time; explicit domain scopes are owner-controlled."""
    if type(spec) is not dict or spec.keys()!={'goal','requirements'} or type(spec['requirements']) is not list:
        raise ValueError('MISSION_DRAFT_SCHEMA')
    initial=[]; owners={};requirements=[]
    for r in spec['requirements']:
        if (type(r) is not dict or r.keys()!={'id','acceptance','tests','paths','depends_on'} or
            type(r['id']) is not str or r['id'] in owners or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',r['id']) or
            type(r['paths']) is not list or not 1<=len(r['paths'])<=24 or not all(allowed(p) for p in r['paths']) or
            len(r['paths'])!=len(set(r['paths'])) or type(r['depends_on']) is not list or not all(type(x) is str for x in r['depends_on'])):
            raise ValueError('MISSION_DRAFT_REQUIREMENT')
        group=[f"{r['id']}-{i+1}" for i in range(len(r['paths']))]
        owners[r['id']]=group
        requirements.append({k:r[k] for k in ('id','acceptance','tests')})
    for r in spec['requirements']:
        if not set(r['depends_on'])<=owners.keys() or len(set(r['depends_on']))!=len(r['depends_on']):
            raise ValueError('MISSION_DRAFT_DEPENDENCY')
        prior=[x for dep in r['depends_on'] for x in owners[dep]]
        for i,path in enumerate(r['paths']):
            initial.append(dict(id=owners[r['id']][i],requirement=r['id'],path=path,goal=r['acceptance'],
                                anchor=None,depends_on=prior,context=[]))
    skeleton=dict(goal=spec['goal'],requirements=requirements,tasks=initial)
    _,_,waves=validate(skeleton)
    # Validate every input and packet before making any paid/subscription calls.
    packets={}
    for r in spec['requirements']:
        files=[]
        for path in r['paths']:
            source=read_source(root,path)
            anchors=[]
            if source is not None:
                options=[x.strip() for x in source.splitlines() if x.strip() and len(x.strip().encode())<=160
                    and re.search(r'\b(export|function|class|interface|const|type|CREATE|ALTER|SELECT)\b|\{\s*$',x,re.I)]
                from .mission_discovery import terms
                query=terms(r['acceptance'])|terms(spec['goal'])|terms(path)
                anchors=sorted((x for x in dict.fromkeys(options) if source.count(x)==1),key=lambda x:-len(query & terms(x)))[:8]
            files.append(dict(path=path,large=source is not None and len(source.encode())>4000,anchors=anchors))
        _,packet=gate_packet('mission_planner',dict(id=r['id'],goal=spec['goal'],acceptance=r['acceptance'],files=files,context_paths=sorted({p for dep in r['depends_on'] for q in spec['requirements'] if q['id']==dep for p in q['paths']})))
        packets[r['id']]=packet
    order=list(dict.fromkeys(next(t['requirement'] for t in initial if t['id']==k) for wave in waves for k in wave))
    return skeleton,owners,packets,order

def draft(root,spec,model,approve,*,preflight=None,node=None):
    root=Path(root).resolve(strict=True)
    source_before=next_check.project_fingerprint(root)
    skeleton,owners,packets,order=draft_packets(root,spec)
    ready=(preflight or next_check.preflight)(root,{p for r in skeleton['requirements'] for p in r['tests']},node=node)
    if not isinstance(ready,dict) or ready.get('status')!='READY':raise ValueError('MISSION_PREFLIGHT_NOT_READY')
    if next_check.project_fingerprint(root)!=source_before or ((preflight is None or len(str(ready.get('source_sha256','')))==64) and ready.get('source_sha256')!=source_before):raise ValueError('MISSION_STALE_DRAFT')
    templates={t['id']:t for t in skeleton['tasks']};seen=set();planned=[]
    for group in order:
        packet=packets[group]
        if not approve('mission_planner',packet): raise ValueError('MISSION_DRAFT_NOT_APPROVED')
        if next_check.project_fingerprint(root)!=source_before:raise ValueError('MISSION_STALE_DRAFT')
        answer,receipt=model('mission_planner',packet)
        if next_check.project_fingerprint(root)!=source_before:raise ValueError('MISSION_STALE_DRAFT')
        if (not codex_sol.receipt_ok(receipt,digest(packet),message=answer) or receipt['thread_id'] in seen):
            raise ValueError('MISSION_DRAFT_RECEIPT')
        seen.add(receipt['thread_id'])
        obj=json.loads(answer)
        if type(obj) is not dict or obj.keys()!={'tasks'} or type(obj['tasks']) is not list:
            raise ValueError('MISSION_DRAFT_RESPONSE')
        targets={templates[k]['path']:k for k in owners[group]}
        packet_body=json.loads(packet)
        offered={x['path']:x for x in packet_body['files']}
        permitted_context=set(targets)|set(packet_body['context_paths'])
        found=set()
        for row in obj['tasks']:
            if type(row) is not dict or row.keys()!={'path','goal','anchor','depends_on','context'} or row['path'] not in targets or row['path'] in found:
                raise ValueError('MISSION_DRAFT_RESPONSE')
            path=row['path'];found.add(path)
            if (type(row['depends_on']) is not list or not all(type(x) is str and x in targets for x in row['depends_on']) or
                type(row['context']) is not list or not all(type(x) is str and x in permitted_context and x!=path for x in row['context']) or
                (row['anchor'] is not None and row['anchor'] not in offered[path]['anchors']) or
                (offered[path]['large'] and row['anchor'] is None)):
                raise ValueError('MISSION_DRAFT_SCOPE')
            t=templates[targets[path]].copy()
            t.update(goal=row['goal'],anchor=row['anchor'],depends_on=sorted(set(t['depends_on']+[targets[x] for x in row['depends_on']]+[targets[x] for x in row['context'] if x in targets])),context=list(dict.fromkeys(row['context'])))
            planned.append(t)
        if found!=targets.keys(): raise ValueError('MISSION_DRAFT_MISSING_FILE')
    plan=dict(goal=skeleton['goal'],requirements=skeleton['requirements'],tasks=planned)
    validate(plan)
    return plan

def draft_cli(a):
    root=Path(a.root).resolve(strict=True);spec=json.loads(Path(a.spec).read_bytes())
    if not a.send_sol:
        skeleton,owners,packets,order=draft_packets(root,spec)
        return dict(status='PLAN_PREVIEW',requirements=len(owners),tasks=len(skeleton['tasks']),planner_calls=len(order),packet_bytes={k:len(v) for k,v in packets.items()})
    if not a.draft_state:raise ValueError('MISSION_DRAFT_STATE_REQUIRED')
    from .mission_cli_security import Broker,DraftLedger
    broker=Broker(root,node=a.node,codex=a.codex)
    skeleton,owners,packets,order=draft_packets(root,spec)
    ready=broker.preflight(root,{p for r in skeleton['requirements'] for p in r['tests']},node=a.node)
    identity=dict(root=str(root),source_sha256=ready['source_sha256'],preflight=ready,spec_sha256=digest(canonical(spec)),packets={k:digest(v) for k,v in packets.items()})
    with DraftLedger(a.draft_state,root,identity,broker) as ledger:
        return draft(root,spec,ledger.model,ledger.approve,node=a.node,preflight=broker.preflight)
