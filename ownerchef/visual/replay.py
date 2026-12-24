"""Bounded, presentation-only replay of observed controller events.

Recording never waits. Playback happens only after execution and the state lock
have finished. It is labelled as recorded history, never as a live worker.
"""
from copy import deepcopy
import os
import select
import shutil
import sys
import time

from . import route

REVIEW_SECONDS = 1.15
FAST_SECONDS = 3.0
MAX_FRAMES = 32


class ReviewTimeline:
    def __init__(self, command):
        self.command = command
        self.started = time.monotonic()
        self.elapsed = None
        self.frames = []
        self.cards = []
        self.states = {}
        self.goal = ""
        self.verification = "대기"
        self.omitted = 0
        self.agent = None
        self.agent_document = None

    @property
    def fast(self):
        return self.elapsed is not None and self.elapsed < FAST_SECONDS

    @staticmethod
    def _document(data):
        proof = data.get("verification") or {}
        # Whitelist only the visual fields; do not retain tokens, raw intents or
        # complete document contents, even when passed the final status object.
        result = {k: deepcopy(data.get(k)) for k in
                  ("id","mode","status","reason","source_name","source_sha256","consumed","skill")
                  if data.get(k) is not None}
        result["cards"] = [{"id": c.get("id",""), "status": c.get("status","QUEUED"),
                            "tool": c.get("tool",""), "receipt": bool(c.get("receipt")),
                            "change": {"after": route.clip(c.get("change",{}).get("after",""),80)}}
                           for c in data.get("cards",[])[:8]]
        result["verification"] = {k: deepcopy(proof[k]) for k in
            ("status","original_preserved","visual_verification","source_sha256",
             "output_sha256","verified_matches") if k in proof} or None
        return result

    def _append(self, phase, *, document=None, final=None, agent=None, agent_document=None):
        frame = {"phase": phase, "t": time.monotonic()-self.started,
                 "cards": deepcopy(self.cards), "states": dict(self.states),
                 "goal": self.goal, "verification": self.verification,
                 "final": final, "document": document,
                 "agent": agent, "agent_document": agent_document}
        if len(self.frames) == MAX_FRAMES:
            self.frames.pop(1)
            self.omitted += 1
        self.frames.append(frame)

    def event(self, kind, payload):
        if self.command == "agent":
            if kind == "agent_state":
                phase,data=payload
                self.agent=route.agent_snapshot(data)
                if phase != "DOCUMENT_RUNNING":
                    self.agent_document=None
                self._append(phase,agent=self.agent,agent_document=self.agent_document)
            elif kind == "document_state" and self.agent is not None:
                phase,data=payload
                self.agent_document=route.agent_child_snapshot(data)
                self._append("DOCUMENT_"+phase,agent=self.agent,agent_document=self.agent_document)
            return
        if kind == "document_state":
            phase,data = payload
            self._append(phase, document=self._document(data))
            return
        if self.command == "document":
            return  # Only durable document snapshots are replayable.
        if kind == "plan":
            cards, done = payload
            self.cards = [{"id": c["id"], "requires": list(c.get("requires",[]))}
                          for c in cards[:8]]
            self.states = {c["id"]: "통합" if c["id"] in done else "대기" for c in self.cards}
            self.goal = route.clip(" · ".join(dict.fromkeys(c.get("goal","") for c in cards)), 140)
            self.verification = "대기"
            self._append("PLAN")
        elif kind == "batch":
            for key in self.states:
                if self.states[key]=="변경안 제출":
                    self.states[key]="통합"
            for key in payload:
                if key in self.states:
                    self.states[key]="작업 중"
            self._append("BATCH")
        elif kind == "card":
            key,outcome = payload
            if key in self.states:
                self.states[key]={"PROPOSED":"변경안 제출","BLOCKED":"중단","REJECTED":"변경 거부"}.get(outcome,outcome)
            self._append("CARD" if outcome=="PROPOSED" else "ATTENTION")
        elif kind == "verify":
            self.verification = "검사 중"
            self._append("VERIFY")

    def finish(self, result):
        if not isinstance(result,dict) or "status" not in result:
            return
        self.elapsed = time.monotonic()-self.started
        status = result["status"]
        if self.command=="agent":
            self._append("RESULT",agent=route.agent_snapshot(result),final=status)
            return
        if self.command=="document":
            if result.get("mode")=="REAL_HWPX":
                self._append("RESULT",document=self._document(result),final=status)
            return
        if status=="VERIFIED" and result.get("verification"):
            self.verification = "검수 통과"
            self.states={key:"검수 통과" for key in self.states}
            final="검수 통과"
        else:
            if self.verification=="검사 중":
                self.verification="검수 미통과"
            final=status
        self._append("RESULT",final=final)

    def auto_frames(self):
        if self.command=="agent":
            return self.frames if len(self.frames)<=6 else self.frames[:2]+self.frames[-4:]
        important=[f for f in self.frames if f["phase"] in
                   {"PLAN","BATCH","RUNNING","ATTENTION","INTEGRATING","VERIFY","VERIFYING","RESULT"}]
        # Long jobs are still inspectable via /timeline; automatic review stays short.
        return important if len(important)<=6 else important[:2]+important[-4:]

    def render(self, frame, cols, color):
        if frame["agent"] is not None:
            return route.agent_rows(frame["agent"],cols,frame["phase"],color=color,
                                    document=frame["agent_document"])
        if frame["document"] is not None:
            return route.document_rows(frame["document"],cols,frame["phase"],color=color)
        if cols>=route.WIDE_COLS:
            return route.synthetic_rows(frame["cards"],frame["states"],frame["verification"],
                                        frame["final"],cols,frame["goal"],color=color)
        rows=["  TASK ROUTE · SYNTHETIC ONLY"]
        rows += ["  "+key+" ["+state+"]" for key,state in frame["states"].items()]
        rows += ["  독립 검수 ["+frame["verification"]+"]",
                 "  RESULT: "+(frame["final"] or "pending")]
        return [route.clip(line,cols-1) for line in rows]

    def summary(self):
        lines=["  RECORDED TIMELINE · 다시 실행하지 않음"]
        for f in self.frames:
            d=f["document"]
            a=f["agent"]
            if a:
                detail=", ".join(route.agent_label(s["tool"])+":"+s["status"] for s in a["steps"])
                lines.append(f"  +{f['t']:.3f}s  {f['phase']}  {detail}  {a['status']}")
                continue
            detail=(", ".join(c["id"]+":"+c["status"] for c in d["cards"]) if d else
                    ", ".join(key+":"+val for key,val in f["states"].items()))
            result=(d.get("status","") if d else f["final"] or "")
            lines.append(f"  +{f['t']:.3f}s  {f['phase']}  {detail}  {result}")
        if self.omitted:
            lines.append(f"  이전 기록 {self.omitted}개 생략")
        return lines

    def play(self, *, automatic=False, stream=None, stdin=None):
        stream=stream if stream is not None else sys.stdout
        stdin=stdin if stdin is not None else sys.stdin
        frames=self.auto_frames() if automatic else self.frames
        if not frames:
            return False
        size=shutil.get_terminal_size((80,24))
        live=(stream.isatty() and stdin.isatty() and size.lines>=12 and
              os.environ.get("TERM","").startswith(("xterm","rxvt","alacritty")) and
              not any(k in os.environ for k in ("NO_COLOR","OWNER_CHEF_NO_MOTION","TMUX","STY")))
        if automatic and (not self.fast or len(frames)<3 or not live):
            return False
        if not live:
            if not automatic:
                for line in self.summary():
                    print(line,file=stream)
            return False
        moved=False
        try:
            fd=stdin.fileno()
            # Never steal a keystroke or consume input. Buffered commands skip review.
            if select.select([fd],[],[],0)[0]:
                if not automatic:
                    for line in self.summary(): print(line,file=stream)
                return False
            stream.write("\n"*size.lines)
            moved=True
            max_rows=0
            for i,f in enumerate(frames,1):
                if shutil.get_terminal_size((80,24))!=size:
                    break
                title=f"  REPLAY · 기록 재생 {i}/{len(frames)} · +{f['t']:.3f}s · 실행 종료 / Enter로 건너뜀"
                rows=[route.paint(route.clip(title,size.columns-1),"1;94",True)]
                rows+=self.render(f,size.columns,True)[:size.lines-3]
                max_rows=max(max_rows,len(rows))
                pieces=[]
                for n in range(max_rows):
                    pieces.append(f"\x1b[{n+1};1H\r\x1b[2K"+(rows[n] if n<len(rows) else "")+"\x1b[0m")
                stream.write("".join(pieces)+f"\x1b[{size.lines};1H")
                stream.flush()
                if select.select([fd],[],[],REVIEW_SECONDS)[0]:
                    break
        except (OSError,ValueError):
            return False
        finally:
            if moved:
                try:
                    stream.write(f"\x1b[{shutil.get_terminal_size((80,24)).lines};1H\r")
                    stream.flush()
                except (OSError,ValueError):
                    pass
        return True
