"""Short local-only onboarding. Projects are selected explicitly in /work."""
import copy
import os
from pathlib import Path
import shutil
import sys

from . import setup_wizard as S
from .codex_sol import MODEL
from .visual.setup_language import LANGUAGE_OPTIONS, LANGUAGE_CODES

class Cancelled(Exception):
    pass


def _canonical_codex(which):
    detected=which('codex')
    if not detected:
        raise ValueError('Codex executable not found on PATH.')
    return Path(S._path(detected,directory=False)).resolve(strict=True)


def _require_same_codex(exe,which):
    if Path(S._path(str(exe),directory=False)).resolve(strict=True)!=exe or _canonical_codex(which)!=exe:
        raise ValueError('Codex executable changed or does not match the installed Codex on PATH; select again.')


def _ask(ask,label,default=''):
    value=ask(label+(f' [{default}]' if default else '')+' > ')
    if value is None or value.strip().casefold() in {'quit','exit','back','취소','キャンセル','終了'}:
        raise Cancelled
    return S._plain(value.strip(),4096) or default


def run(state, *, ask=input, say=print, which=shutil.which, cwd=None, interactive=None):
    from .visual.setup import SetupView
    previous=S.load_settings(state)
    if interactive is None:
        interactive=ask is input and say is print and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('TERM') not in (None,'dumb')
    view=SetupView(say,interactive=interactive)
    language=(previous or {}).get('language','en')
    def msg(ko,en):return ko if language=='ko' else en
    def choice(label,options,default):
        view.language='ko' if language=='ko' else 'en'
        view.begin()
        try:
            if view.can_choose:
                selected=view.choose(0,label,options,default)
                if selected is None:raise Cancelled
                return selected
        finally:
            view.end()
        for key,text in options:say(f'  {key}. {text}')
        while True:
            selected=_ask(ask,label,default)
            if selected in {key for key,_ in options}:return selected
            say(msg('표시된 선택지를 골라 주세요.','Select a listed option.'))
    try:
        view.header()
        say('Select your language / 언어 선택')
        language=choice('Select your language',[(str(i),label) for i,(_,label) in enumerate(LANGUAGE_OPTIONS,1)],str(LANGUAGE_CODES.index(language)+1))
        language=LANGUAGE_CODES[int(language)-1]
        if language not in ('ko','en'):
            say('Quick setup uses English for this language; your selected language is saved. Advanced setup has localized menus.')
        while True:
            say(msg('사용 목적 선택','Choose how to start'))
            route=choice(msg('시작 방식','Start'),[
                ('1',msg('Codex로 프로젝트 작업 (로컬 모델 불필요)','Codex project work (no local model required)')),
                ('2',msg('모델 없이 모의 실행','Try the offline mock demo (no model)')),
                ('3',msg('고급 설정','Advanced settings'))], '1')
            if route=='3':
                return S.run_wizard(state,ask=ask,say=say,which=which,interactive=interactive,
                                    selected_language=language,generic_setup=True)
            cfg=copy.deepcopy(previous) if previous else {'schema':S.SCHEMA,'language':language,
                    'models':{role:{'backend':'disabled'} for role in S.ROLES},'workspace':None,
                    'project_policy':'plan-only','network_enabled':False,'automatic_api_fallback':False}
            cfg['language']=language
            if route=='1':
                while True:
                    try:
                        exe=_canonical_codex(which)
                        _require_same_codex(exe,which)
                    except (ValueError,OSError,RuntimeError):
                        say(msg('PATH에서 설치된 Codex를 찾을 수 없습니다. 설치하거나 연결을 수정한 뒤 다시 시도하세요.','Codex not found on PATH or executable invalid. Install or reconnect it before retrying.'))
                        action=choice(msg('연결 복구','Connection recovery'),[
                            ('1',msg('다시 확인','Retry detection')),
                            ('2',msg('시작 방식으로 돌아가기','Back to start'))], '2')
                        if action=='2':break
                        continue
                    say(msg('제공자: Codex (OpenAI)','Provider: Codex (OpenAI)'))
                    model=choice(msg('지원 모델 선택','Select supported model'),[
                        ('1',f'{MODEL} · medium'),('2',msg('뒤로','Back'))], '1')
                    if model=='2':
                        action='2';break
                    try:
                        _require_same_codex(exe,which)
                        w=cfg.get('workspace')
                        if w and Path(w['root']).resolve() in (exe,*exe.parents):
                            raise ValueError('Codex executable is inside the configured project.')
                    except (ValueError,OSError,RuntimeError):
                        say(msg('Codex 경로가 바뀌었거나 기존 프로젝트 안에 있습니다. 다시 선택하세요.','Codex path changed or is inside the existing project. Select again.'))
                        action='2';break
                    cfg['models']['code']={'backend':'codex-sol','executable':str(exe),'model':MODEL}
                    say(msg('연결 상태: 로컬 실행 파일 확인됨 · 로그인 및 계정의 모델 접근 권한 미확인.','Connection: installed executable found · login and account model access UNVERIFIED.'))
                    say(f'Executable: {exe}')
                    say(f'Model: {MODEL} / Reasoning effort: medium')
                    say(msg('Codex의 외부 전송은 요청마다 별도 승인합니다. 자동 전환 없음.','Codex external transfer requires separate consent per request. No automatic fallback.'))
                    say(msg('/work에서 프로젝트·출력 위치·실행 정책을 선택하세요. 기존 작업 공간과 다른 모델은 유지됩니다.','Choose project, output and execution policy via /work. Existing workspace and other models are retained.'))
                    action='ready';break
                if action!='ready':continue
            else:
                say(msg('모의 데모는 어떤 모델도 호출하지 않습니다. 콘솔에서 /demo를 입력하세요.','The mock demo calls no model. Enter /demo in the console.'))
                if previous:say(msg('기존 모델·작업 공간·권한은 삭제하지 않습니다.','Existing model profiles, workspace and permissions are retained.'))
            S._validate(cfg)
            say(msg('아직 적용하지 않았습니다.','Nothing has been applied yet.'))
            say(f'Language: {dict(LANGUAGE_OPTIONS)[language]}')
            if _ask(ask,msg('설정을 저장하려면 YES','Type YES to save'))!='YES':raise Cancelled
            if route=='1':
                try:
                    _require_same_codex(exe,which)
                    w=cfg.get('workspace')
                    if w and Path(w['root']).resolve() in (exe,*exe.parents):
                        raise ValueError('Codex executable is inside the configured project.')
                except (OSError,ValueError,RuntimeError):
                    say(msg('Codex 경로가 변경되었습니다. 저장하지 않았습니다. 다시 선택하세요.','Codex executable changed. Nothing saved; select again.'))
                    continue
            S.save_settings(state,cfg,expected=previous)
            say(msg('설정 저장 완료. 모델 연결은 실제 요청 때 확인합니다.','Settings saved. Runtime connectivity is verified only on request.'))
            say(msg('/work로 프로젝트 선택, /demo로 모의 실행, /setup으로 설정 변경','Use /work for projects, /demo for the mock demo, /setup to change settings.'))
            return {'status':'SAVED','settings':cfg}
    except (Cancelled,EOFError,KeyboardInterrupt):
        say(msg('설정 취소 · 기존 설정 유지','Cancelled · settings unchanged'))
        return {'status':'CANCELLED'}


def configure_workspace(state, *, ask, say, cwd=None):
    """Explicit /work admission; no model calls and never create source/output."""
    from .model_connections import require_codex_profile
    from .project_cake import _git, load_project
    previous=S.load_settings(state)
    if not previous or previous.get('workspace') is not None:
        raise ValueError('Workspace setup requires a configured model and an unset workspace.')
    row=previous['models']['code']
    ko=previous['language']=='ko'
    def msg(a,b):return a if ko else b
    def profile():
        if S.load_settings(state)!=previous:
            raise ValueError('STALE_WORK_PROFILE: settings changed; select /work again.')
        if row['backend']=='codex-sol':return Path(require_codex_profile(state)).resolve(strict=True)
        if row['backend']=='local':
            S._local_profile(row,'code')
            return None
        raise ValueError('No active supported code profile. Use /setup.')
    def root_for(value):
        root=Path(S._path(value,directory=True))
        observed=load_project(root).root
        if root!=observed:raise ValueError('Select the exact Git worktree root.')
        if exe is not None and (root==exe or root in exe.parents):
            raise ValueError('Codex executable must be outside the selected project.')
        return root
    def output_for(value,root):
        output=Path(S._path(value,directory=True))
        if output==root or root in output.parents:raise ValueError('Output must be outside the project.')
        return output
    exe=profile()
    suggestion=''
    try:
        current=Path(cwd or Path.cwd()).resolve(strict=True)
        suggestion=str(Path(os.fsdecode(_git(current,'rev-parse','--show-toplevel').rstrip(b'\n'))).resolve(strict=True))
    except (OSError,ValueError,RuntimeError):pass
    try:
        while True:
            try:
                root=root_for(_ask(ask,msg('Git 프로젝트 절대 경로 (quit=취소)','Absolute Git project root (quit=cancel)'),suggestion))
                break
            except (OSError,ValueError,RuntimeError):
                say(msg('존재하는 정확한 Git 작업 트리 루트를 선택하세요.','Select an existing exact Git worktree root.'))
        while True:
            try:
                output=output_for(_ask(ask,msg('기존 출력 폴더 절대 경로 (quit=취소)','Existing absolute output directory (quit=cancel)')),root)
                break
            except (OSError,ValueError,RuntimeError):
                say(msg('프로젝트 밖의 기존 출력 폴더를 선택하세요.','Choose an existing output directory outside the project.'))
        policies={'1':'approved-copy','2':'plan-only','3':'strong-isolation-pending'}
        say(msg('1. 제한 사본 · 수정/테스트 별도 승인 (OS 격리 아님)\n2. 계획만 · 실행 금지\n3. 강한 격리 미구현 · 실행 금지',
                '1. Approved copy · separate edit/test approval (not an OS sandbox)\n2. Plan only · no execution\n3. Strong isolation pending · no execution'))
        while True:
            choice=_ask(ask,msg('실행 정책','Execution policy'), '2')
            if choice in policies:break
            say(msg('표시된 선택지를 골라 주세요.','Select a listed option.'))
        cfg=copy.deepcopy(previous)
        cfg['workspace']={'root':str(root),'output':str(output)}
        cfg['project_policy']=policies[choice]
        S._validate(cfg)
        say(f'Source: {root}\nCopy output: {output}\nPolicy: {cfg["project_policy"]}')
        if _ask(ask,msg('위 작업 공간을 저장하고 작업 세션으로 전환할까요? YES (모델 호출 없음)','Save workspace and enter work session? Type YES (no model call)'))!='YES':
            raise Cancelled
        if profile()!=exe or root_for(str(root))!=root or output_for(str(output),root)!=output:
            raise ValueError('STALE_WORKSPACE: selection changed; select /work again.')
        S.save_settings(state,cfg,expected=previous)
        return cfg
    except (Cancelled,EOFError,KeyboardInterrupt):
        say(msg('작업 공간 설정 취소 · 기존 설정 유지','Workspace setup cancelled; settings unchanged'))
        return None
