"""Offline initial setup. The wizard never logs in, installs, or sends a request.

Local MLX profiles are usable by model adapters; official CLI and API profiles
are configuration only until a separate, permission-aware adapter is ready.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import unicodedata

from .visual.setup_language import LANGUAGE_CODES, LANGUAGE_OPTIONS

ROLES=('chat','code','document','reasoning')
ROLE_LABELS={'chat':'기본 대화','code':'코딩·프로젝트','document':'문서','reasoning':'추론·도구 계획'}
SCHEMA='blusil-setup/v1'
FILE='settings.json'
MAX_BYTES=32768
MAX_MODELS=32


def _plain(value,limit=512):
    if (not isinstance(value,str) or len(value.encode('utf-8'))>limit
        or any(unicodedata.category(c).startswith('C') for c in value)):
        raise ValueError('설정 입력 형식이 올바르지 않습니다.')
    return value


def _path(value,*,directory):
    p=Path(_plain(value,4096)).expanduser()
    if not p.is_absolute():
        raise ValueError('절대 경로를 입력해 주세요.')
    resolved=p.resolve(strict=True)
    if not (resolved.is_dir() if directory else resolved.is_file() and os.access(p,os.X_OK)):
        raise ValueError('선택 경로가 올바르지 않습니다.')
    # Keep virtualenv Python's executable path, not its base-interpreter symlink.
    return str(resolved if directory else p.absolute())


def _model_dir(value):
    p=Path(_path(value,directory=True))
    if not (p/'config.json').is_file() or not (p/'tokenizer_config.json').is_file():
        raise ValueError('로컬 텍스트 모델 설정과 토크나이저를 찾을 수 없습니다.')
    if not any(p.glob('*.safetensors')):
        raise ValueError('로컬 모델 가중치가 없습니다.')
    return str(p)


def _saku_version(path):
    """Local release-folder convention, not proof of provenance or compatibility."""
    name=Path(path).name.casefold()
    return bool(re.match(r'^saku(?:[-_.]|$)',name)) and not name.startswith('saku-discord-vision')


def _require_saku_profile(row):
    if row['backend']=='disabled':return
    if row['backend']!='local' or not _saku_version(row['model']):
        raise ValueError('기본 대화는 사쿠 모델만 사용할 수 있습니다. 설정에서 사쿠 버전을 선택하세요.')


def _local_profile(row,role):
    if role=='chat':_require_saku_profile(row)
    if row['backend']!='local':
        raise ValueError(ROLE_LABELS[role]+' 모델의 연결이 아직 준비되지 않았습니다. 로컬 모델을 선택하거나 연결 기능을 구성하세요.')
    model=_model_dir(row['model'])
    if role=='chat' and not _saku_version(model):
        raise ValueError('선택한 사쿠 경로의 실제 모델 폴더가 사쿠 버전이 아닙니다.')
    return {'python':_path(row['python'],directory=False),'model':model}


def legacy_config():
    from .document_advisor import CONFIG
    try:
        with CONFIG.open('rb') as f: raw=f.read(8193)
        if len(raw)>8192:return {}
        data=json.loads(raw)
        return {'python':data['python'],'model':data['model']}
    except (OSError,ValueError,TypeError,KeyError):
        return {}


def discover_models(root):
    if not root:return []
    p=Path(root).expanduser()
    if not p.is_dir():raise ValueError('모델 폴더를 찾을 수 없습니다.')
    found=[]
    # Only one directory level plus the selected root. Do not crawl HOME or
    # disks, download weights, or infer compatibility from a repository name.
    for candidate in [p,*sorted((x for x in p.iterdir() if x.is_dir()),key=lambda x:x.name.casefold())[:128]]:
        try:
            path=_model_dir(str(candidate.resolve()))
        except (ValueError,OSError):
            continue
        if path not in found:found.append(path)
        if len(found)>=MAX_MODELS:break
    return sorted(found,key=lambda path:Path(path).name.casefold())


def _validate(cfg):
    if (not isinstance(cfg,dict) or set(cfg)-{'language','pending_connections'}!={'schema','models','workspace','project_policy','network_enabled','automatic_api_fallback'}
        or cfg.get('language','ko') not in LANGUAGE_CODES
        or cfg['schema']!=SCHEMA or cfg['network_enabled'] is not False or cfg['automatic_api_fallback'] is not False
        or cfg['project_policy'] not in ('approved-copy','plan-only','strong-isolation-pending')):
        raise ValueError('알 수 없는 설정 형식 또는 미지원 권한입니다.')
    models=cfg['models']
    if not isinstance(models,dict) or set(models)!=set(ROLES):
        raise ValueError('모델 역할 설정이 올바르지 않습니다.')
    for role,row in models.items():
        if not isinstance(row,dict):raise ValueError('모델 설정 오류')
        backend=row.get('backend')
        if backend=='local':
            if set(row)!={'backend','python','model'} or not all(Path(_plain(row[k],4096)).is_absolute() for k in ('python','model')):
                raise ValueError('로컬 모델 설정 오류')
        elif backend=='codex-sol':
            if role!='code' or set(row) not in ({'backend','executable'},{'backend','executable','model'}) or not Path(_plain(row['executable'],4096)).is_absolute():
                raise ValueError('Codex Sol requires an absolute official CLI path for the code role')
            from .codex_sol import MODEL
            if row.get('model',MODEL)!=MODEL:
                raise ValueError('Unsupported Codex model; no automatic fallback')
        elif backend in ('codex-cli','claude-cli'):
            if set(row)!={'backend','executable','status'} or row['status']!='pending-adapter':
                raise ValueError('공식 CLI 설정 오류')
            if row['executable'] is not None and not Path(_plain(row['executable'],4096)).is_absolute():
                raise ValueError('CLI 경로 오류')
        elif backend=='api':
            if set(row)!={'backend','provider','env_key','status'} or row['status']!='pending-adapter':
                raise ValueError('API 설정 오류')
            if not _plain(row['provider'],100).strip() or not re.fullmatch(r'[A-Z_][A-Z0-9_]{1,63}',_plain(row['env_key'],64)):
                raise ValueError('API 키 값이 아닌 환경 변수 이름만 입력하세요.')
        elif backend=='disabled':
            if set(row)!={'backend'}:raise ValueError('비활성 모델 설정 오류')
        else:
            raise ValueError('미지원 모델 연결 방식')
    pending=cfg.get('pending_connections',{})
    if not isinstance(pending,dict) or not set(pending)<=set(ROLES):
        raise ValueError('Invalid pending specialist connections')
    for role,row in pending.items():
        if not isinstance(row,dict) or row.get('status')!='pending-adapter':
            raise ValueError('Invalid pending specialist profile')
        if row.get('backend')=='local-endpoint' and set(row)=={'backend','port','model','status'}:
            from .model_connections import valid_model_id, valid_port
            valid_port(row['port'])
            valid_model_id(row['model'])
        elif role!='chat' and row.get('backend')=='anthropic-api' and set(row)=={'backend','model','env_key','status'}:
            from .anthropic_transport import AnthropicProfile
            AnthropicProfile(role,row['model'],row['env_key'])
        else:
            raise ValueError('Invalid pending specialist backend or profile fields')
    w=cfg['workspace']
    if w is not None:
        if not isinstance(w,dict) or set(w)!={'root','output'} or not all(Path(_plain(w[k],4096)).is_absolute() for k in w):
            raise ValueError('작업 공간 설정 오류')
        source,out=Path(w['root']),Path(w['output'])
        if out==source or source in out.parents:
            raise ValueError('출력 폴더는 원본 프로젝트 밖에 있어야 합니다.')
    return cfg


def load_settings(state):
    from .store import state_root
    path=Path(state).expanduser().absolute()
    if not path.exists() and not path.is_symlink():return None
    root=state_root(path,create=False)
    target=root/FILE
    if not target.exists() and not target.is_symlink():return None
    try:
        fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            info=os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size>MAX_BYTES:
                raise ValueError('설정은 소유자만 읽고 쓰는 일반 파일이어야 합니다.')
            raw=f.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:raise ValueError('설정 크기 초과')
        from .document_advisor import unique
        return _validate(json.loads(raw,object_pairs_hook=unique))
    except (OSError,TypeError,KeyError,ValueError,RecursionError) as exc:
        raise ValueError('블루씰 설정을 안전하게 읽을 수 없습니다.') from exc


_NO_EXPECTATION = object()


def save_settings(state,cfg,*,expected=_NO_EXPECTATION):
    from .store import state_root,locked
    cfg=_validate(cfg)
    _require_saku_profile(cfg['models']['chat'])
    data=(json.dumps(cfg,ensure_ascii=False,indent=2)+'\n').encode()
    if len(data)>MAX_BYTES:raise ValueError('설정 크기 초과')
    root=state_root(state)
    target=root/FILE
    with locked(root):
        if expected is not _NO_EXPECTATION and load_settings(state)!=expected:
            raise ValueError('Model settings changed; reconnect using the latest settings.')
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError('설정 대상이 일반 파일이 아닙니다.')
        fd,name=tempfile.mkstemp(prefix='.settings-',dir=root)
        try:
            with os.fdopen(fd,'wb') as f:
                os.fchmod(f.fileno(),0o600);f.write(data);f.flush();os.fsync(f.fileno())
            os.replace(name,target)
        finally:
            if os.path.exists(name):os.unlink(name)
    return cfg


def workspace_for(state):
    cfg=load_settings(state)
    w=cfg['workspace'] if cfg else None
    if not w:return None
    from .project_cake import load_project
    source=load_project(w['root']).root
    out=Path(_path(w['output'],directory=True))
    if out==source or source in out.parents:raise ValueError('작업 공간이 변경되었습니다.')
    return source,out


def require_project_execution(state):
    cfg=load_settings(state)
    if cfg and cfg['project_policy']!='approved-copy':
        raise ValueError('현재 프로젝트 정책은 실행 금지입니다. 설정에서 제한 사본 실행을 선택해야 합니다.')


def local_config_for(state,role):
    if role not in ROLES:raise ValueError('알 수 없는 모델 역할')
    cfg=load_settings(state)
    if cfg is None:return None
    return _local_profile(cfg['models'][role],role)


def codex_sol_for(state):
    cfg=load_settings(state)
    row=cfg['models']['code'] if cfg else {}
    return row['executable'] if row.get('backend')=='codex-sol' else None


def infer_for(state,role,*,fallback=None):
    if role not in ROLES:raise ValueError('알 수 없는 모델 역할')
    if fallback is None:
        from .agent_runtime import infer_local
        fallback=infer_local
    cfg=load_settings(state)
    if cfg is None:
        if role=='chat':raise ValueError('No conversation profile. Use blusil models answer-local chat or explicitly configure legacy local chat.')
        return fallback
    row=cfg['models'][role]
    def selected(payload):
        if role=='chat':
            if not isinstance(payload,bytes) or len(payload)>8000:raise ValueError('invalid chat request')
            try:packet=json.loads(payload)
            except (UnicodeError,ValueError) as exc:raise ValueError('invalid chat request') from exc
            if not isinstance(packet,dict) or set(packet)!={'chat_request'}:
                raise ValueError('chat role accepts only a chat request')
            return chat(state,packet['chat_request'])['text']
        config=_local_profile(row,role)
        from .agent_runtime import infer_local
        return infer_local(payload,config=config)
    return selected


def role_for_source(source,prior=None):
    if source is None and prior:source=prior.get('source')
    if source is None:return 'reasoning'
    return 'document' if Path(source).suffix.lower()=='.hwpx' else 'code'


def chat(state,request,*,session=None):
    """The conversation model uses the verified explicit locale constraints."""
    from .agent_runtime import _valid_request
    from .saku_locale import SakuSession, chat_with_locale
    _valid_request(request)
    cfg=load_settings(state)
    if cfg is None:raise ValueError('기본 대화 모델을 먼저 설정해 주세요: blusil setup')
    config=_local_profile(cfg['models']['chat'],'chat')
    language=cfg.get('language','ko')
    if session is None:
        with SakuSession(config) as active:
            response=chat_with_locale(active,request,language)
    else:
        response=chat_with_locale(session,request,language)
    if not isinstance(response,str) or not response.strip():raise ValueError('로컬 대화 모델이 빈 응답을 반환했습니다.')
    return {'status':'COMPLETED_CHAT','role':'chat','backend':'local','language':language,
            'text':response,'execution_authority':False}


def specialist_answer(state,role,request):
    """A specialist can explain or draft text, never invoke a tool here."""
    from .agent_runtime import _valid_request
    from .real_document import canonical
    if role not in ('code','document','reasoning'):raise ValueError('invalid specialist role')
    _valid_request(request)
    cfg=load_settings(state)
    if cfg is None:raise ValueError('작업별 모델을 먼저 설정해 주세요: blusil setup')
    language=cfg.get('language','ko')
    response=infer_for(state,role)(canonical({'specialist_request':request,
                                               'role':role,'language':language})).strip()
    if not response:raise ValueError('전문 모델이 빈 응답을 반환했습니다.')
    return {'status':'COMPLETED_ANSWER','role':role,'text':response,
            'language':language,'execution_authority':False}


def run_wizard(state,*,ask=input,say=print,legacy=None,which=shutil.which,interactive=None,choose_language=False,selected_language=None,generic_setup=False):
    import sys
    from .visual.setup import SetupView
    legacy={} if legacy is None else legacy
    if interactive is None:
        interactive=ask is input and say is print and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('TERM') not in (None,'dumb')
    view=SetupView(say,interactive=interactive)
    t=view.tr
    previous=load_settings(state)
    if choose_language:
        language=previous.get('language','ko') if previous else 'en'
    else:language=selected_language or 'ko'
    view.language=language
    class Cancel(Exception):pass
    def prompt(text,default=''):
        value=ask(text)
        if ask is input and not sys.stdin.isatty():
            say('')
        if value is None or value.strip().casefold() in ('quit','exit','취소','キャンセル','終了'):
            raise Cancel
        return _plain(value.strip(),4096) or default
    try:
        view.begin()
        if choose_language:
            view.language='en'
            if view.can_choose:
                language=view.choose(0,'Select your language',LANGUAGE_OPTIONS,language,
                                     'Choose the language used during setup.')
                if language is None:raise Cancel
            else:
                view.stage(0,'Select your language')
                options={str(i):code for i,(code,_) in enumerate(LANGUAGE_OPTIONS,1)}
                for i,(_,label) in enumerate(LANGUAGE_OPTIONS,1):view.line(f'{i}  {label}')
                picked=prompt(view.prompt('Language'),str(LANGUAGE_CODES.index(language)+1))
                if picked not in options:raise ValueError('Select a listed language.')
                language=options[picked]
        view.language=language
        view.stage(1,'로컬 모델 폴더')
        default_root=str(Path(legacy['model']).parent) if legacy.get('model') else ''
        view.line(t('설치된 모델을 찾을 폴더를 지정하세요.'),tone=view.DIM)
        view.line('Optional / Enter = skip; Codex does not require local weights.',tone=view.DIM)
        view.gap()
        view.default_path('기본 검색 위치',default_root)
        model_root=prompt(view.prompt('모델 폴더','Enter=추천값'),default_root)
        candidates=discover_models(model_root)
        old=None
        if legacy.get('model'):
            try:
                old=_model_dir(legacy['model'])
                if old not in candidates:candidates.insert(0,old)
            except (ValueError,OSError):
                pass
        view.stage(2,'MLX Python 실행 경로')
        view.line(t('로컬 모델을 실행할 Python 경로입니다.'),tone=view.DIM)
        view.line('Optional / Enter = skip; Codex uses its own CLI.',tone=view.DIM)
        view.gap()
        view.default_path('기본 실행 경로',legacy.get('python',''))
        python=prompt(view.prompt('Python 경로','Enter=추천값'),legacy.get('python',''))
        if python:python=_path(python,directory=False)
        recommended=next((i for i,p in enumerate(candidates,1) if p==old),1 if candidates else 0)
        saku_versions=[path for path in candidates if _saku_version(path)]
        models={}
        for step,role in enumerate(ROLES,3):
            chat_only=role=='chat'
            title='기본 대화 (선택 사항)' if chat_only else ROLE_LABELS[role]+' 모델'
            role_candidates=saku_versions if chat_only else candidates
            default='k' if previous else str(recommended if python and not chat_only and legacy else 0)
            options=[(str(i),Path(path).name+(' · '+t('메모리 주의') if chat_only and 'bf16' in Path(path).name.casefold() else ''))
                     for i,path in enumerate(role_candidates,1)] if python else []
            if python:options.append(('m','사쿠 모델 경로 직접 입력' if chat_only else '로컬 모델 경로 직접 입력'))
            if chat_only and generic_setup:options=[]
            if not chat_only:
                options.extend([('c','Codex CLI · 연결 준비'),('l','Claude Code · 연결 준비'),('a','API · 연결 준비')] if not generic_setup else [])
            options.append(('0','사용 안 함'))
            if role=='code':
                options.append(('s','Codex · GPT-6.2 Sol · medium · account unverified' if generic_setup else 'Codex Sol (gpt-6.2-sol) · OpenAI per-request approval'))
            if previous:options.append(('k','기존 설정 유지'))
            if chat_only and generic_setup:default='k' if previous else '0'
            options=[(key,t(label)) for key,label in options]
            description=t('선택 사항 · 로컬 대화 없이 작업 가능' if chat_only else
                         '로컬 모델은 파일만 확인 · 실제 실행 미검증')
            if chat_only and generic_setup:
                description = 'Optional chat: models connect-local chat / models answer-local chat'
            if view.can_choose:
                choice=view.choose(step,title,options,default,description)
                if choice is None:raise Cancel
            else:
                view.stage(step,title)
                view.line(description,tone=view.DIM)
                for key,label in options:
                    if key.isdecimal() and key!='0':
                        view.model(int(key),label,'추천' if key==default else '')
                    else:
                        view.line(label,prefix=f'   {key}  ',continuation='      ')
                choice=prompt(view.prompt(ROLE_LABELS[role],default),default).casefold()
            if choice not in {key for key,_ in options}:
                raise ValueError('표시된 모델 선택 번호/옵션을 사용하세요.')
            if choice=='0':row={'backend':'disabled'}
            elif choice=='k':row=previous['models'][role].copy()
            elif choice=='s':
                resolved=which('codex')
                if not resolved or not Path(resolved).is_absolute():
                    raise ValueError('Codex Sol requires an installed official Codex CLI')
                row={'backend':'codex-sol','executable':str(Path(resolved).resolve())}
                view.line('Codex · GPT-6.2 Sol · medium · login/model access unverified · external transfer requires YES for each request' if generic_setup else 'Codex Sol · existing ChatGPT login · external transfer requires YES for each request',
                          tone=view.AMBER)
            elif choice in ('c','l'):
                exe='codex' if choice=='c' else 'claude'
                resolved=which(exe)
                row={'backend':exe+'-cli','executable':str(Path(resolved).resolve()) if resolved else None,'status':'pending-adapter'}
                view.line(exe+' '+t('CLI는 등록만 합니다. 설치·로그인·실행은 자동 진행하지 않습니다.'),tone=view.AMBER)
                view.line(t('공식 CLI: ')+('codex login' if exe=='codex' else 'claude 실행 후 /login'),tone=view.DIM)
            elif choice=='a':
                view.line(t('키·비밀번호 입력 금지. 제공자와 환경 변수 이름만 등록합니다.'),tone=view.AMBER)
                provider=prompt(view.prompt('API 제공자 이름'))
                env_key=prompt(view.prompt('환경 변수 이름 (키 값 아님)'))
                if not provider or not re.fullmatch(r'[A-Z_][A-Z0-9_]{1,63}',env_key):raise ValueError('API 키 값이 아닌 환경 변수 이름만 입력하세요.')
                row={'backend':'api','provider':provider,'env_key':env_key,'status':'pending-adapter'}
            elif choice=='m' or choice.isascii() and choice.isdecimal() and len(choice)<=2 and 1<=int(choice)<=len(role_candidates):
                if not python:raise ValueError('로컬 모델용 MLX Python 경로를 먼저 지정하세요.')
                model=prompt(view.prompt('로컬 모델 전체 경로')) if choice=='m' else role_candidates[int(choice)-1]
                row={'backend':'local','python':python,'model':_model_dir(model)}
            else:raise ValueError('표시된 모델 선택 번호/옵션을 사용하세요.')
            if chat_only:_require_saku_profile(row)
            models[role]=row
            view.selected(ROLE_LABELS[role],row)
        view.stage(7,'프로젝트 작업 공간')
        view.line(t('선택 사항 · 원본과 출력 공간을 분리합니다.'),tone=view.DIM)
        old_workspace=(previous or {}).get('workspace')
        project=prompt(view.prompt('Git 프로젝트 경로','Enter=keep, -=clear' if old_workspace else 'Enter=나중에'),
                       old_workspace['root'] if old_workspace else '')
        if project=='-':project=''
        workspace=None
        if project:
            from .project_cake import load_project
            root=load_project(project).root
            output_default=old_workspace['output'] if old_workspace and project==old_workspace['root'] else ''
            output=Path(_path(prompt(view.prompt('기존 출력 폴더 절대 경로'),output_default),directory=True))
            if output==root or root in output.parents:raise ValueError('출력 폴더는 원본 프로젝트 밖에 있어야 합니다.')
            workspace={'root':str(root),'output':str(output)}
        old_policy={'approved-copy':'1','plan-only':'2','strong-isolation-pending':'3'}.get((previous or {}).get('project_policy'),'1')
        if view.can_choose:
            option=view.choose(8,'프로젝트 실행 권한',[
                ('1',t('제한된 사본 실행 · 수정·테스트 개별 승인 (OS 격리 아님)')),
                ('2',t('계획만 · 프로젝트 수정·테스트 금지')),
                ('3',t('강한 격리 요청 · 미구현, 실행 금지'))],old_policy)
            if option is None:raise Cancel
        else:
            view.stage(8,'프로젝트 실행 권한')
            view.line(t('1  제한된 사본 실행'),tone=view.WHITE)
            view.line(t('수정·테스트 개별 승인 · OS 격리 아님'),prefix='     ',tone=view.DIM)
            view.line(t('2  계획만'),tone=view.WHITE)
            view.line(t('프로젝트 수정·테스트 금지'),prefix='     ',tone=view.DIM)
            view.line(t('3  강한 격리 요청'),tone=view.WHITE)
            view.line(t('미구현 · 프로젝트 실행 금지'),prefix='     ',tone=view.AMBER)
            option=prompt(view.prompt('정책',old_policy),old_policy)
        if option not in ('1','2','3'):raise ValueError('지원되지 않는 권한 정책')
        cfg=_validate({'schema':SCHEMA,'language':language,'models':models,'workspace':workspace,
                       'project_policy':{'1':'approved-copy','2':'plan-only','3':'strong-isolation-pending'}[option],
                       'network_enabled':False,'automatic_api_fallback':False})
        if previous and previous.get('pending_connections'):
            cfg['pending_connections']=previous['pending_connections']
        view.review()
        if choose_language or selected_language:view.line(t('언어')+'  ·  '+dict(LANGUAGE_OPTIONS)[language])
        for role,row in models.items():view.selected(ROLE_LABELS[role],row)
        view.default_path('프로젝트',workspace['root'] if workspace else '')
        if workspace:view.default_path('사본 저장 위치',workspace['output'])
        view.line(t('권한')+'  ·  '+cfg['project_policy'],tone=view.WHITE)
        if models['code']['backend']=='codex-sol':
            view.line('Codex Sol · external transfer requires YES for each project request',tone=view.AMBER)
        else:
            view.line(t('네트워크 모델 어댑터 비활성 · 자동 유료 전환 없음'),tone=view.DIM)
        if prompt(view.prompt('설정을 저장하려면 YES'))!='YES':raise Cancel
        save_settings(state,cfg,expected=previous)
        view.result(saved=True)
        return {'status':'SAVED','settings':cfg}
    except (Cancel,EOFError,KeyboardInterrupt):
        view.result(saved=False)
        return {'status':'CANCELLED'}
    except ValueError as exc:
        raise ValueError(t(str(exc))) from exc
    finally:
        view.end()


def show(state):
    cfg=load_settings(state)
    if cfg is None:return {'status':'NOT_CONFIGURED'}
    return {'status':'CONFIGURED','settings':cfg,'execution_authority':False,'os_sandbox_verified':False}
