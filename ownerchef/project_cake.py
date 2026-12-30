"""Read-only Cake exploration of an explicitly selected local Git worktree.

Only tracked ordinary UTF-8 source files are eligible. Static Python import
edges are observations, never proof of runtime dependencies or write authority.
No code, scripts, tests, or project commands are executed.
"""
import ast
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import unicodedata

from .real_document import canonical, digest

MAX_TRACKED = 4096
MAX_FILES = 512
MAX_FILE_BYTES = 128 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_INPUT = 8000
MAX_RESULT = 8192
SOURCE_SUFFIXES = frozenset({'.py','.md','.txt','.json','.csv','.toml','.yaml','.yml','.js','.ts','.html','.css','.rs','.go','.c','.h','.cpp','.swift','.java'})
PRIVATE = re.compile(r'(^|[._-])(secret[s]?|credential[s]?|password[s]?|token[s]?|api[_-]?key[s]?)([._-]|$)',re.I)

@dataclass(frozen=True)
class Project:
    root: Path
    files: dict
    symbols: dict
    links: dict
    snapshot_sha256: str
    coverage: dict

def _eligible(path):
    p=PurePosixPath(path)
    return (not p.is_absolute() and p.as_posix()==path and len(path.encode('utf-8'))<=512
            and all(x not in {'.','..'} and not x.startswith('.') and not PRIVATE.search(x) for x in p.parts)
            and p.suffix.lower() in SOURCE_SUFFIXES
            and not any(unicodedata.category(c).startswith('C') for c in path))

def _git(root,*args):
    # No inherited Git directory/config overrides or repository hooks.
    env={k:os.environ[k] for k in ('PATH','HOME','LANG','TMPDIR') if k in os.environ}
    try:
        r=subprocess.run(['git','--no-optional-locks','-c','core.fsmonitor=false','-C',str(root),*args],
                         env=env,capture_output=True,timeout=10,check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('project Git inventory timed out') from exc
    if r.returncode or len(r.stdout)>4*1024*1024:
        raise ValueError('select a local Git worktree root within inventory budget')
    return r.stdout

def _read(root,path,*,discovery=False):
    from .project_scope import MAX_PYTHON
    limit=MAX_PYTHON if path.endswith('.py') else MAX_FILE_BYTES
    # Open each component without following symbolic links (including parent
    # directories). The final descriptor must be ordinary and size bounded.
    flags=os.O_RDONLY|os.O_NOFOLLOW
    fd=os.open(root,flags|os.O_DIRECTORY)
    try:
        parts=PurePosixPath(path).parts
        for part in parts[:-1]:
            nxt=os.open(part,flags|os.O_DIRECTORY,dir_fd=fd)
            os.close(fd)
            fd=nxt
        leaf=os.open(parts[-1],flags|os.O_NONBLOCK,dir_fd=fd)
        with os.fdopen(leaf,'rb') as f:
            before=os.fstat(f.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size>limit:
                return None
            data=f.read(limit+1)
            after=os.fstat(f.fileno())
            if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                raise ValueError('STALE_PROJECT_SNAPSHOT')
        if discovery and not Path(path).suffix and not data.startswith(b'#!'):
            return None
        if discovery and path.endswith('.gif') and 'assets' in Path(path).parts:
            return data if len(data)<=limit and data.startswith(b'GIF8') else None
        if len(data)>limit or b'\0' in data:
            return None
        try:
            text=data.decode('utf-8')
        except UnicodeError:
            return None
        if any(unicodedata.category(c).startswith('C') and c not in '\n\r\t'
               and not (discovery and path.endswith(".py") and unicodedata.category(c)=="Cn") for c in text):
            return None
        return data
    finally:
        os.close(fd)

def _module(path):
    parts=list(PurePosixPath(path).with_suffix('').parts)
    if parts[0]=='src' and len(parts)>1:
        parts=parts[1:]
    if parts[-1]=='__init__':
        parts=parts[:-1]
    return '.'.join(parts)

def _graph(files):
    symbols={p:[] for p in files}
    links={p:() for p in files}
    modules={}
    for p in files:
        if p.endswith('.py'):
            modules.setdefault(_module(p),[]).append(p)
    for p,data in files.items():
        if not p.endswith('.py'):
            continue
        try:
            tree=ast.parse(data)
        except (SyntaxError,ValueError,RecursionError):
            continue
        names=[]
        targets=set()
        current=_module(p)
        package=current if p.endswith('/__init__.py') else current.rpartition('.')[0]
        for node in ast.walk(tree):
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and len(symbols[p])<64:
                symbols[p].append({'name':node.name[:120],'line':node.lineno,'kind':'class' if isinstance(node,ast.ClassDef) else 'function'})
            elif isinstance(node,ast.Import):
                names.extend(a.name for a in node.names)
            elif isinstance(node,ast.ImportFrom):
                if node.level:
                    parts=package.split('.') if package else []
                    if node.level>len(parts):
                        continue
                    base='.'.join(parts[:len(parts)-node.level+1])
                    module='.'.join(x for x in (base,node.module) if x)
                else:
                    module=node.module or ''
                if module:
                    names.append(module)
                    names.extend(module+'.'+a.name for a in node.names if a.name!='*')
        for name in names:
            matches=modules.get(name,[])
            if len(matches)==1 and matches[0]!=p:
                targets.add(matches[0])
        links[p]=tuple(sorted(targets))
    return symbols,links

def load_project(root,*,discovery=False,local_python=False):
    root=Path(root).expanduser().resolve(strict=True)
    if not root.is_dir() or Path(os.fsdecode(_git(root,'rev-parse','--show-toplevel').rstrip(b'\n'))).resolve()!=root:
        raise ValueError('select the explicit Git worktree root')
    raw=_git(root,'ls-files','--cached','-z')
    paths=sorted(set(os.fsdecode(x) for x in raw.split(b'\0') if x))
    tracked=len(paths)
    if discovery and local_python:
        extra=_git(root,'ls-files','--others','--exclude-standard','-z','--','*.py',':(top,glob)*')
        additions=set()
        for entry in extra.split(b'\0'):
            name=os.fsdecode(entry)
            if name.endswith('.py'):
                additions.add(name)
            elif name and '/' not in name and not Path(name).suffix and _eligible(name+'.txt'):
                try:
                    data=_read(root,name,discovery=True)
                except OSError:
                    continue
                if data and re.fullmatch(rb'#!(?:/usr/bin/env |/[a-zA-Z0-9_./-]+/)python[0-9.]*',data.splitlines()[0]):
                    additions.add(name)
        paths=sorted(set(paths)|additions)
    if len(paths)>MAX_TRACKED:
        raise ValueError('project tracked inventory exceeds limit')
    files={}
    skipped=0
    size=0
    for p in paths:
        try:
            eligible=_eligible(p)
            if discovery and ((not Path(p).suffix and _eligible(p+".txt")) or
                              (p.endswith(".gif") and "assets" in Path(p).parts and _eligible(p+".txt"))):
                eligible=True
        except UnicodeError:
            eligible=False
        if not eligible or len(files)>=MAX_FILES:
            skipped+=1
            continue
        try:
            data=_read(root,p,discovery=discovery)
        except OSError:
            data=None
        if data is None or size+len(data)>MAX_TOTAL_BYTES:
            skipped+=1
            continue
        files[p]=data
        size+=len(data)
    if not files:
        raise ValueError('no eligible tracked source files')
    if len({p.casefold() for p in files})!=len(files):
        raise ValueError('ambiguous case-folded tracked paths')
    symbols,links=_graph(files)
    coverage={'tracked':len(paths),'indexed':len(files),'skipped':skipped,'source_bytes':size}
    if discovery:
        coverage.update(tracked=tracked,local_python=len(paths)-tracked)
    seal=digest(canonical(['project-cake/v1',paths,[(p,digest(data)) for p,data in files.items()],coverage]))
    return Project(root,files,symbols,links,seal,coverage)

def _base(p):
    return {'schema':'project-cake/v1','snapshot_sha256':p.snapshot_sha256,
            'coverage':p.coverage,'dependency_basis':'static Python imports only',
            'execution_authority':False,'os_sandbox_verified':False,'source_trust':'untrusted_project'}

def _limit(limit):
    if type(limit) is not int or not 1<=limit<=40:
        raise ValueError('limit must be 1–40')

def _entry(p,path):
    return {'path':path,'content_sha256':digest(p.files[path]),
            'lines':len(p.files[path].splitlines()),'symbols':p.symbols[path][:8],
            'imports':list(p.links[path][:8]),
            'imported_by':[x for x,edges in p.links.items() if path in edges][:8]}

def overview(p,limit=12):
    _limit(limit)
    result=_base(p)|{'entries':[],'omitted':len(p.files)}
    for path in p.files:
        row=_entry(p,path)
        trial=result|{'entries':result['entries']+[row],'omitted':result['omitted']-1}
        if len(result['entries'])>=limit or len(canonical(trial))>MAX_RESULT:
            break
        result=trial
    return result

def _tokens(query):
    from .intent_router import validate_request
    validate_request(query, label='query')
    return tuple(dict.fromkeys(re.findall(r'[\w.-]{2,}',query.casefold())))[:12]

def search(p,query,limit=8):
    _limit(limit)
    tokens=_tokens(query)
    # Explicit code identifiers are stronger evidence than generic prose.
    # This is language-independent lexical ranking, not semantic inference.
    identifiers=tuple(t.casefold() for t in re.findall(r'[A-Za-z_][A-Za-z0-9_.-]{2,}',query)
                      if '_' in t or any(c.isupper() for c in t[1:]))[:12]
    ranked=[]
    for path,data in p.files.items():
        text=data.decode('utf-8')
        low=text.casefold()
        score=sum(12*(t in path.casefold())+min(low.count(t),6)
                  +18*any(t in s['name'].casefold() for s in p.symbols[path]) for t in tokens)
        if identifiers:
            score+=sum(35*(t in low)+70*any(t==sym['name'].casefold() for sym in p.symbols[path])
                       +15*(t in path.casefold()) for t in identifiers)
            if path.endswith('.py') and any(t in low for t in identifiers):
                score+=15
        if score:
            ranked.append((-score,path))
    ranked.sort()
    result=_base(p)|{'matches':[],'omitted':len(ranked),'query':query}
    for negative,path in ranked:
        row=_entry(p,path)|{'score':-negative}
        line_matches=[(i,line.casefold()) for i,line in enumerate(p.files[path].decode('utf-8').splitlines(),1)]
        strong=[i for i,line in line_matches if any(t in line for t in identifiers)]
        weak=[i for i,line in line_matches if any(t in line for t in tokens)]
        row['hit_lines']=list(dict.fromkeys(strong+weak))[:5]
        trial=result|{'matches':result['matches']+[row],'omitted':result['omitted']-1}
        if len(result['matches'])>=limit or len(canonical(trial))>MAX_RESULT:
            break
        result=trial
    return result

def _excerpt(p,path,first,last):
    if path not in p.files or type(first) is not int or type(last) is not int or not 1<=first<=last<=first+19:
        raise ValueError('invalid or out-of-scope project excerpt')
    lines=p.files[path].decode('utf-8').splitlines()
    if last>len(lines):
        raise ValueError('excerpt outside file')
    raw='\n'.join(lines[first-1:last]).encode('utf-8')
    return {'path':path,'first':first,'last':last,'text':raw[:2048].decode('utf-8','ignore'),
            'truncated':len(raw)>2048,'content_sha256':digest(p.files[path]),'text_trust':'untrusted_project'}

def read_excerpt(p,path,first,last,snapshot):
    if snapshot!=p.snapshot_sha256 or load_project(p.root).snapshot_sha256!=snapshot:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    return _base(p)|_excerpt(p,path,first,last)

def explore(root,request,*,infer=None):
    from .agent_runtime import infer_local,parse_selection
    p=load_project(root)
    matches=search(p,request,limit=5)['matches']
    if not matches:
        return _base(p)|{'status':'NO_MATCH','excerpts':[],'model_input_bytes':0}
    tool={'name':'project.read','description':'Read a bounded line range of an offered tracked file; paths are taken only from project_candidates.',
          'input_schema':{'type':'object','properties':{'path':{'type':'string'},'first':{'type':'integer'},'last':{'type':'integer'}},'required':['path','first','last'],'additionalProperties':False}}
    packet={'request':request,'tools':[tool],'project_candidates':[],'observation_trust':'untrusted_project',
            'snapshot_sha256':p.snapshot_sha256,'coverage':p.coverage}
    for row in matches:
        if not row['lines']:
            continue
        preview=[{'line':i,'text':p.files[row['path']].decode('utf-8').splitlines()[i-1][:200]}
                 for i in row['hit_lines'][:3]]
        summary={k:row[k] for k in ('path','lines','hit_lines','symbols','imports','imported_by')}
        summary['symbols']=summary['symbols'][:5]
        trial=packet|{'project_candidates':packet['project_candidates']+[summary|{'preview':preview}]}
        if len(canonical(trial))>MAX_INPUT:
            break
        packet=trial
    raw=canonical(packet)
    if not packet['project_candidates']:
        return _base(p)|{'status':'NO_MATCH','excerpts':[],'model_input_bytes':0}
    chosen=parse_selection((infer or infer_local)(raw))
    if load_project(p.root).snapshot_sha256!=p.snapshot_sha256:
        raise ValueError('STALE_PROJECT_SNAPSHOT')
    if 'clarify' in chosen:
        return _base(p)|{'status':'CLARIFY','question':chosen['clarify'],'excerpts':[],'model_input_bytes':len(raw)}
    allowed={x['path'] for x in packet['project_candidates']}
    if len(chosen['calls'])>3:
        raise ValueError('project excerpt limit exceeded')
    result=_base(p)|{'status':'COMPLETED_READ_ONLY','excerpts':[],'model_input_bytes':len(raw),
                     'offered_paths':sorted(allowed)}
    for call in chosen['calls']:
        args=call['arguments']
        if (call['tool']!='project.read' or args.keys()!={'path','first','last'}
            or not isinstance(args['path'],str) or args['path'] not in allowed):
            raise ValueError('PROJECT_SCOPE_DENIED')
        first,last=args['first'],args['last']
        lines=len(p.files[args['path']].decode('utf-8').splitlines())
        if type(first) is not int or type(last) is not int or not 1<=first<=last or first>lines:
            raise ValueError('invalid project excerpt bounds')
        # Read-only budget attenuation: never expand a model-selected range.
        capped=min(last,first+19,lines)
        hit=_excerpt(p,args['path'],first,capped)
        if capped!=last:
            hit['requested_last']=last
            hit['range_limited']=True
        trial=result|{'excerpts':result['excerpts']+[hit]}
        if len(canonical(trial))>MAX_RESULT:
            raise ValueError('project result budget exceeded')
        result=trial
    return result

def configure(parser):
    sub=parser.add_subparsers(dest='project_action',required=True)
    from . import project_work
    project_work.configure(sub)
    from . import project_improve
    project_improve.configure(sub)
    session=sub.add_parser('session',help='interactive natural-language selected project session')
    session.add_argument('root',nargs='?')
    session.add_argument('--output-dir')
    plan=sub.add_parser('plan',help='read-only real-project Task Planner card proposal')
    plan.add_argument('root')
    plan.add_argument('--request',required=True)
    plan.add_argument('--heuristic',action='store_true',help='lexical suggestions, no local model')
    for kind in ('map','search','read','explore'):
        cmd=sub.add_parser(kind)
        cmd.add_argument('root')
        if kind in ('map','search'):
            cmd.add_argument('--limit',type=int,default=12 if kind=='map' else 8)
        if kind=='search':
            cmd.add_argument('query')
        if kind=='read':
            cmd.add_argument('path'); cmd.add_argument('first',type=int); cmd.add_argument('last',type=int)
            cmd.add_argument('--snapshot',required=True)
        if kind=='explore':
            cmd.add_argument('--request',required=True)

def cli(args):
    if args.project_action=='improve':
        from .project_improve import cli as improve
        return improve(args)
    if args.project_action in {'edit-plan','parallel-plan','model-plan','repair-plan','edit-run','test-run','edit-status','edit-cancel','edit-pause','edit-resume'}:
        from . import project_work
        return project_work.cli(args)
    if args.project_action=='plan':
        from .project_doma import propose,propose_sol,infer_local
        from .skill_registry import read_catalog
        from .setup_wizard import codex_sol_for,infer_for
        if codex_sol_for(args.state):
            return propose_sol(args.root,args.request)
        return propose(args.root,args.request,heuristic=args.heuristic,registered_skills=read_catalog(args.state),
                       infer=infer_for(args.state,'code',fallback=infer_local))
    if args.project_action=='explore':
        from .setup_wizard import infer_for
        return explore(args.root,args.request,infer=infer_for(args.state,'code'))
    p=load_project(args.root)
    if args.project_action=='map':
        return overview(p,args.limit)
    if args.project_action=='search':
        return search(p,args.query,args.limit)
    return read_excerpt(p,args.path,args.first,args.last,args.snapshot)
