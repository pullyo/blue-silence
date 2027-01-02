"""Read-only, cell-bounded home screen for the interactive console."""
from pathlib import Path
import re
import unicodedata
from . import mascot, ui, wordmark
from .setup_language import translate


def cells(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ('W','F') else 1 for c in text)


def fit(text, width):
    text = ui.visible(text)
    if cells(text) > width:
        head = ''
        for c in text:
            if cells(head + c) > width - 1:
                break
            head += c
        text = head + '…'
    return text + ' ' * max(0, width - cells(text))


def _tone(text, code):
    return f'\x1b[{code}m{text}\x1b[0m'


def _ansi_width(text):
    return cells(re.sub(r'\x1b\[[0-9;]*m','',text))


def _inside(content, inner):
    return '  '+_tone('│','38;5;67')+content+' '*max(0,inner-_ansi_width(content))+_tone('│','38;5;67')


def _divider(inner, left, junction):
    return '  '+_tone('├'+'─'*left+junction+'─'*(inner-left-1)+'┤','38;5;67')


def _model_label(cfg, lang):
    row = (cfg or {}).get('models',{}).get('chat',{})
    if row.get('backend') == 'local':
        return Path(row['model']).name
    code=(cfg or {}).get('models',{}).get('code',{})
    if code.get('backend')=='codex-sol':return 'Codex Sol'
    return translate(lang,'미지정')


def _legacy_render(width, height, language, cfg, project, skill_names, registered_count):
    """Return actual terminal rows; never probes models or starts work."""
    ko = language == 'ko'
    t = lambda s: translate(language,s)
    name = _model_label(cfg,language)
    workspace = project[0] if project else ((cfg or {}).get('workspace') or {}).get('root')
    workspace_name = Path(workspace).name if workspace else t('미지정')
    policy = (cfg or {}).get('project_policy','plan-only')
    policy_labels = {'approved-copy':'승인된 사본' if ko else 'Approved copy', 'plan-only':'계획만' if ko else 'Plan only', 'strong-isolation-pending':'실행 금지' if ko else 'Execution disabled'}
    output = project[1] if project else ((cfg or {}).get('workspace') or {}).get('output')
    inner = width - 6
    left = (inner-1)//2; right = inner-left-1
    lines=brand_rows(width) if width>=76 and height>=21 else ['  '+_tone(fit('BLUE SILENCE / v0.1',width-4),'1;97')]
    lines.append('')
    lines.append('  '+_tone('╭'+'─'*left+'┬'+'─'*right+'╮','38;5;67'))
    left_data = [
        ('모델: ' if ko else 'Model: ') + name,
        ('세션: 새 세션' if ko else 'Session: New session'),
        ('프로젝트: ' if ko else 'Project: ') + workspace_name,
        ('실행 정책: ' if ko else 'Policy: ') + policy_labels[policy],
        ('연결: 요청 시 확인' if ko else 'Connection: checked on request'),
        (('사본: ' if ko else 'Copy: ') + Path(output).name) if output else ('원본 수정하지 않음' if ko else 'Original files are not modified'),
    ]
    right_data = [
        '/setup    '+('모델 · 작업 공간' if ko else 'Models and workspace'),
        '/status   '+('작업 현황' if ko else 'Job status'),
        '/inspect  '+('검수 근거' if ko else 'Review evidence'),
        '/demo     '+t('모의 실행'),
        '/help     '+('명령어' if ko else 'All commands'),
        '/exit     '+('종료' if ko else 'Exit'),
    ]
    def columns(a,b):
        return _inside(' '+fit(a,left-2)+' '+_tone('│','38;5;67')+' '+fit(b,right-2)+' ',inner)
    # One shared frame, coloured titles and one internal column divider.
    lines.append(_inside(' '+_tone(fit('세션' if ko else 'Session',left-2),'1;96')+' '+_tone('│','38;5;67')+' '+_tone(fit('시작하기' if ko else 'Start here',right-2),'1;96')+' ',inner))
    lines.extend(columns(a,b) for a,b in zip(left_data,right_data))
    lines.append(_divider(inner,left,'┴'))
    skill_label = ('스킬' if ko else 'Skills') + (f' · 기본 {len(skill_names)-registered_count} · 등록 {registered_count}' if ko else f' · {len(skill_names)-registered_count} built-in · {registered_count} registered') if registered_count is not None else ('스킬 · 확인 불가' if ko else 'Skills · unavailable')
    lines.append(_inside(' '+_tone(skill_label,'1;96')+'  '+fit(' · '.join(skill_names) if skill_names else '—',inner-cells(skill_label)-4),inner))
    lines.append('  '+_tone('╰'+'─'*inner+'╯','38;5;67'))
    if len(lines)<height-3:
        lines.append('  '+_tone('대화 · 작업 기록' if ko else 'Conversation · Work log','2'))
    while len(lines) < height-3:
        lines.append('')
    natural=bool(project or (cfg or {}).get('models',{}).get('chat',{}).get('backend')=='local')
    footer=('입력' if ko else 'Input')+' · '+(t('자연어로 작업을 요청하세요.') if natural else '/work · /demo · /help')
    lines.append('  '+_tone('── '+footer+' '+'─'*(width-8-cells(footer)),'38;5;67'))
    return lines

def _clip(text,width):
    return fit(text,max(1,width)).rstrip()


def brand_rows(width):
    """The approved home mark, shared by the setup header."""
    art=mascot.starlight_rows()
    logo=wordmark.dense_render(width-19)
    header=[]
    for i,row in enumerate(art):
        label=logo[i] if i<len(logo) else _tone("BLUE SILENCE  /  v0.1","1;97") if i==3 else ""
        header.append("  "+row+"   "+label)
    return header


def render(width, height, language, cfg, project, skill_names, registered_count):
    """Dense approved home, with read-only metadata and a bottom prompt lead-in.

    The shell owns actual input. On tall terminals only the log area expands,
    never the brand or shortcut panel.
    """
    if language not in ("ko","en") or width<76 or height<21:
        return _legacy_render(width,height,language,cfg,project,skill_names,registered_count)
    t=lambda ko,en: en if language=="en" else ko
    name=_model_label(cfg,language)
    natural=bool(project or (cfg or {}).get("models",{}).get("chat",{}).get("backend")=="local")
    selected=(cfg or {}).get("workspace") or {}
    workspace=project[0] if project else selected.get("root")
    output=project[1] if project else selected.get("output")
    workspace_name=Path(workspace).name if workspace else t("미지정","Not set")
    policy={"approved-copy":t("승인된 사본","Approved copy"),"plan-only":t("계획만","Plan only"),
            "strong-isolation-pending":t("실행 금지","Execution disabled")}.get(
                (cfg or {}).get("project_policy","plan-only"),t("확인 필요","Check required"))
    usable=width-4
    half=(usable-3)//2
    header=brand_rows(width)
    def columns(a,b):
        return "  "+fit(a,half)+" "+_tone("│","38;5;67")+" "+_clip(b,usable-half-3)
    def command(command,description,right):
        # Fit human-visible content first; add ANSI only after cell bounds.
        prefix=fit(command,11)
        rest=fit(description,half-11)
        return "  "+_tone(prefix,"1;96")+rest+" "+_tone("│","38;5;67")+" "+_clip(right,usable-half-3)
    rule="  "+_tone("─"*usable,"38;5;67")
    lines=header+[
        columns("PROJECT  "+workspace_name,"MODEL  "+name),
        rule,
        "  "+_tone(t("무엇을 할까요?","What shall we work on?"),"1;97"),
        "  "+_tone((t("프로젝트에서 해결할 일을 말해 주세요.","Tell us what to solve in your project.") if natural else t("자연어 대화는 선택 사항입니다. /work에서 프로젝트를 선택하세요.","Natural-language chat is optional. Select a project via /work.")),"38;5;110"),
        "",
        "  "+_tone(fit(t("시작하기","Start here"),half),"1;96")+" "+_tone("│","38;5;67")+" "+_tone(t("세션 상태","Session status"),"1;96"),
        command("/setup",t("모델·작업 공간 설정","Models & workspace"),t("실행 정책  ","Policy  ")+policy),
        command("/demo",t("검수 과정 모의 실행","Verification demo"),t("연결 검사  요청 시 확인","Connection  Checked on request")),
        command("/status",t("작업 현황","Job status"),t("최근 작업  /status에서 확인","Recent jobs  See /status")),
        command("/inspect",t("실행·검수 근거","Execution evidence"),t("스킬  ","Skills  ")+
                (t(f"기본 {len(skill_names)-registered_count} / 등록 {registered_count}",
                   f"{len(skill_names)-registered_count} built-in / {registered_count} registered")
                 if registered_count is not None else t("확인 불가","Unavailable"))),
        # Skill and copy names are facts read locally; never show full paths.
        _clip(t("  스킬: ","  Skills: ")+(" · ".join(skill_names) or t("없음","None")) +
              (t("  ·  사본: ","  ·  Copy: ")+Path(output).name if output else t("  ·  원본 수정하지 않음","  ·  Original files unchanged")),width-1),
        "  "+_tone(t("● 대기 중","● Idle"),"32")+"  "+_tone(t("실행에는 명시적 승인이 필요합니다.","Execution requires explicit approval."),"38;5;110"),
    ]
    # Keep actual canonical input at the last row: render only its lead-in.
    while len(lines)<height-4:
        lines.append("")
    surface=_tone("▊","38;2;77;140;211")
    surface+=_tone(" "+fit((t("입력 · 자연어로 작업을 요청하세요.  │  ","Input · Ask for work in natural language.  │  ") if natural else t("입력 · /work · /demo · /help  │  ","Input · /work · /demo · /help  │  "))+policy,usable-2),
                   "38;2;155;176;200;48;2;25;34;47")
    lines.extend(("  "+surface,
                  "  "+_tone(t("/help 명령어  ·  /status 작업 상태  ·  /exit 종료","/help Commands  ·  /status Job status  ·  /exit Exit"),"38;5;110")))
    return lines


def work_rows(width,cards,goal,stage,verification,final,tick=0):
    """Eight bounded live rows derived from real synthetic controller events.

    No invented context, receipt, timing or progress percentage; the shell
    uses its existing scrolling region for output and input.
    """
    proved=final=="검수 통과" and verification=="검수 통과"
    running=not final
    sprite=mascot.starlight_rows("verified" if proved else "working" if running else "idle",tick)
    def mark(label,status):
        tone,sign={"done":("32","●"),"active":("96","◉"),"pending":("2","○"),"failed":("33","◇")}[status]
        return _tone(sign+" "+label,tone)
    plan_state="done" if cards else "active" if stage=="계획" else "pending"
    work_state="done" if proved or stage=="검수" else "active" if running and stage=="작업" else "pending"
    check_state="done" if proved else "active" if running and verification=="검사 중" else "failed" if final else "pending"
    rail=" ▷ ".join((mark("계획",plan_state),mark("실행",work_state),mark("독립 검수",check_state),
                      _tone("✓ 완료","32") if proved else mark("완료","pending")))
    tail=width-mascot.STARLIGHT_WIDTH-7
    texts=[_tone("BLUE SILENCE  /  모의 작업","1;96"),
           _clip("목표: "+goal if goal else "작업 요청 확인",tail),
           rail,
           _tone("실행 카드  ·  "+(final if final else stage),"38;5;110")]
    rows=["  "+sprite[i]+"   "+texts[i] for i in range(4)]
    for key,status in list(cards.items())[:3]:
        label=ui.LABEL.get(key,key)
        tone="96" if status=="작업 중" else "32" if proved and status=="검수 통과" else "33" if status in ("중단","변경 거부") else "2"
        left_width=max(25,width-23)
        label_text=fit("│ "+label+" ["+status+"]",left_width)
        proof_text="검수 통과" if proved and status=="검수 통과" else "미검수"
        rows.append("  "+_tone(label_text,tone)+"  "+_tone(proof_text,"32" if proof_text=="검수 통과" else "38;5;110"))
    while len(rows)<7:
        rows.append("")
    check="독립 검수 ["+verification+"]"
    detail="증거: 검수 통과" if proved else "증거: 아직 없음"
    text=_clip(check+"  ·  "+detail,width-3)
    rows.append("  "+_tone(text,"32" if proved else "33" if final else "38;5;110"))
    return rows
