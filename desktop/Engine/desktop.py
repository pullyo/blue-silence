"""Studio's local, line-delimited adapter to the vendored P4 engine."""
import difflib
import fcntl
import json
import os
import tempfile
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parent))
from ownerchef import studio_tasks, project_sol, flow, flow_cli, project_cake, model_connections, setup_wizard as setup
from ownerchef.real_document import canonical, digest

lock = threading.Lock()


def emit(frame):
    with lock:
        print(json.dumps(frame,ensure_ascii=True),flush=True)


def ask(stage, payload):
    token = secrets.token_hex(16)
    if studio_tasks.stopped():
        return False
    emit(dict(event="prompt",stage=stage,token=token,payload=payload))
    # A response is only good for this prompt, in this process.
    return sys.stdin.readline(100).strip() == token and not studio_tasks.stopped()


def run(cfg, out, model, approve, send, resume):
    def report(role,body):
        if studio_tasks.stopped():
            raise ValueError("CANCELLED")
        label=body.get("path") or ("AI 작업 분해" if role=="planner" else "통합 검수")
        event=dict(role=role,path=label,model="codex" if role=="upgrade" else cfg.get(role,"codex"))
        send(dict(event="started",**event))
        try:
            result=model(role,body)
        except Exception:
            send(dict(event="failed",**event))
            raise
        send(dict(event="returned",**event))
        return result

    def gate(stage,info):
        context={key:cfg.get(key,"codex") for key in ("worker","review")}
        if stage=="send_planner":
            context["planner"]=cfg["planner"]
        if stage=="send_upgrade":
            context["worker"]="codex"
        return approve(stage,dict(models=context,details=info))

    plan=None
    paths=cfg["files"]
    if cfg.get("planner","off")!="off":
        if not 3<=cfg["budget"]<=100:
            raise ValueError("계획·개발·검수에 최소 3회가 필요합니다.")
        project=project_cake.load_project(cfg["root"],large=True)
        packet=studio_tasks.planner_input(project,cfg["request"],paths,limit=5600 if cfg["planner"]=="local" else 11000)
        key=digest(canonical([project.snapshot_sha256,packet,cfg]))
        cached=out.parent/"decomposition.json"
        with (out.parent/"decomposition.lock").open("a") as planner_lock:
            fcntl.flock(planner_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            reservation=out.parent/"decomposition.reserved.json"
            if reservation.exists():
                reserved=json.loads(reservation.read_bytes())
                if reserved != {"key":key,"calls":1}:
                    raise ValueError("STALE_PLANNER_RESERVATION")
                if not cached.is_file():
                    return {"status":"HOLD","reason":"PLANNER_UNCERTAIN_RESERVATION"}
            if cached.exists():
                plan=json.loads(cached.read_bytes())
                if plan["key"]!=key:
                    raise ValueError("STALE_PLANNER")
                studio_tasks.validate(packet,{"tasks":[dict(path=k,**v) for k,v in plan["tasks"].items()]})
            else:
                if resume and out.exists():
                    raise ValueError("MISSING_PLANNER")
                prepared=out.parent/"decomposition.prepared.json"
                if prepared.exists():
                    if json.loads(prepared.read_bytes()) != {"key":key}:
                        raise ValueError("STALE_PLANNER_PREPARATION")
                elif resume:
                    # A pre-hardening interrupted run has no pre-dispatch
                    # checkpoint. Do not guess that the planner never ran.
                    return {"status":"HOLD","reason":"PLANNER_LEGACY_UNCERTAIN"}
                else:
                    with prepared.open("xb") as f:
                        f.write(canonical({"key":key}))
                        f.flush()
                        os.fsync(f.fileno())
                if not gate("send_planner",packet):
                    return {"status":"CANCELLED" if studio_tasks.stopped() else "PAUSED"}
                # Persist budget consumption before any model dispatch. The marker
                # remains when the result is unknown: automatic replay is forbidden.
                with reservation.open("xb") as f:
                    f.write(canonical({"key":key,"calls":1}))
                    f.flush()
                    os.fsync(f.fileno())
                result=report("planner",packet)
                value,receipt=result if isinstance(result,tuple) else (result,None)
                if cfg["planner"]=="codex" and not project_sol._receipt_ok(receipt,digest(canonical(packet)),complete=True):
                    raise ValueError("UNVERIFIED_PLANNER")
                plan=dict(tasks=studio_tasks.validate(packet,value),snapshot=project.snapshot_sha256,key=key,
                          provider=cfg["planner"],receipt=receipt)
                with tempfile.NamedTemporaryFile(dir=cached.parent,delete=False) as f:
                    f.write(canonical(plan))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(f.name,cached)
        paths=sorted(plan["tasks"])
    return flow.run(Path(cfg["root"]),out,cfg["request"],paths,cfg.get("tests") or None,
                    decomposition=plan,step_up=cfg.get("stepUp",False),
                    model=report,approve=gate,backend="studio",structured_review=True,
                    role_backends={k:cfg[k] for k in ("worker","review")},
                    memory=out.parents[2]/"memory" if cfg.get("memory") else None,
                    jobs=cfg["jobs"],budget=cfg["budget"],rounds=3,large=True,resume=resume and out.exists())


def checked_patch(out, root, tag):
    row=flow.accepted_status(out,flow.read_state(out))
    contract=row["contract"]
    plan=contract["plan"]
    if (row["status"]!="ACCEPTED" or row["candidate_sha256"]!=tag or
        str(root.resolve())!=contract["root"] or not row["reviews"] or
        not all(r["accepted"] for r in row["reviews"])):
        raise ValueError("승인된 검증 사본과 일치하지 않습니다.")
    source=project_cake.load_project(root,large=True)
    if source.snapshot_sha256!=plan["snapshot_sha256"]:
        raise ValueError("원본 변경 감지 · 기존 계획을 적용할 수 없습니다.")
    changes=[]
    for name in plan["targets"]:
        if not re.fullmatch(r"[\w./-]+\.(py|js|ts)",name) or ".." in Path(name).parts or name not in source.files:
            raise ValueError("지원하지 않는 적용 경로")
        original=source.files[name]
        updated=(Path(row["artifact"])/name).read_bytes()
        if not all(v.endswith(b"\n") and b"\0" not in v for v in (original,updated)):
            raise ValueError("자동 반영은 개행으로 끝나는 텍스트만 지원합니다.")
        diff="".join(difflib.unified_diff(original.decode().splitlines(True),updated.decode().splitlines(True),
                                         fromfile="a/"+name,tofile="b/"+name))
        if not diff:
            raise ValueError("비어 있는 변경")
        changes.append(dict(path=name,diff=diff))
    return changes


def apply(out,root,tag,approve):
    changes=checked_patch(out,root,tag)
    patch="".join(c["diff"] for c in changes).encode()
    def git(*options):
        subprocess.run(["/usr/bin/git","apply","--whitespace=nowarn",*options,"-"],
                       cwd=root,check=True,input=patch,stdout=subprocess.DEVNULL)
    git("--check")
    if not approve("apply",dict(root=str(root),candidate=tag,changes=changes)):
        return False
    if changes!=checked_patch(out,root,tag):
        raise ValueError("변경 내용 불일치")
    git()
    return True


def adapter(cfg,work):
    routes={}
    pairs=[("worker","code"),("review","reasoning")]
    if cfg.get("planner","off")!="off":
        pairs.append(("planner","reasoning"))
    if cfg.get("stepUp"):
        pairs.append(("upgrade","code"))
    for role,local in pairs:
        selected="codex" if role=="upgrade" else cfg[role]
        if selected=="codex":
            state=work/"state"
            if setup.load_settings(state) is None:
                settings=dict(schema=setup.SCHEMA,language="ko",models={r:dict(backend="disabled") for r in setup.ROLES},
                              workspace=None,project_policy="approved-copy",network_enabled=False,automatic_api_fallback=False)
                setup.save_settings(state,settings,expected=None)
            binary=shutil.which("codex")
            if not binary:
                raise ValueError("Codex CLI를 찾지 못했습니다.")
            model_connections.connect_codex(state,binary,"gpt-6.2-sol",activate=True)
        elif selected=="local" and cfg["profile"]:
            state=Path(cfg["profile"]).resolve(strict=True)
            if not setup.local_config_for(state,local):
                raise ValueError("로컬 모델 설정이 필요합니다.")
        else:
            raise ValueError("개발·검수 모델 설정을 확인하세요.")
        setup.require_project_execution(state)
        binding=digest(canonical(setup.load_settings(state)))
        routes[role]=flow_cli.adapter(SimpleNamespace(root=cfg["root"],state=state,backend=selected,profile_binding=binding))
    return lambda role,body: routes[role]("worker" if role=="upgrade" else role,body)


def recover(out):
    # A stale in-flight marker is never permission to repeat a call.
    with (out/"lock").open("rb") as handle:
        fcntl.flock(handle,fcntl.LOCK_SH|fcntl.LOCK_NB)
        row=flow.accepted_status(out,flow.read_state(out))
        if row["status"] in {"PLANNED","RUNNING","PROPOSAL_RETRY","PROPOSED","WAITING_TEST","TESTED","ESCALATION_PENDING","REPAIR","REVIEWED"}:
            return row | dict(status="INTERRUPTED",reason="이전 실행이 중단됐습니다. 미확정 모델 호출이 있으면 재개를 보류합니다.")
        return row


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    action=sys.argv[2]
    cfg=json.loads(sys.stdin.readline())
    if action.startswith("mission-"):
        import mission_desktop
        mission_desktop.execute(work,action,cfg,ask,emit)
        return
    out=work/"flow"
    root=Path(cfg["root"]).resolve(strict=True)
    if action=="apply":
        if apply(out,root,cfg["candidate"],ask):
            emit(dict(event="result",status="APPLIED"))
            return
    elif action in ("run","resume"):
        frozen=work/"studio.json"
        if action=="run":
            with frozen.open("xb") as f:
                f.write(canonical(cfg))
        elif canonical(cfg)!=frozen.read_bytes():
            raise ValueError("재개 설정이 변경되었습니다.")
        result=run(cfg,out,adapter(cfg,work),ask,emit,action=="resume")
        if not out.exists():
            emit(dict(event="result",status=result["status"],reason=result.get("reason")))
            return
    elif action=="status" and not out.exists():
        uncertain = (work/"decomposition.reserved.json").exists() and not (work/"decomposition.json").exists()
        emit(dict(event="result",status="HOLD" if uncertain else "INTERRUPTED",
                  reason="PLANNER_UNCERTAIN_RESERVATION" if uncertain else "중단된 계획입니다. 미확정 계획 호출은 재전송하지 않습니다."))
        return
    elif action!="status":
        raise ValueError("잘못된 작업")
    row=recover(out)
    emit(dict(event="result",status=row["status"],candidate=row.get("candidate_sha256"),reason=row.get("reason")))


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        if studio_tasks.stopped() and "UNVERIFIED" not in str(exc):
            emit(dict(event="result",status="CANCELLED"))
            sys.exit(0)
        emit(dict(event="error",reason=str(exc)[:600]))
        sys.exit(1)
