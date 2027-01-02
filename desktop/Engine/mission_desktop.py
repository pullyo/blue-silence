"""Native app bridge for v2 missions. No model transport before exact user approval."""
import json
import fcntl
import shutil
import uuid
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

from ownerchef import next_mission as m, next_check, codex_sol, studio_tasks
from ownerchef.real_document import canonical,digest

def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>8*1024*1024:
        raise ValueError('MISSION_DESKTOP_STATE')
    return json.loads(path.read_bytes())

def save(path,row):
    if path.is_symlink():raise ValueError('MISSION_DESKTOP_STATE')
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(canonical(row));f.flush();os.fsync(f.fileno())
    os.replace(f.name,path)

def execute(work,action,cfg,approve,send,*,model=None,verify=None,preflight=None):
    work=Path(work).resolve(strict=True)
    lock=os.open(work/'mission-desktop.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            r=dict(status='MISSION_ACTIVE_ELSEWHERE',reason='다른 프로세스에서 미션을 실행 중입니다.')
            send(dict(event='mission_result',**r));return r
        return _execute(work,action,cfg,approve,send,model=model,verify=verify,preflight=preflight)
    finally:os.close(lock)

def _execute(work,action,cfg,approve,send,*,model=None,verify=None,preflight=None):
    work=Path(work).resolve(strict=True);root=Path(cfg['root']).resolve(strict=True)
    if not root.is_dir() or work==root or root in work.parents or work in root.parents:
        raise ValueError('MISSION_SEPARATE_OUTPUT')
    locked={k:cfg[k] for k in ('root','request','jobs','budget','missionInput','missionReviewRepair')}
    locked['root']=str(root)
    locked['missionNodePath']=cfg.get('missionNodePath')
    locked['missionCodexPath']=cfg.get('missionCodexPath')
    if locked['missionNodePath'] is not None:
        n=Path(locked['missionNodePath'])
        if not n.is_absolute() or n.name!='node' or not n.is_file() or not os.access(n,os.X_OK):raise ValueError('MISSION_NODE_EXECUTABLE')
    if type(locked['jobs']) is not int or not 1<=locked['jobs']<=8 or type(locked['budget']) is not int or not 2<=locked['budget']<=512 or type(locked['missionReviewRepair']) is not bool or type(locked['missionInput']) is not str or len(locked['missionInput'].encode())>512000:
        raise ValueError('MISSION_DESKTOP_CONFIG')
    config=work/'mission-config.json';scopefile=work/'mission-scope.json';planfile=work/'mission-plan.json';planmeta=work/'mission-plan-meta.json';draftfile=work/'mission-draft.json';objectivefile=work/'mission-objective.json';out=work/'mission'
    transport=None
    frozen=None
    approved_node=None
    def project_ok():
        if frozen is None or next_check.project_fingerprint(root)!=frozen:
            raise ValueError('MISSION_DESKTOP_STALE_PLAN_OR_SOURCE')
    def required_tests(value):
        return sorted({test for r in value['requirements'] for test in r['tests']})
    def check_environment(value):
        project_ok()
        nonlocal approved_node
        check=(preflight or next_check.preflight)
        if preflight is not None:
            ready=check(root,required_tests(value),node=locked['missionNodePath'])
        else:
            selected=locked['missionNodePath'] or shutil.which('node')
            if not selected:raise ValueError('NODE_REQUIRED')
            exe=Path(selected).resolve(strict=True)
            if exe.name!='node' or not exe.is_file() or not os.access(exe,os.X_OK):raise ValueError('NODE_EXECUTABLE_INVALID')
            tag=next_check.hash_file(exe)
            if approved_node!=(str(exe),tag):
                if not gate('mission_node',dict(executable=str(exe),sha256=tag,warning='Execute the trusted local Node binary to inspect its version before any model calls.')):
                    raise ValueError('MISSION_NODE_TRUST_NOT_APPROVED')
                approved_node=(str(exe),tag)
            if next_check.hash_file(exe)!=tag:raise ValueError('MISSION_NODE_TRUST_CHANGED')
            ready=check(root,required_tests(value),node=str(exe),expected_toolchain_sha256=tag)
            if ready.get('toolchain_sha256')!=tag:raise ValueError('MISSION_NODE_TRUST_CHANGED')
        if not isinstance(ready,dict) or ready.get('status')!='READY':raise ValueError('MISSION_PREFLIGHT_NOT_READY')
        project_ok()
        return ready
    def bound_preflight(r,tests,node=None):
        # Re-confirm the already approved executable and exact readiness evidence.
        actual=check_environment(dict(requirements=[dict(tests=tests)]))
        if actual!=environment:raise ValueError('MISSION_PREFLIGHT_CHANGED')
        return actual
    def gate(stage,payload):
        return not studio_tasks.stopped() and approve(stage,payload) and not studio_tasks.stopped()
    def external(role,packet):
        nonlocal transport
        try:
            project_ok()
            if studio_tasks.stopped():raise ValueError('MISSION_STOP_BEFORE_SEND')
        except ValueError as exc:
            failure=codex_sol.Failure(str(exc));failure.failure_kind='NOT_DISPATCHED';raise failure from exc
        label=json.loads(packet).get('task_id',json.loads(packet).get('id','planner'))
        send(dict(event='started',path=label,role=role,model='codex'))
        try:
            answer,receipt=(model or transport)(role,packet)
        except BaseException:
            send(dict(event='failed',path=label,role=role,model='codex'));raise
        send(dict(event='returned',path=label,role=role,model='codex'))
        return answer,receipt
    def transfer(role,packet):
        nonlocal transport
        project_ok()
        if not gate('mission_send',dict(model=codex_sol.MODEL,role=role,packet_sha256=digest(packet),packet=json.loads(packet),destination='OpenAI Codex using existing ChatGPT login')):
            return False
        if model is None and transport is None:
            candidate=codex_sol.CodexTransport(executable=locked['missionCodexPath'],source=root)
            if not gate('mission_executable',dict(executable=str(candidate.executable),sha256=candidate.executable_sha256,
                         warning='Only approve a trusted official Codex CLI. This executable can access your local account and files.')):
                return False
            candidate.authenticate()
            transport=candidate
        project_ok()
        return not studio_tasks.stopped()
    def freeze_plan(plan):
        project_ok()
        save(planfile,dict(plan=plan,plan_sha256=digest(canonical(plan)),project_sha256=frozen))
    def load_plan():
        if planfile.exists():
            row=read(planfile)
            if 'plan' in row:
                plan=row['plan'];meta={k:row[k] for k in ('plan_sha256','project_sha256')}
            else:
                plan=row;meta=read(planmeta)
        elif setup.get('plan') is not None:
            plan=setup['plan'];meta=dict(plan_sha256=digest(canonical(plan)),project_sha256=frozen)
        else:raise ValueError('MISSION_DESKTOP_PLAN_MISSING')
        if meta!=dict(plan_sha256=digest(canonical(plan)),project_sha256=frozen):
            raise ValueError('MISSION_DESKTOP_STALE_PLAN_OR_SOURCE')
        return plan
    def plan_exists():
        return planfile.exists() or setup.get('plan') is not None
    def load_scope():
        return setup.get('scope') if setup.get('scope') is not None else read(scopefile)
    def empty_initialization():
        if (out/'mission.json').exists():return False
        if out.exists():
            # Only pre-journal initialization artifacts are eligible, never candidates.
            if out.is_symlink() or not out.is_dir():return False
            for child in out.iterdir():
                if child.is_symlink() or (child.name=='blobs' and (not child.is_dir() or any(child.iterdir()))) or child.name not in ('blobs','lock'):return False
        return True
    def can_reset():
        if not empty_initialization():return False
        for journal_file in (draftfile,objectivefile):
            if not journal_file.exists():continue
            state=read(journal_file)
            if state.get('calls') or state.get('inflight'):return False
        return True
    setup={}
    def objective_count():
        return len(read(objectivefile).get('calls',[])) if objectivefile.exists() else 0

    def result(status,reason=None):
        r=dict(status=status,reason=reason,can_reset=can_reset(),total_budget=locked['budget'])
        draft=read(draftfile) if draftfile.exists() else {}
        draft_planning=len(draft.get('calls',[]));planning=draft_planning+objective_count()
        r.update(planning_calls=planning,execution_budget=locked['budget']-planning,selection_locked=bool(draft_planning or draft.get('inflight')))
        if objectivefile.exists():
            objective=read(objectivefile).get('result',{})
            r['objective_unresolved']=objective.get('unresolved',[])
        if setup.get('scope') is not None or scopefile.exists():
            scope=draft.get('selected_scope') if (draft_planning or draft.get('inflight')) else load_scope();r['scope']=scope
        if plan_exists() and frozen is not None:
            plan=load_plan();tasks,req,waves=m.validate(plan)
            r.update(plan=dict(goal=plan['goal'],requirements=list(req.values()),tasks=list(tasks.values()),waves=waves,sha256=digest(canonical(plan))),minimum_execution_calls=2*len(tasks))
        usage_rows=[x.get('receipt') for x in draft.get('answers',{}).values()]
        if objectivefile.exists():usage_rows.append(read(objectivefile).get('receipt'))
        all_calls=planning
        if out.exists() and (out/'mission.json').exists():
            r['progress']=m.inspect_status(out)
            journal=m.read_json(out)
            all_calls+=len(journal.get('calls',[]))
            usage_rows.extend(c.get('receipt') for c in journal.get('calls',[]))
            r['status']=journal['status'] if journal['status']!='RUNNING' else 'INTERRUPTED';r['reason']=reason or journal.get('reason')
            if journal['status']=='PASSED':
                expected=journal.get('verification',{}).get('changes')
                candidate=out/('candidate-r1' if journal.get('revision') else 'candidate')
                observed={}
                valid=candidate.is_dir() and not candidate.is_symlink() and journal.get('artifact')==str(candidate) and isinstance(expected,dict)
                if valid:
                    for path in candidate.rglob('*'):
                        if path.is_symlink():valid=False;break
                        if path.is_file():observed[path.relative_to(candidate).as_posix()]=digest(path.read_bytes())
                if valid:
                    try:
                        proof=journal.get('preflight',{})
                        if preflight is not None:
                            valid=preflight(root,required_tests(load_plan()),node=locked['missionNodePath'])==proof
                        else:
                            executable=Path(proof['executable'])
                            valid=(next_check.hash_file(executable)==proof['toolchain_sha256']
                                   and next_check.dependency_manifest(root)==proof['dependency_sha256'])
                    except (ValueError,OSError,KeyError,TypeError):valid=False
                if not valid or observed!=expected or next_check.project_fingerprint(root)!=journal['project_base']:
                    r.update(status='COPY_CHANGED',reason='검증 후 원본, 의존성, 도구 또는 사본이 변경되었습니다.')
                else:r['artifact']=str(candidate)
        valid_usage=[x['usage'] for x in usage_rows if isinstance(x,dict) and codex_sol.valid_usage(x.get('usage'))]
        if valid_usage:r['usage']={key:sum(x[key] for x in valid_usage) for key in ('input_tokens','output_tokens','cached_input_tokens')}
        r['usage_missing']=all_calls-len(valid_usage)
        send(dict(event='mission_result',**r));return r
    if out.is_symlink():raise ValueError('MISSION_DESKTOP_STATE')
    if action=='mission-reset':
        if not can_reset():raise ValueError('MISSION_RESET_RECORDED_CALLS')
        archive=work/('mission-draft-archive-'+uuid.uuid4().hex)
        archive.mkdir(mode=0o700)
        for path in (scopefile,planfile,planmeta,draftfile,objectivefile,out,config):
            if path.exists():os.replace(path,archive/path.name)
        send(dict(event='mission_result',status='MISSION_RESET',can_reset=False));return dict(status='MISSION_RESET')
    if action=='mission-prepare':
        if config.exists():raise ValueError('MISSION_DESKTOP_ALREADY_PREPARED')
        if any(p.exists() for p in (scopefile,planfile,planmeta,draftfile,objectivefile,out)):raise ValueError('MISSION_DESKTOP_INCOMPLETE_SETUP')
        value=json.loads(locked['missionInput'])
        if not isinstance(value,dict):raise ValueError('MISSION_DESKTOP_INPUT')
        frozen=next_check.project_fingerprint(root)
        setup=dict(configuration=locked,project_sha256=frozen)
        if set(value)=={'goal','objective'} and value['objective'] is True:
            if type(value['goal']) is not str or not value['goal'].strip() or len(value['goal'].encode())>1500:raise ValueError('MISSION_OBJECTIVE_GOAL')
            if locked['budget']<4:raise ValueError('MISSION_INSUFFICIENT_CALL_BUDGET')
            setup['objective']=value['goal'];project_ok();save(config,setup)
            return result('MISSION_OBJECTIVE_REVIEW')
        if 'tasks' in value:
            tasks,req,waves=m.validate(value)
            if 2*len(tasks)>locked['budget']:raise ValueError('MISSION_INSUFFICIENT_CALL_BUDGET')
            setup['plan']=value
            project_ok();save(config,setup)
            return result('MISSION_PLANNED')
        if not isinstance(value.get('requirements'),list):raise ValueError('MISSION_DESKTOP_INPUT')
        if all(isinstance(r,dict) and 'paths' in r for r in value['requirements']):
            spec=value;status='EXPLICIT_SCOPE'
        else:
            report=m.discover(root,value);spec=report['suggested_spec'];status=report['status']
        if any(not isinstance(r,dict) or not isinstance(r.get('paths'),list) for r in spec['requirements']):
            raise ValueError('MISSION_DESKTOP_INPUT')
        if any(not r['paths'] for r in spec['requirements']):
            setup['scope']=dict(status='SCOPE_INCOMPLETE',spec=spec)
            project_ok();save(config,setup)
            return result('MISSION_SCOPE_INCOMPLETE','일부 요구사항의 관련 파일을 찾지 못했습니다.')
        minimum=len(spec['requirements'])+2*sum(len(r['paths']) for r in spec['requirements'])
        # Broad suggestions can overlap or exceed the budget. Strict validation is deferred to selection.
        setup['scope']=dict(status=status,spec=spec,minimum_total_calls=minimum)
        project_ok();save(config,setup)
        return result('MISSION_SCOPE_REVIEW')
    if not config.exists():
        if action=='mission-status':
            return result('MISSION_INCOMPLETE_SETUP','미션 설정이 완료되지 않았습니다. 안전하게 다시 설정하세요.')
        raise ValueError('MISSION_DESKTOP_STATE')
    setup=read(config)
    if 'configuration' not in setup:
        legacy=setup.copy();legacy.setdefault('missionCodexPath',None)
        if legacy!=locked:raise ValueError('MISSION_DESKTOP_CONFIGURATION_CHANGED')
        # Legacy drafts lack the source fingerprint needed for safe resume.
        if not planfile.exists() or not planmeta.exists():
            return result('MISSION_INCOMPLETE_SETUP','이전 버전의 계획 원본 확인 기록이 없습니다. 새 미션을 만들어 주세요.')
        frozen=read(planmeta)['project_sha256'];setup={}
    else:
        if setup['configuration']!=locked:raise ValueError('MISSION_DESKTOP_CONFIGURATION_CHANGED')
        frozen=setup['project_sha256']
    if action=='mission-status':
        if out.exists() and (out/'mission.json').exists():
            return result(m.read_json(out)['status'])
        if out.exists() and not empty_initialization():
            return result('MISSION_INCOMPLETE_SETUP','미션 초기화 기록이 불완전합니다. 이전 호출을 반복하지 않습니다.')
        if draftfile.exists() and read(draftfile).get('inflight'):return result('MISSION_DRAFT_UNCERTAIN')
        if objectivefile.exists() and read(objectivefile).get('inflight'):return result('MISSION_OBJECTIVE_UNCERTAIN')
        if next_check.project_fingerprint(root)!=frozen:return result('MISSION_STALE_SOURCE','원본이 변경되었습니다. 실행하지 않습니다.')
        if plan_exists():return result('MISSION_PLANNED')
        if setup.get('scope') is not None or scopefile.exists():
            return result('MISSION_SCOPE_REVIEW' if load_scope()['status']!='SCOPE_INCOMPLETE' else 'MISSION_SCOPE_INCOMPLETE')
        if setup.get('objective'):
            if objectivefile.exists() and read(objectivefile).get('result',{}).get('unresolved'):return result('MISSION_OBJECTIVE_UNRESOLVED')
            return result('MISSION_OBJECTIVE_REVIEW')
        return result('MISSION_INCOMPLETE_SETUP','미션 설정이 완료되지 않았습니다.')
    if action=='mission-objective':
        from ownerchef import mission_objective
        project_ok()
        goal=setup.get('objective')
        if not goal:raise ValueError('MISSION_OBJECTIVE_GOAL')
        if scopefile.exists():return result('MISSION_SCOPE_REVIEW')
        state=read(objectivefile) if objectivefile.exists() else dict(calls=[],inflight=None,answer=None,receipt=None)
        if state.get('inflight'):return result('MISSION_OBJECTIVE_UNCERTAIN','이전 목표 계획 요청은 미확정입니다.')
        if state.get('result',{}).get('unresolved'):return result('MISSION_OBJECTIVE_UNRESOLVED','확인되지 않은 목표 범위가 남아 있습니다.')
        def objective_preflight(r,tests,node=None):
            return check_environment(dict(requirements=[dict(tests=tests)]))
        def objective_gate(role,packet):
            if state.get('answer') is not None:
                return state.get('packet_sha256')==digest(packet)
            return transfer(role,packet)
        def objective_model(role,packet):
            tag=digest(packet)
            if state.get('answer') is not None:
                if state.get('packet_sha256')!=tag:raise ValueError('MISSION_OBJECTIVE_STALE_SCOPE')
                return state['answer'],state['receipt']
            state.update(inflight=tag,packet_sha256=tag);state['calls'].append(tag);save(objectivefile,state)
            try:answer,receipt=external(role,packet)
            except codex_sol.Failure as exc:
                if getattr(exc,'failure_kind',None)=='NOT_DISPATCHED':
                    state['inflight']=None;state['calls'].pop();save(objectivefile,state)
                raise
            if not codex_sol.receipt_ok(receipt,tag,message=answer):raise ValueError('MISSION_OBJECTIVE_UNBOUND_RECEIPT')
            state.update(answer=answer,receipt=receipt,inflight=None);save(objectivefile,state)
            return answer,receipt
        try:proposal=mission_objective.draft(root,goal,objective_model,objective_gate,node=locked['missionNodePath'],preflight=objective_preflight)
        except (ValueError,OSError,RuntimeError) as exc:
            return result('MISSION_OBJECTIVE_UNCERTAIN' if state.get('inflight') else 'MISSION_OBJECTIVE_REVIEW',str(exc)[:160])
        if proposal['status']=='PAUSED':return result('MISSION_OBJECTIVE_REVIEW','외부 전송 승인 보류')
        state['result']=proposal;save(objectivefile,state)
        if proposal['unresolved'] or not proposal['suggested_spec']['requirements']:
            return result('MISSION_OBJECTIVE_UNRESOLVED','목표의 누락 가능성이 있어 실행하지 않습니다.')
        spec=proposal['suggested_spec']
        minimum=objective_count()+len(spec['requirements'])+2*sum(len(r['paths']) for r in spec['requirements'])
        project_ok();save(scopefile,dict(status='OBJECTIVE_SCOPE_REVIEW',spec=spec,minimum_total_calls=minimum))
        return result('MISSION_SCOPE_REVIEW')
    if action=='mission-draft':
        if plan_exists():return result('MISSION_PLANNED')
        project_ok()
        scope=load_scope()
        if scope['status']=='SCOPE_INCOMPLETE':raise ValueError('MISSION_SCOPE_INCOMPLETE')
        spec=scope['spec']
        prior=read(draftfile) if draftfile.exists() else None
        if prior and prior.get('inflight'):return result('MISSION_DRAFT_UNCERTAIN')
        selection=cfg.get('missionSelection')
        if prior and prior.get('calls'):
            saved_scope=prior.get('selected_scope')
            if saved_scope is None:raise ValueError('MISSION_STALE_SCOPE')
            selected={r['id']:r['paths'] for r in saved_scope['spec']['requirements']}
            if selection is not None and selected!=selection:raise ValueError('MISSION_STALE_SCOPE')
            selection=selected
        if selection is not None:
            if not isinstance(selection,dict) or set(selection)!={r['id'] for r in spec['requirements']}:
                raise ValueError('MISSION_SELECTION_INVALID')
            for r in spec['requirements']:
                chosen=selection[r['id']]
                if not isinstance(chosen,list) or not chosen or not all(isinstance(x,str) for x in chosen) or len(set(chosen))!=len(chosen) or not set(chosen)<=set(r['paths']):
                    raise ValueError('MISSION_SELECTION_OUTSIDE_SCOPE')
            spec=dict(goal=spec['goal'],requirements=[dict(r,paths=selection[r['id']]) for r in spec['requirements']])
        skeleton,owners,packets,order=m.draft_packets(root,spec)
        scope=dict(scope,spec=spec,minimum_total_calls=objective_count()+len(order)+2*len(skeleton['tasks']))
        if scope['minimum_total_calls']>locked['budget']:return result('MISSION_SCOPE_REVIEW','선택 파일이 전체 호출 한도를 초과합니다.')
        project_ok()
        scope_tag=digest(canonical([spec,packets and {k:digest(v) for k,v in packets.items()},frozen]))
        if not gate('mission_scope',dict(scope=scope,scope_sha256=scope_tag)):
            return result('MISSION_SCOPE_REVIEW','범위 승인 보류')
        project_ok()
        environment=check_environment(spec)
        project_ok()
        state=prior if prior and prior.get('calls') else dict(scope_sha256=scope_tag,selected_scope=scope,inflight=None,calls=[],answers={})
        if state['scope_sha256']!=scope_tag:raise ValueError('MISSION_STALE_SCOPE')
        if state['inflight']:return result('MISSION_DRAFT_UNCERTAIN','이전 계획 호출의 결과가 미확정입니다. 자동 재전송하지 않습니다.')
        save(draftfile,state)
        def draft_gate(role,packet):
            project_ok()
            if studio_tasks.stopped():return False
            if digest(packet) in state['answers']:return True
            if objective_count()+len(state['calls'])+2*len(skeleton['tasks'])>=locked['budget']:return False
            return transfer(role,packet)
        def draft_model(role,packet):
            tag=digest(packet)
            if tag in state['answers']:
                a=state['answers'][tag];return a['answer'],a['receipt']
            project_ok()
            if studio_tasks.stopped():raise ValueError('MISSION_STOP_BEFORE_SEND')
            state['inflight']=tag;state['calls'].append(tag);save(draftfile,state)
            try:answer,receipt=external(role,packet)
            except codex_sol.Failure as exc:
                if getattr(exc,'failure_kind',None)=='NOT_DISPATCHED':
                    state['inflight']=None;state['calls'].pop()
                    state.setdefault('not_dispatched',[]).append(tag);save(draftfile,state)
                raise
            if not codex_sol.receipt_ok(receipt,tag,complete=True,message=answer):
                raise ValueError('MISSION_DRAFT_RECEIPT')
            state['answers'][tag]=dict(answer=answer,receipt=receipt);state['inflight']=None;save(draftfile,state)
            project_ok()
            return answer,receipt
        try:plan=m.draft(root,spec,draft_model,draft_gate,preflight=bound_preflight,node=locked['missionNodePath'])
        except (ValueError,OSError,RuntimeError) as exc:
            if state.get('inflight'):return result('MISSION_DRAFT_UNCERTAIN',str(exc)[:160])
            if next_check.project_fingerprint(root)!=frozen:return result('MISSION_STALE_SOURCE',str(exc)[:160])
            return result('MISSION_SCOPE_REVIEW',str(exc)[:160])
        freeze_plan(plan)
        return result('MISSION_PLANNED')
    if action not in ('mission-start','mission-resume','mission-repair','mission-retry'):
        raise ValueError('MISSION_DESKTOP_ACTION')
    plan=load_plan();tasks,req,waves=m.validate(plan)
    project_ok()
    planning=objective_count()+(len(read(draftfile)['calls']) if draftfile.exists() else 0)
    budget=locked['budget']-planning
    resume=action!='mission-start'
    if not resume and out.exists() and not (out/'mission.json').exists():
        if not empty_initialization():raise ValueError('MISSION_DESKTOP_RUN_STATE')
        os.replace(out,work/('mission-init-archive-'+uuid.uuid4().hex))
    if out.exists()!=resume:raise ValueError('MISSION_DESKTOP_RUN_STATE')
    retry=cfg.get('missionRetryTask') if action=='mission-retry' else None
    if action=='mission-retry' and not isinstance(retry,str):raise ValueError('MISSION_RETRY_TASK_REQUIRED')
    if not gate('mission_plan',dict(action=action,manifest=plan,plan_sha256=digest(canonical(plan)),planning_calls=planning,
                                  execution_budget=budget,maximum_concurrent=locked['jobs'],retry_task=retry,
                                  warning='The previous uncertain call may already have been billed.' if retry else None)):
        return result('MISSION_PLANNED' if not resume else m.read_json(out)['status'],'실행 승인 보류')
    project_ok()
    environment=check_environment(plan)
    project_ok()
    def check(root,candidate,plan):
        if not gate('mission_test',dict(candidate=str(candidate),root=str(root),plan_sha256=digest(canonical(plan)),checks=['TypeScript','Node tests','Next.js build'],warning='Project tests run with current user permissions on a temporary copy; no OS sandbox.')):
            return dict(status='BLOCKED',checks={})
        return (verify or (lambda r,c,p:next_check.check(SimpleNamespace(root=r,candidate=c,trust_project=True,diagnostic=False,browser=False,mission=True,node=approved_node[0] if approved_node else locked['missionNodePath'],expected_toolchain_sha256=approved_node[1] if approved_node else None))))(root,candidate,plan)
    row=m.run(root,out,plan,external,transfer,check,budget=budget,jobs=locked['jobs'],resume=resume,repair=action=='mission-repair',
              review_repair=locked['missionReviewRepair'],retry_uncertain=retry,node=locked['missionNodePath'],preflight=bound_preflight,on_checkpoint=lambda view:send(dict(event='mission_progress',progress=view)))
    return result(row['status'],row.get('reason'))
