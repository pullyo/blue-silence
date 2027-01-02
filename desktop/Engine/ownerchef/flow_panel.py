"""Self-contained run report and optional desktop approval windows."""

import json
from html import escape


def sections(row):
    cfg = row["contract"]
    plan = cfg["plan"]
    yield (
        "작업 순서",
        [f"{i}차   " + " · ".join(paths) for i, paths in enumerate(plan["waves"], 1)],
    )
    yield (
        "실제 배정",
        [f"#{i}    " + " · ".join(batch) for i, batch in enumerate(row["batches"], 1)],
    )
    yield (
        "모델 호출",
        [
            f"{r['attempt']}차   {r['profile']}   {r['role']} × {r['count']}   단가 {r['price']}"
            for r in row.get("routes", [])
        ],
    )
    yield (
        "검증 결과",
        [
            f"{p['attempt']}차   {p['passed']}/{p['reported_tests']}   {p['outcome']}   "
            + " · ".join(d.get("test", "") for d in p["diagnostics"])
            for p in row["proofs"]
        ],
    )
    yield (
        "독립 검수",
        [
            ("통과" if r["accepted"] else "반려") + "   " + r["candidate_sha256"][:16]
            for r in row["reviews"]
        ],
    )
    yield (
        "실행 관리",
        [
            f"{e['attempt']}차   {e['kind']}   {e['state']}"
            for e in row.get("runtime", [])
        ],
    )
    yield "상태 기록", [f"{e['attempt']}차   {e['status']}" for e in row["events"]]


def summary(row):
    cfg = row["contract"]
    plan = cfg["plan"]
    return [
        ("대상 파일", len(plan["targets"])),
        ("동시 작업 상한", cfg["concurrency"]),
        ("호출", f"{row['calls']} / {cfg['budget']}"),
        ("위험도", plan["risk"]),
        ("예약 비용", row.get("spent", 0) if cfg.get("policy") else "미설정"),
    ]


def render(row):
    cards = "".join(
        f"<div>{k}<strong>{escape(str(v))}</strong></div>" for k, v in summary(row)
    )
    panels = ""
    for title, items in sections(row):
        li = "".join("<li>" + escape(str(v)) + "</li>" for v in items)
        panels += f"<details open><summary>{title}</summary><ul>{li or '<li>기록 없음</li>'}</ul></details>"
    return (
        """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>블루씰 작업 기록</title><style>
*{box-sizing:border-box}body{margin:0;background:#161616;color:white;font:16px/1.6 system-ui}
main{max-width:1000px;padding:5vw 4vw;margin:auto}header{font-size:14px;color:#ddd;letter-spacing:.09em}
h1{margin:12px 0 24px;font-size:clamp(22px,5vw,40px);overflow-wrap:anywhere}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:32px}
div,details{padding:16px 20px;border:1px solid #575757;border-radius:10px;background:#262626}
div{font-size:14px;color:#eee}strong{display:block;color:#fff;font-size:21px}details{margin-bottom:12px}
summary{cursor:pointer;font-weight:700}ul{list-style:none;margin:12px 0 0;padding:0}
li{border-top:1px solid #444;padding:8px 0;font:15px/1.6 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
</style><main><header>BLUSIL　 /　 작업 기록　 ·　 """
        + escape(row["id"][:12])
        + "</header><h1>"
        + escape(row["status"])
        + "</h1><section>"
        + cards
        + "</section>"
        + panels
        + "</main></html>"
    )


def approve(stage, display, row):
    try:
        import tkinter as tk
        from tkinter.scrolledtext import ScrolledText
    except ImportError as exc:
        raise ValueError("Tk unavailable; use terminal approvals") from exc
    try:
        win = tk.Tk()
    except tk.TclError as exc:
        raise ValueError("desktop unavailable; use terminal approvals") from exc
    win.title("블루씰  /  " + row["status"])
    win.geometry("960x710")
    notice = {
        "plan": "작업 범위와 모델 호출 승인",
        "copy": "별도 사본 생성 승인",
        "send_workers": "표시된 작업 자료를 외부 Codex로 전송",
        "send_review": "표시된 검수 자료를 외부 Codex로 전송",
        "test": "신뢰한 코드만 승인하세요. 시험이 현재 사용자의 OS 권한으로 실행됩니다.",
        "accept": "검증한 사본 채택 · 원본은 유지됩니다.",
    }
    tk.Label(win, text=notice[stage], font=("Helvetica", 17, "bold"), pady=14).pack()
    tk.Label(win, text="     ".join(f"{k}  {v}" for k, v in summary(row))).pack()
    bottom = tk.Frame(win)
    bottom.pack(side="bottom", pady=15)
    result = []

    def end(choice):
        result.append(choice)
        win.destroy()

    for title, choice in [("보류", False), ("취소", None), ("현재 단계 승인", True)]:
        tk.Button(bottom, text=title, command=lambda c=choice: end(c)).pack(
            side="left", padx=12
        )
    box = ScrolledText(win, wrap="word", bg="#262626", fg="white", padx=16, pady=12)
    box.pack(fill="both", expand=True, padx=18, pady=10)
    box.insert(
        "end",
        display
        + "\n\n"
        + json.dumps(dict(sections(row)), ensure_ascii=False, indent=2),
    )
    box.configure(state="disabled")
    win.mainloop()
    if result == [None]:
        raise KeyboardInterrupt
    return result == [True]
