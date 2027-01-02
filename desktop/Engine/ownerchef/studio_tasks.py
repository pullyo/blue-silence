"""Bounded Studio plans, additive dependency constraints and Node test evidence."""
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
from . import codex_sol, project_guide, project_sol
from .project_risk_review import fingerprint
from .real_document import canonical, digest

NODE = (".js", ".ts")
LANGUAGES = (".py", *NODE)


def test_file(path):
    return (project_guide.is_test(path) or "/__tests__/" in "/"+path or
            path.endswith((".test.js",".test.ts",".spec.js",".spec.ts")))


def possible(path):
    return path.endswith(LANGUAGES) and not test_file(path)


def inventory(files):
    ids = sorted(p for p in files if p.endswith(NODE) and test_file(p))
    if not 1 <= len(ids) <= 128:
        raise ValueError("Node 테스트 파일을 1~128개 지정할 수 있는 프로젝트가 필요합니다.")
    return ids


def node_links(files):
    links={p:[] for p in files}
    for path,data in files.items():
        if not path.endswith(NODE):
            continue
        for ref in re.findall(r'''(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["'](\.[^"']+)["']''',data.decode()):
            loc=posixpath.normpath(posixpath.join(posixpath.dirname(path),ref))
            for candidate in (loc,loc+".js",loc+".ts",loc+"/index.js",loc+"/index.ts"):
                if candidate in files:
                    links[path].append(candidate)
                    break
    return links


def arrange(targets,links,tasks):
    deps={}
    pending=set(targets)
    for name in targets:
        static=set(project_guide.trace(links,links[name])) & pending
        deps[name]=sorted(static.union(tasks.get(name,{}).get("depends_on",[])))
    waves=[]
    while pending:
        group=sorted(n for n in pending if pending.isdisjoint(deps[n]))
        if not group:
            raise ValueError("STUDIO_DEPENDENCY_CYCLE")
        pending.difference_update(group)
        waves.append(group)
    return deps,waves


def planner_input(project,request,files,limit=11000):
    allowed=sorted(n for n in project.files if possible(n))
    if files:
        if len(set(files))!=len(files) or not set(files)<=set(allowed):
            raise ValueError("PLANNER_TARGET_INVALID")
        allowed=sorted(files)
    if not allowed or len(files)>32:
        raise ValueError("PLANNER_SCOPE_REQUIRED")
    words=set(re.findall(r"\w+",request.casefold()))
    def score(p):
        keys=set(re.findall(r"\w+",p.casefold()))
        keys.update(x["name"].casefold() for x in project.symbols[p])
        return (p not in request,-len(words & keys),p)
    manifest=[]
    packet=dict(goal=request,candidates=manifest,explicit=bool(files))
    for p in sorted(allowed,key=score)[:96]:
        entry=dict(path=p,symbols=[s["name"] for s in project.symbols[p]][:10])
        if p.endswith(NODE):
            entry["symbols"]=re.findall(r"\b(?:function|class|interface|const|type)\s+(\w+)",project.files[p].decode())[:10]
        manifest.append(entry)
        if len(canonical(packet))>limit:
            manifest.pop()
            break
    if not manifest or (files and len(manifest)!=len(files)):
        raise ValueError("PLANNER_NARROW_SCOPE")
    project_sol._check_packet(canonical(packet))
    return packet


def validate(packet,result):
    if not isinstance(result,dict) or set(result)!={"tasks"} or not isinstance(result["tasks"],list) or not 1<=len(result["tasks"])<=32:
        raise ValueError("PLANNER_INVALID")
    allowed={e["path"] for e in packet["candidates"]}
    selected={}
    for task in result["tasks"]:
        if not isinstance(task,dict) or set(task)!={"path","goal","depends_on"}:
            raise ValueError("PLANNER_INVALID_TASK")
        path,goal,deps=task["path"],task["goal"],task["depends_on"]
        if (not isinstance(path,str) or path not in allowed or path in selected or
            not isinstance(goal,str) or not goal.strip() or len(goal.encode())>512 or
            not isinstance(deps,list) or not all(type(d)==str for d in deps) or len(deps)!=len(set(deps))):
            raise ValueError("PLANNER_INVALID_SCOPE")
        project_sol._scan(goal)
        selected[path]=dict(goal=goal,depends_on=deps)
    if packet["explicit"] and set(selected)!=allowed:
        raise ValueError("PLANNER_MISSING_TARGET")
    if any(not set(task["depends_on"])<=selected.keys() for task in selected.values()):
        raise ValueError("PLANNER_UNKNOWN_DEPENDENCY")
    arrange(selected,{k:[] for k in selected},selected)
    return selected


def node_tests(folder,ids,targets,links):
    # IDs are test files, not individual test cases. Reject empty or partial suites.
    node=shutil.which("node")
    if not node:
        raise ValueError("NODE_REQUIRED")
    reporter=Path(__file__).with_name("studio_reporter.mjs").resolve()
    def execute(args,payload=b""):
        return codex_sol._process([node,*args],cwd=folder,payload=payload,env={"PATH":os.defpath,"LANG":"en_US.UTF-8"},timeout=45,limit=262144)
    for path in sorted(targets):
        if path.endswith(".ts"):
            # Node --check reads TS as JS. Strip erasable types without importing the target.
            strip="process.stdout.write(require('node:module').stripTypeScriptTypes(require('node:fs').readFileSync(0,'utf8')))"
            rc,source,_=execute(["-e",strip],(folder/path).read_bytes())
            invalid=rc or execute(["--input-type=module","--check"],source)[0]
        else:
            invalid=execute(["--check","./"+path])[0]
        if invalid:
            raise ValueError("NODE_SYNTAX_INVALID")
    rc,raw,_=execute(["--test","--test-reporter="+str(reporter),*["./"+p for p in ids]])
    seen=set()
    diagnostics=[]
    cases=0
    for line in raw.splitlines():
        result=json.loads(line)
        path=Path(result["file"]).resolve().relative_to(folder.resolve()).as_posix()
        counts=result["counts"]
        if (path in seen or path not in ids or counts["tests"]<=0 or counts["skipped"] or
            counts["todo"] or counts["cancelled"] or counts["passed"]+counts["failed"]!=counts["tests"]):
            raise ValueError("NODE_SUITE_INCOMPLETE")
        cases+=counts["tests"]
        seen.add(path)
        if counts["failed"] or not result["ok"]:
            diagnostics.append(dict(test=path,type="AssertionError" if result.get("assertions") else "NodeTestFailure",frames=[[path,1,"node:test"]]))
    if seen!=set(ids) or rc!=int(bool(diagnostics)):
        raise ValueError("NODE_SUITE_INCOMPLETE")
    return dict(passed=len(ids)-len(diagnostics),reported_tests=len(ids),failures=len(diagnostics),errors=0,
                skipped=0,unexpected_successes=0,expected_failures=0,returncode=rc,diagnostics=diagnostics,
                node_cases=cases,suite_sha256=fingerprint(ids),omitted_sha256=fingerprint([]),
                output_sha256=digest(raw))


def stopped():
    path=os.environ.get("BLUSIL_STOP_FILE")
    return bool(path and os.path.exists(path))


def node_packet(path,data,request,subtask):
    # Limit disclosure to complete lines near a request-related identifier.
    lines=data.splitlines(keepends=True)
    if not lines:
        raise ValueError("NODE_EMPTY_FILE")
    tokens=set(re.findall(r"[a-zA-Z_$][\w$]+", (request+" "+subtask).casefold()))
    tokens-= {"function","const","export","let","return","class","import","from"}
    def score(index):
        words=set(re.findall(r"[a-zA-Z_$][\w$]+",lines[index].decode().casefold()))
        return len(words & tokens)
    first=max(range(len(lines)),key=score) if len(data)>4096 else 0
    end=first+1
    size=len(lines[first])
    if size>4096:
        raise ValueError("NODE_LINE_TOO_LONG")
    while True:
        if end<len(lines) and size+len(lines[end])<=4096:
            size+=len(lines[end])
            end+=1
        elif first>0 and size+len(lines[first-1])<=4096:
            first-=1
            size+=len(lines[first])
        else:
            break
    body=dict(path=path,goal=request,source=b"".join(lines[first:end]).decode())
    if len(data)>size:
        body["excerpt"]=dict(first=first+1,last=end,total=len(lines))
    project_sol._check_packet(canonical(body))
    return canonical(body)
