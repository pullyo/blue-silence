"""Standalone ANSI layout prototype: no model, workspace, or job execution."""
from . import mascot
from .startup import cells,fit
import re
BLUE="38;2;128;184;244"; MUTED="38;2;130;148;169"; WHITE="38;2;222;232;244"; GREEN="38;2;104;210;172"; AMBER="38;2;245;190;111"
def tone(t,code):return f"\x1b[{code}m{t}\x1b[0m"
def render(state,width=100,height=28):
 if state not in {"start","chat","work"}:raise ValueError("unknown view")
 if width<76 or height<22:raise ValueError("preview requires 76x22")
 rows=[""]
 sprite=mascot.terminal_rows(compact=True,tiny=True,state="working" if state=="work" else "idle")
 for i,r in enumerate(sprite):
  title=tone("BLUE SILENCE", "1;"+BLUE)+tone("   v0.1",MUTED) if i==1 else ""
  rows.append("  "+r+"   "+title)
 rows.append("  "+tone("─"*(width-4),"38;2;43;61;82"))
 if state=="start":
  # One light shared panel under the unframed identity header.
  border="38;2;49;72;100";inner=width-6;left=(inner-1)//2;right=inner-left-1
  def pad(a,w):
   plain=re.sub(r"\x1b\[[0-9;]*m","",a)
   return a+" "*max(0,w-cells(plain))
  def pair(a,b):
   return "  "+tone("│",border)+" "+pad(a,left-2)+" "+tone("│",border)+" "+pad(b,right-2)+" "+tone("│",border)
  rows.extend(["","  "+tone("╭"+"─"*left+"┬"+"─"*right+"╮",border),
   pair(tone("새 세션","1;"+WHITE)+"  "+tone("● 준비",GREEN),tone("빠른 시작","1;"+WHITE)),
   pair(tone("대화 모델",MUTED)+"  미지정",tone("/setup",BLUE)+"   모델 및 작업 공간 설정"),
   pair(tone("코딩",MUTED)+"  미지정   "+tone("문서",MUTED)+"  미지정",tone("/demo",BLUE)+"    작업 흐름 체험"),
   pair(tone("추론",MUTED)+"  미지정",tone("/status",BLUE)+"  작업 현황"),
   pair(tone("작업 공간",MUTED)+"  미지정",tone("/inspect",BLUE)+" 검수 근거 확인"),
   pair(tone("실행 정책",MUTED)+"  계획만",tone("/help",BLUE)+"    전체 명령어"),
   "  "+tone("├"+"─"*left+"┼"+"─"*right+"┤",border),
   pair(tone("연결 상태","1;"+WHITE),tone("최근 작업","1;"+WHITE)),
   pair(tone("○",MUTED)+"  모델 설정을 시작하세요",tone("아직 작업 기록 없음",MUTED)),
   pair(tone("○",MUTED)+"  원본 수정 권한 없음",tone("대화나 작업을 시작하면 여기에 표시",MUTED)),
   "  "+tone("╰"+"─"*left+"┴"+"─"*right+"╯",border),
   "","  "+tone("요청 → 계획 → 실행 → 독립 검수",BLUE),
   "  "+tone("어떤 작업을 함께 진행할까요?",WHITE)])
 elif state=="chat":
  rows.extend(["  "+tone("모델",MUTED)+"  Codex  ·  "+tone("작업 공간",MUTED)+"  demo-project  ·  "+tone("정책",MUTED)+"  계획만",
   "","  "+tone("YOU", "1;"+BLUE),"  이 프로젝트의 테스트 실패 원인을 찾아줘.",
   "","  "+tone("BLUSIL","1;"+WHITE),"  관련 코드와 실패한 테스트를 먼저 살펴볼게요.",
   "  원본 파일을 수정하기 전에는 변경 범위와 검수 방법을 보여드릴게요.",
   "","  "+tone("YOU","1;"+BLUE),"  수정하지 말고 원인 분석만 해줘.",
   "","  "+tone("BLUSIL","1;"+WHITE),"  알겠어요. 이번 작업은 읽기 전용으로 진행할게요."])
 else:
  rows.extend(["  "+tone("모델",MUTED)+"  Codex  ·  "+tone("작업 공간",MUTED)+"  demo-project  ·  "+tone("정책",MUTED)+"  계획만",
   "","  "+tone("YOU","1;"+BLUE),"  테스트 실패 원인을 조사하고 해결 방법을 정리해줘.",
   "","  "+tone("BLUSIL","1;"+WHITE),"  3개 작업으로 나눠 확인하고 있어요.",
   "","  "+tone("작업 진행", "1;"+BLUE)+"  "+tone("2 / 3 완료",MUTED),
   "  "+tone("✓",GREEN)+"  Context Retrieval      관련 파일·실패 기록 확인",
   "  "+tone("✓",GREEN)+"  Worker 01              재현 조건 분리",
   "  "+tone("●",BLUE)+"  Worker 02              수정 후보 검토 중",
   "  "+tone("○",MUTED)+"  Independent Verifier   증거 대기",
   "","  "+tone("승인",AMBER)+"  변경은 아직 실행되지 않았어요.",
   "  "+tone("/status",BLUE)+" 상세 상태    "+tone("/inspect",BLUE)+" 검수 근거    "+tone("/pause",BLUE)+" 일시 중지"])
 while len(rows)<height-3:rows.append("")
 rows.append("  "+tone("─"*(width-4),"38;2;43;61;82"))
 rows.append("  "+tone("blusil ❯", "1;"+BLUE)+"  "+tone("무엇을 할까요?",MUTED))
 rows.append("  "+tone("/help  명령어   ·   Enter  전송",MUTED))
 for row in rows:
  plain=re.sub(r"\x1b\[[0-9;]*m","",row)
  assert cells(plain)<width,(state,plain)
 return rows
if __name__=="__main__":
 import argparse
 a=argparse.ArgumentParser();a.add_argument("state",choices=("start","chat","work"));args=a.parse_args()
 print("\n".join(render(args.state)))
