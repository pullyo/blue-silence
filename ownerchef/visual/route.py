"""Read-only terminal route layout. State and evidence come from the controller."""
import re
import unicodedata

WIDE_COLS = 120
ROUTE_ROWS = 19
ROUTE_MIN_ROWS = 26
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_TONES = {"QUEUED":"2", "RUNNING":"96", "VERIFIED":"32",
          "PROPOSED":"36", "BLOCKED":"31", "CANCELLED":"33",
          "PAUSED":"33", "REJECTED":"31"}
_MARKS = {"QUEUED":"○", "RUNNING":"●", "VERIFIED":"✓",
          "PROPOSED":"◇", "BLOCKED":"!", "CANCELLED":"×",
          "PAUSED":"Ⅱ", "REJECTED":"!"}


def width_of(value):
    return sum(0 if unicodedata.combining(ch) else
               2 if unicodedata.east_asian_width(ch) in ("W","F") else 1
               for ch in _ANSI.sub("", str(value)))


def clip(value, width):
    # User text may never supply ANSI escapes, cursor movement or newlines.
    value = "".join("?" if unicodedata.category(c).startswith("C") else c
                    for c in str(value))
    out = []
    used = 0
    for c in value:
        n = width_of(c)
        if used + n > width:
            break
        out.append(c)
        used += n
    return "".join(out)


def pad(value, width):
    value = clip(value, width)
    return value + " " * max(0, width - width_of(value))


def paint(value, tone, color):
    return f"\x1b[{tone}m{value}\x1b[0m" if color and tone else value


def node(label, status, width, color):
    return paint(pad(_MARKS.get(status,"○") + " " + str(label), width),
                 _TONES.get(status,"2"), color)


def _branch_rows(cards, join_label, join_status, color, tick, *, card_width=29, join_width=21, following=""):
    """All these cards feed one join; no claim they all execute simultaneously."""
    lines = []
    n = len(cards)
    mid = (n - 1) // 2
    for i, (label, status) in enumerate(cards):
        root = "● PLAN ─" if i == mid else "        "
        if n == 1:
            left = right = "─"
        elif i == mid:
            left = right = "┬" if i == 0 else "┴" if i == n-1 else "┼"
        else:
            left = "╭" if i == 0 else "╰" if i == n-1 else "├"
            right = "╮" if i == 0 else "╯" if i == n-1 else "┤"
        # Moving packet means running, never a percent or a duration forecast.
        rail = "─" * 6
        if status == "RUNNING":
            k = tick % 6
            rail = rail[:k] + "●" + rail[k+1:]
        tail = "─ " + node(join_label, join_status, join_width, color) + following if i == mid else ""
        lines.append("  " + paint(root,"94",color) + paint(left+"─","94",color)
                     + node(label, status, card_width, color)
                     + paint(rail+right, _TONES.get(status,"2"), color) + tail)
    return lines


def _plain(state, width, phase, color):
    status = state.get("status", "UNKNOWN")
    proof = state.get("verification") or {}
    completed = status == "VERIFIED_STRUCTURE" and proof.get("status") == "VERIFIED_STRUCTURE"
    cards = state.get("cards", [])
    lines = ["  kimjang / REAL HWPX", "  " + status,
             "  " + ("approval: consumed" if state.get("consumed") else "approval: pending"),
             "  TASK ROUTE"]
    for card in cards:
        cs = card.get("status","QUEUED")
        lines.append("  " + _MARKS.get(cs,"○") + " " + card.get("id","card") + " · " + cs)
    lines.extend(["  " + ("✓ VERIFIED_STRUCTURE" if completed else "verification: pending" if status not in {"BLOCKED","CANCELLED"} else "verification: not verified"),
                  "  visual: not verified" if not proof.get("visual_verification") else "  visual: verified"])
    if proof.get("output_sha256") and completed:
        lines.append("  output: " + proof["output_sha256"][:12])
    if state.get("reason"):
        lines.append("  ! " + str(state["reason"]))
    return [clip(s,width-1) for s in lines]


def document_rows(state, width, phase="", tick=0, color=False, events=()):
    """Show per-card receipts separately from the final structural receipt."""
    if width < WIDE_COLS:
        return _plain(state, width, phase, color)
    status = state.get("status","UNKNOWN")
    proof = state.get("verification") or {}
    verified = status == "VERIFIED_STRUCTURE" and proof.get("status") == "VERIFIED_STRUCTURE"
    cards = state.get("cards", [])
    join_state = "VERIFIED" if verified else "RUNNING" if phase == "INTEGRATING" else "PROPOSED" if phase == "VERIFYING" else "QUEUED"
    check_state = "VERIFIED" if verified else "RUNNING" if phase=="VERIFYING" else "BLOCKED" if status=="BLOCKED" else "QUEUED"
    branch = [(c.get("id","card") + " [" + c.get("status","QUEUED") + "]",
               c.get("status","QUEUED")) for c in cards]
    left_width = max(82, width - 42)
    following = "─ " + node("독립 검수",check_state,13,color) + "─ " + node(
        "RESULT","VERIFIED" if verified else "QUEUED",8,color)
    route = _branch_rows(branch,"INTEGRATE",join_state,color,tick,
                         card_width=min(29,left_width-62),join_width=13,following=following)
    if not route:
        route = ["  ○ PLAN / awaiting cards"]
    selected = next((c for c in cards if c.get("status")=="RUNNING"),
                    next((c for c in cards if c.get("status")=="QUEUED"), cards[-1] if cards else {}))
    skill = state.get("skill") or {}
    detail = ["ACTIVE CARD" if selected.get("status")=="RUNNING" else "CARD DETAIL", "card     : " + selected.get("id","-"),
              "tool     : " + selected.get("tool","-"),
              "skill    : " + skill.get("name","none"),
              "scope    : " + state.get("source_name","-"),
              "approval : " + ("consumed" if state.get("consumed") else "pending"),
              "evidence : " + ("card verified" if selected.get("receipt") else "pending")]
    if selected.get("change",{}).get("after"):
        detail.append("target   : " + selected["change"]["after"])
    rows = [paint("  kimjang", "1;94",color)+"  / REAL HWPX    "+paint(status,"1;37",color),
            clip("  source: "+state.get("source_name","-")+"  ·  "+state.get("id",""),width-1),
            paint("  TASK ROUTE   ·   "+str(sum(c.get("status")=="RUNNING" for c in cards))+" running / "+str(len(cards))+" cards","94",color)]
    for i in range(max(len(route),len(detail))):
        left = route[i] if i < len(route) else ""
        right = clip(detail[i] if i < len(detail) else "", width-left_width-4)
        rows.append(left+" "*max(0,left_width-width_of(left))+" │ "+paint(right,"94" if i==0 else "37",color))
    rows.append(paint("  "+"─"*(width-3),"2",color))
    rows.append("  "+paint("RECEIPT","94",color)+"  source "+state.get("source_sha256","-")[:12] +
                "   output "+(proof.get("output_sha256","-")[:12] if verified else "pending"))
    rows.append("  original: "+("preserved" if verified and proof.get("original_preserved") else "pending")+
                "   structural: "+("✓ VERIFIED_STRUCTURE" if verified else "pending" if status!="BLOCKED" else "not verified")+
                "   visual: "+("verified" if verified and proof.get("visual_verification") else "not verified"))
    if state.get("reason"):
        rows.append(clip("  ! "+str(state["reason"]),width-1))
    elif events:
        rows.append(clip("  latest: "+events[-1],width-1))
    # Long untrusted names never wrap into the prompt area.
    return rows[:ROUTE_ROWS]


def synthetic_rows(cards, states, verification, final, width, goal="", tick=0, color=False):
    """A real fork/join only when the recorded dependency graph proves it."""
    state_map = {"대기":"QUEUED","작업 중":"RUNNING","변경안 제출":"PROPOSED",
                 "통합":"PROPOSED","검수 통과":"VERIFIED","중단":"BLOCKED","변경 거부":"REJECTED"}
    labels = {"storage":"저장 로직","screen":"설정 화면","summary":"통합 요약"}
    roots = [c for c in cards if not c.get("requires")]
    rest = [c for c in cards if c.get("requires")]
    def cs(c):
        return state_map.get(states.get(c["id"],"대기"),"QUEUED")
    rows = [paint("  kimjang / TASK ROUTE","1;94",color)+"   SYNTHETIC ONLY",
            clip("  목표: "+goal,width-1)]
    if len(rest)==1 and len(roots)>1 and set(rest[0]["requires"])=={c["id"] for c in roots}:
        rows += _branch_rows([(labels.get(c["id"],c["id"])+" ["+states.get(c["id"],"대기")+"]",cs(c)) for c in roots],
                             labels.get(rest[0]["id"],rest[0]["id"]),cs(rest[0]),color,tick)
    else:
        # Arbitrary DAGs must not be falsely shown as independent branches.
        for c in cards:
            rows.append("  "+node(labels.get(c["id"],c["id"]),cs(c),30,color)+
                        clip(" depends: "+", ".join(c.get("requires",[])),width-34))
    checked = verification=="검수 통과" and final=="검수 통과"
    rows.append("  "+node("독립 검수 ["+verification+"]", "VERIFIED" if checked else "RUNNING" if verification=="검사 중" else "QUEUED",39,color))
    rows.append("  RESULT: "+("✓ VERIFIED" if checked else "pending" if not final else final))
    rows.append("  "+paint("RECEIPT","94",color)+"  independent snapshot evidence shown below after completion")
    return rows[:ROUTE_ROWS]


# Agent routes are sequential unless a real document child reports otherwise.
AGENT_ROWS = 14
_AGENT_LABELS = {
    "mcp.builtin.text.stats": "글자 수 계산",
    "mcp.builtin.text.sha256": "SHA-256 계산",
    "document.inspect": "문서 읽기",
    "document.search": "문서 내용 검색",
    "document.replace": "문서 내용 수정",
    "file.search": "파일·코드 검색",
    "file.replace": "파일 사본 수정",
}
_AGENT_STATES = {
    "QUEUED": ("○","대기","2"), "RUNNING": ("◉","실행 중","96"),
    "VERIFIED": ("✓","검수 통과","32"), "COMPLETED_READ_ONLY": ("◇","읽기 완료","36"),
    "COMPLETED_UNVERIFIED": ("◇","완료 · 미검증","33"),
    "BLOCKED": ("!","중단","31"), "CANCELLED": ("×","취소","33"),
}


def agent_label(tool):
    return _AGENT_LABELS.get(tool, str(tool))


def agent_snapshot(state):
    """Only known, bounded display data; never retain approval or raw arguments."""
    steps = []
    for step in state.get("steps", [])[:8]:
        tool = clip(step.get("tool",""), 100)
        status = step.get("status","UNKNOWN")
        summary = ""
        receipt = step.get("receipt") or {}
        if status == "VERIFIED" and receipt.get("agent_independent_verification") is True:
            data = receipt.get("result") or {}
            data = data.get("structuredContent") if isinstance(data,dict) else None
            if isinstance(data,dict):
                if tool == "mcp.builtin.text.stats" and all(
                    type(data.get(k)) is int and 0 <= data[k] <= 10**12
                    for k in ("characters","utf8_bytes","words")
                ):
                    summary = f"{data['characters']}자 · {data['utf8_bytes']}B · {data['words']}단어"
                elif tool == "mcp.builtin.text.sha256":
                    digest = data.get("sha256")
                    if isinstance(digest,str) and re.fullmatch(r"[0-9a-f]{64}",digest):
                        summary = digest[:12] + "…"
        elif status == "COMPLETED_READ_ONLY" and tool == "document.search":
            data = receipt.get("result")
            if isinstance(data,dict) and type(data.get("matched_segments")) is int and data["matched_segments"]>=0:
                summary = f"{data['matched_segments']}개 발견 · 읽기 완료"
        steps.append({"tool":tool,"status":status,"summary":summary})
    return {"status":state.get("status","UNKNOWN"),"consumed":bool(state.get("consumed")),
            "steps":steps,
            "structure_verified":(state.get("verification") or {}).get("status") == "VERIFIED_STRUCTURE"}


def agent_child_snapshot(data):
    return {"status":data.get("status","UNKNOWN"),
            "cards":[{"status":c.get("status","UNKNOWN")} for c in data.get("cards",[])[:8]]}


def agent_rows(state, width, phase="", tick=0, color=False, *, document=None):
    """Compact actual task rows; no percentages, fake parallelism or raw logs."""
    shown = state if state.get("steps") and "summary" in state["steps"][0] else agent_snapshot(state)
    status = shown["status"]
    steps = shown["steps"]
    verified = sum(s["status"] == "VERIFIED" for s in steps)
    rows = [("  kimjang / 작업 실행  ·  " + status, "1;37"),
            ("  " + ("승인 확인" if shown["consumed"] else "승인 대기") + "  ·  실제 도구 " + str(len(steps)) + "개", "2")]
    for i, step in enumerate(steps):
        mark,label,tone = _AGENT_STATES.get(step["status"],("·",step["status"],"2"))
        if step["status"] == "RUNNING":
            mark = ("◐","◓","◑","◒")[tick % 4]
        branch = "└─" if i == len(steps)-1 else "├─"
        detail = step["summary"] or label
        rows.append((f"  {branch} {mark}  {agent_label(step['tool'])}  ·  {detail}",tone))
    if document:
        cards = document.get("cards",[])
        count = sum(c.get("status")=="VERIFIED" for c in cards)
        rows.append((f"     문서 카드 {count}/{len(cards)} · {document.get('status','UNKNOWN')}","36"))
    # A final job-level success requires the controller's real final state;
    # a RUNNING job can have every individual receipt but is not yet finished.
    if status in {"VERIFIED","VERIFIED_STRUCTURE"} and verified == len(steps) and steps:
        if status != "VERIFIED_STRUCTURE" or shown["structure_verified"]:
            check = f"  ✓ 독립 검수  ·  {verified}/{len(steps)}"
            if status == "VERIFIED_STRUCTURE":
                check += "  ·  시각적 조판 별도 확인"
            rows.append((check,"32"))
        else:
            rows.append(("  ! 구조 검수 기록 없음","31"))
    else:
        check = f"  ◇ 독립 검수  ·  {verified}/{len(steps)}"
        if status == "RUNNING":
            check += "  ·  최종 확인 대기"
        if status in {"BLOCKED","CANCELLED"}:
            check += "  ·  작업 중단"
        if status in {"COMPLETED_READ_ONLY","COMPLETED_UNVERIFIED"}:
            check += "  ·  전체 독립 검증 아님"
        rows.append((check,"33" if status not in {"RUNNING","WAITING_APPROVAL"} else "2"))
    return [paint(clip(line,max(0,width-1)),tone,color) for line,tone in rows]
