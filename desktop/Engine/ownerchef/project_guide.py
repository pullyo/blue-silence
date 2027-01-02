"""Read-only impact analysis. No model invocation, permission or project execution."""

import ast
from collections import deque
from pathlib import PurePosixPath
import re

from . import project_cake as cake
from .real_document import digest
from .intent_router import validate_request


def is_test(path):
    p = PurePosixPath(path)
    return (
        p.match("conftest.py")
        or bool({"test", "tests"}.intersection(p.parts))
        or p.name.startswith("test_")
        or p.name.endswith("_test.py")
    )


def trace(links, seeds):
    paths = {p: [p] for p in seeds}
    q = deque(seeds)
    while q:
        origin = q.popleft()
        for dest in sorted(links[origin]):
            if dest not in paths:
                paths[dest] = paths[origin] + [dest]
                q.append(dest)
    return paths


class Index:
    """One caller-owned, in-memory cache. Recheck bytes and resolve imports every time."""

    def __init__(self):
        self.cache = {}

    def _parse(self, path, data):
        key = (path, digest(data))
        self.current.add(key)
        if key not in self.cache:
            self.parsed += 1
            try:
                self.cache[key] = ast.parse(data)
            except (ValueError, SyntaxError, RecursionError):
                self.cache[key] = None
        tree = self.cache[key]
        if tree is None:
            self.unparsed.append(path)
            raise ValueError("invalid python")
        return tree

    def inspect(
        self,
        root,
        request,
        files=(),
        snapshot=None,
        limit=8,
        *,
        large=False,
        copy_only=(),
    ):
        validate_request(request)
        if type(limit) is not int or not 1 <= limit <= 32:
            raise ValueError("limit must be 1–32")
        self.parsed = 0
        self.unparsed = []
        self.current = set()
        p = cake.load_project(
            root, syntax=self._parse, large=large, copy_only=copy_only
        )
        self.project = p
        self.cache = {k: self.cache[k] for k in self.current}
        if snapshot is not None and snapshot != p.snapshot_sha256:
            raise ValueError("STALE_PROJECT_SNAPSHOT")
        if (
            len(files) > 32
            or len(files) != len(set(files))
            or any(x not in p.files for x in files)
        ):
            raise ValueError("select distinct indexed files only")
        identifiers = set(re.findall(r"[A-Za-z_]\w*", request, flags=re.ASCII))
        explicit = set(files)
        definitions = {}
        references = {}
        for (path, _), tree in self.cache.items():
            if tree is None:
                continue
            defs = set()
            calls = set()
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    defs.add(n.name)
                elif isinstance(n, ast.Assign):
                    defs.update(t.id for t in n.targets if isinstance(t, ast.Name))
                elif isinstance(n, ast.Call):
                    if isinstance(n.func, ast.Name):
                        calls.add(n.func.id)
                    elif isinstance(n.func, ast.Attribute):
                        calls.add(n.func.attr)
            definitions[path] = sorted(defs & identifiers)
            references[path] = sorted(calls & identifiers)

        ranked = {
            item["path"]: min(item["score"], 99)
            for item in cake.search(p, request, limit=32)["matches"]
        }
        literal = {path for path in p.files if path in request.split()}
        hits = literal or {
            path for path, names in definitions.items() if names and not is_test(path)
        }
        targets = sorted(explicit or hits)
        if len(targets) > 32:
            raise ValueError("narrow the target selection")
        reverse = {path: set() for path in p.files}
        for a, edges in p.links.items():
            for b in edges:
                reverse[b].add(a)
        impact = trace(reverse, targets)
        direct = {v for path in targets for v in p.links[path]}
        rows = []
        for path, data in p.files.items():
            score = (
                1000 * (path in targets)
                + 300 * (path in direct)
                + 200 * bool(references.get(path))
                + (120 // len(impact[path]) if path in impact else 0)
                + ranked.get(path, 0)
            )
            if score:
                rows.append(
                    dict(
                        path=path,
                        score=score,
                        definitions=definitions.get(path, []),
                        calls=references.get(path, []),
                        test=is_test(path),
                        bytes=len(data),
                    )
                )
        rows.sort(key=lambda row: (-row["score"], row["path"]))
        report = dict(
            schema="blusil-guide/v1",
            snapshot_sha256=p.snapshot_sha256,
            execution_authority=False,
            coverage=p.coverage,
            parsed=self.parsed,
            unparsed=self.unparsed,
            targets=targets,
            explicit=bool(explicit),
            context=rows[:limit],
            omitted_matches=max(0, len(rows) - limit),
            impact=impact,
            tests=sorted(x for x in impact if is_test(x)),
            dependencies={
                a: sorted(set(trace(p.links, [a])).intersection(targets) - {a})
                for a in targets
            },
            basis="static Python imports and identifier matches, not runtime coverage",
        )

        report["plan"] = plan(report, request, p)
        return report


def plan(report, request, project):
    from .real_document import canonical
    from .project_risk_review import SENSITIVE

    targets = report["targets"]
    # This can only strengthen a preview. Runtime policy remains independent.
    sensitive = re.compile(
        r"결제|인증|로그인|권한|삭제|송금|비밀번호|개인정보|배포|데이터베이스|login|billing|migration|deploy",
        re.I,
    )
    high = bool(sensitive.search(request) or SENSITIVE.search(request))
    risk_paths = []
    for path in targets:
        if (
            sensitive.search(path)
            or SENSITIVE.search(path)
            or any(
                sensitive.search(s["name"]) or SENSITIVE.search(s["name"])
                for s in project.symbols[path]
            )
        ):
            risk_paths.append(path)
    high |= bool(risk_paths)
    unknown = bool(
        report["unparsed"]
        or project.coverage["omitted_test_python"]
        or any(not p.endswith(".py") for p in targets)
    )
    pending = set(targets)
    waves = []
    while pending:
        ready = sorted(
            p for p in pending if pending.isdisjoint(report["dependencies"][p])
        )
        if not ready:
            break
        waves.append(ready)
        pending.difference_update(ready)
    read = bool(
        re.search(r"분석|설명|조사|조회|explain|inspect|analy[sz]e", request, re.I)
    )
    write = bool(
        re.search(
            r"수정|변경|추가|생성|구현|고쳐|fix|add|change|implement", request, re.I
        )
    )
    if read and not write:
        strategy = "inspect"
    elif not targets:
        strategy = "clarify"
    elif pending or set(report["unparsed"]).intersection(targets):
        strategy = "blocked"
    elif re.search(r"일괄|반복|bulk|batch", request, re.I):
        strategy = "batch"
    elif len(targets) > 2 or re.search(
        r"전체 설계|신규 프로젝트|아키텍처|redesign", request, re.I
    ):
        strategy = "full"
    elif len(targets) == 1 and (
        re.search(r"오타|typo", request, re.I)
        or (
            write
            and not re.search(r"기능|추가|implement|add", request, re.I)
            and len(report["impact"]) == 1
        )
    ):
        strategy = "direct"
    else:
        strategy = "partial"
    active = strategy not in ("blocked", "inspect", "clarify")
    result = dict(
        strategy=strategy,
        risk="high" if high else ("uncertain" if unknown else "standard"),
        sensitive_paths=risk_paths,
        confirm_targets=not report["explicit"],
        independent_review=bool(active and (high or unknown or strategy != "direct")),
        waves=waves if active else [],
        blocked=sorted(pending),
        workers=min(8, max(map(len, waves), default=0)) if active else 0,
        request_sha256=digest(request.encode()),
        snapshot_sha256=project.snapshot_sha256,
        targets=targets,
        execution_authority=False,
    )
    return result | dict(id=digest(canonical(result)))


def configure(sub):
    parser = sub.add_parser("guide", help="read-only file ranking and impact preview")
    parser.add_argument("root")
    parser.add_argument("--request", required=True)
    parser.add_argument("--file", action="append", default=[])
    parser.add_argument("--snapshot")
    parser.add_argument("--copy-only", action="append", default=[])
    parser.add_argument("--large", action="store_true")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--language-analysis", choices=("rust", "typescript", "all"),
                        help="optional read-only language AST analysis; never authorizes execution")
    parser.add_argument("--dynamic", action="store_true", help="preview a bounded 3–8-file project DAG; never authorizes execution")
    parser.add_argument("--depends-on", action="append", metavar="PATH=PREREQUISITE", help="explicit operator-declared dependency (requires --dynamic)")
    parser.add_argument("--memory", action="store_true", help="show bounded same-project historical test evidence; read only")
    memory_context = parser.add_mutually_exclusive_group()
    memory_context.add_argument("--memory-context", action="store_true", help="preview exact read-only planning evidence for explicitly selected files")
    memory_context.add_argument("--approve-memory-context", metavar="SHA256", help="revalidate an exact planning-context preview; does not authorize execution or external transfer")
    parser.add_argument("--worker-capacity", type=int, help="maximum preview worker count (1–8, requires --dynamic)")
    parser.add_argument("--file-function", action="append", metavar="PATH=NAME[@LINE]",
                        help="optional exact function scope per selected file (requires --dynamic)")


def cli(args):
    if args.language_analysis and (args.dynamic or args.large or args.copy_only):
        raise ValueError("language analysis is separate, read-only, and requires the standard project inventory")
    if not args.dynamic and (args.worker_capacity is not None or args.file_function or getattr(args,"depends_on",None)):
        raise ValueError("dynamic options require --dynamic")
    index = Index()
    report = index.inspect(
        args.root,
        args.request,
        args.file,
        args.snapshot,
        args.limit,
        large=args.large,
        copy_only=args.copy_only,
    )
    if args.dynamic:
        if args.large or args.copy_only:
            raise ValueError("dynamic preview requires the standard scoped project inventory")
        from .project_dynamic import preview
        report["dynamic_plan"] = preview(report, args.request, index.project,
                                         worker_capacity=8 if args.worker_capacity is None else args.worker_capacity,
                                         file_functions=args.file_function, declared_dependencies=getattr(args,"depends_on",None))
    if args.language_analysis:
        from .project_languages import analyze
        report["language_analysis"] = analyze(index.project, languages=args.language_analysis)
    if getattr(args,"memory",False):
        if args.large or args.copy_only:
            raise ValueError("memory preview requires the standard scoped project inventory")
        from .project_memory import from_state
        # Separate outer advisory; never alter the dynamic-plan hash, worker
        # packet, approval scope or original file ranking.
        report["project_memory"] = from_state(args.state,index.project,report["targets"])
    if getattr(args,"memory_context",False) or getattr(args,"approve_memory_context",None) is not None:
        if args.large or args.copy_only or not args.file:
            raise ValueError("planning memory requires standard inventory and explicit --file scope")
        from .project_memory_context import prepare,approve
        approval=getattr(args,"approve_memory_context",None)
        context=(prepare(args.state,index.project.root,args.file,args.request) if approval is None
                 else approve(args.state,index.project.root,args.file,args.request,approved_sha256=approval))
        # Do not combine a stale analysis with a newer context.
        packet=context.get("planning_context")
        if (context.get("snapshot_sha256",packet["snapshot_sha256"] if packet is not None else None)
                !=index.project.snapshot_sha256):
            raise ValueError("PROJECT_MEMORY_SCOPE_STALE")
        report["memory_context"]=context
    return report
