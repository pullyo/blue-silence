"""Next.js development on reviewed Next.js paths. Never applies outputs to the source."""
import difflib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from . import codex_sol, project_sol, studio_tasks, next_check
from .real_document import canonical, digest


def register(sub):
    cmd = sub.add_parser("next-work", help="stage, review and verify a Next.js change in a separate directory")
    cmd.add_argument("root")
    cmd.add_argument("out")
    cmd.add_argument("--goal",required=True)
    cmd.add_argument("--jobs",type=int,choices=range(1,9),default=3)
    cmd.add_argument("--browser",action="store_true")
    cmd.add_argument("--trust-project",action="store_true")
    mode=cmd.add_mutually_exclusive_group(required=True)
    mode.add_argument("--candidate",help="local author, no model calls")
    mode.add_argument("--send-sol",nargs="+",metavar="PATH",help="send these source files and goal to Codex")


def source(root, name):
    path = root / name
    if (not name.startswith("src/") or path.resolve()!=path or Path(name).as_posix()!=name
            or any(p.startswith('.') or p in ('test','tests','node_modules','__tests__') for p in Path(name).parts)
            or path.suffix not in ('.ts','.tsx','.css') or studio_tasks.test_file(name)
            or any(x in name for x in '\r\n\t\\')):
        raise ValueError("NEXT_INVALID_TARGET")
    return path.read_bytes().decode() if path.exists() else None


def propose(args, root, target, model, report):
    paths=args.send_sol
    if not 1<=len(paths)<=8 or len(set(paths))!=len(paths):
        raise ValueError("NEXT_TARGET_COUNT")
    originals={p:source(root,p) for p in paths}
    plan=dict(goal=args.goal,explicit=True,candidates=[dict(path=p,symbols=[]) for p in paths])
    def ask(role, obj):
        packet=canonical(obj)
        project_sol._check_packet(packet)
        answer, receipt=model(role, packet)
        if not receipt or not receipt.get('thread_id') or receipt['model']!=codex_sol.MODEL:
            raise ValueError("NEXT_UNVERIFIED_MODEL")
        report['calls'].append(dict(role=role,**receipt))
        return json.loads(answer)
    for name, content in originals.items():
        project_sol._check_packet(canonical(dict(path=name,goal=args.goal,source=content)))
    tasks=studio_tasks.validate(plan,ask("planner",plan))
    _,waves=studio_tasks.arrange(paths,{p:[] for p in paths},tasks)
    report['waves']=waves
    changes={}
    def worker(p):
        dependencies={key:changes[key] for key in tasks[p]['depends_on']}
        packet=dict(path=p,goal=args.goal,task=tasks[p]['goal'],source=originals[p],dependencies=dependencies)
        result=ask("next_file",packet)
        if set(result)!={'path','contents'} or result['path']!=p or not isinstance(result['contents'],str):
            raise ValueError("NEXT_BAD_PROPOSAL")
        content=result['contents']
        if not content.strip() or content==originals[p]:
            raise ValueError("NEXT_NO_CHANGE")
        project_sol._scan(content)
        return p,content
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for wave in waves:
            changes.update(dict(pool.map(worker,wave)))
    checksum=digest(canonical(changes))
    for p in paths:
        verdict=ask('review',dict(goal=args.goal,path=p,before=originals[p],after=changes[p],
                                   candidate_sha256=checksum,plan=tasks))
        if verdict!={'verdict':'PASS','candidate_sha256':checksum}:
            raise ValueError("NEXT_REVIEW_DECLINED")
    sessions={c['thread_id'] for c in report['calls']}
    if len(sessions)!=len(report['calls']):
        raise ValueError("NEXT_REVIEW_SESSION_REUSED")
    for p,data in changes.items():
        dest=target/p
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_text(data)
    report['review']='per-file independent sessions'
    return originals


def run(args, transport=None):
    root=Path(args.root).resolve(strict=True)
    out=Path(args.out).resolve()
    if not args.trust_project or root in out.parents or out==root:
        raise ValueError("NEXT_TRUST_AND_SEPARATE_OUTPUT_REQUIRED")
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    target=out/'candidate'
    report=dict(status='BLOCKED',calls=[],author='local' if args.candidate else codex_sol.MODEL)
    try:
        if args.candidate:
            hashes=next_check.overlay(Path(args.candidate),target)
            originals={p:source(root,p) for p in hashes}
        else:
            model=transport or codex_sol.CodexTransport(source=root)
            model.authenticate()
            originals=propose(args,root,target,model,report)
        patch=[]
        for p,before in originals.items():
            new=(target/p).read_bytes().decode()
            if new==before:
                raise ValueError("NEXT_NO_CHANGE")
            patch.extend(difflib.unified_diff((before or '').splitlines(True),new.splitlines(True),
                '/dev/null' if before is None else 'a/'+p,'b/'+p))
        (out/'review.diff').write_text(''.join(patch))
        report['base']={p:digest(v.encode()) if v is not None else None for p,v in originals.items()}
        if any(source(root,p)!=v for p,v in originals.items()):
            raise ValueError("NEXT_STALE_SOURCE")
        validation=next_check.check(SimpleNamespace(root=root,candidate=target,trust_project=True,
                                                    diagnostic=False,browser=args.browser))
        report['verification']=validation
        if any(source(root,p)!=v or digest((target/p).read_bytes())!=validation['changes'][p]
               for p,v in originals.items()):
            raise ValueError("NEXT_STALE_SOURCE")
        report['status']=validation['status']
    except (ValueError,KeyError,TypeError,OSError,RuntimeError) as exc:
        report['error']=str(exc)[:180]
    finally:
        (out/'report.json').write_bytes(canonical(report))
    return report
