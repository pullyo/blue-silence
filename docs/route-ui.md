# Blue Silence task route

The regular interactive console (`./blusil`) now uses a compact subway-style
task route in terminals at least 120 columns by 26 rows. The old card
presentation remains available for smaller terminals, and plain progress is
used for pipes, NO_COLOR, or OWNER_CHEF_NO_MOTION. A resized live board releases
its reserved terminal region; the controller continues independently.

- A synthetic plan draws a fork/join only when its recorded dependencies prove
  that topology. Other graphs show actual dependency IDs.
- Real HWPX cards share an immutable source: the route identifies each card's
  recorded queued/running/verified state, not guessed percentages. At most two
  card workers are running together.
- The right-hand panel identifies the selected card, tool, skill, input file,
  consumed approval (never the token), and available card receipt.
- Integration and independent structural verification are distinct stages.
  A final green result requires the persisted, independently checked receipt;
  visual layout is explicitly not verified.
- `/document-status JOB_ID` displays the same read-only presentation;
  `/document-resume JOB_ID` uses the live board for safely paused jobs.
  Existing JSON command-line interfaces remain unchanged.

To see real activity:

```sh
cd ~/Projects/blue-silence
./blusil
```

Use `/document "source.hwpx" "output-folder"` and a natural-language edit,
review the exact plan, then confirm with YES. The original is preserved.
The `/demo` path remains synthetic; it is not an actual model run.
The subway metaphor is inspired by Benji's [CLI Kit](https://github.com/benjilx/cli-kit);
this renderer implements Blue Silence's own state-based layout.

## Review fast jobs

For a completed run shorter than three seconds, an interactive color terminal
automatically replays the recorded major transitions at 1.15 seconds per frame,
after the controller has finished and released the SQLite/file lock.
The header explicitly says REPLAY. Input skips the review without being
consumed. The actual work is never slowed or repeated. `/replay` shows the
latest recorded run again; `/timeline` lists elapsed timestamps and statuses.
The history is bounded and lives in the current console session. Reduced-motion
and non-TTY sessions do not auto-replay.

### 실제 에이전트 도구 실행 화면

자연어 입력 및 `/agent`는 등록 도구의 실제 실행 의도와 영수증을
작업명 중심으로 표시한다. 승인 화면에서는 정확한 도구 이름과 인자를
계속 보여주며, 승인 후에는 같은 자리의 대기/실행/검수 상태만 갱신한다.
첫 번째 도구의 검수가 끝나도 나머지 호출 또는 독립 검수가 완료되기 전에는
전체 검수 통과로 표시하지 않는다. 외부 도구의 미검증 결과와 문서 구조 검증
(시각적 조판 미검증)을 명확히 구분한다.

- `/agent-status <작업 ID>`: 상세 도구·결과·검수 기록 확인.
- `/timeline`: 현재 세션의 실제 상태 변경과 소요 시간.
- `/replay`: 실행 없이 실제 기록 재생. 빠른 작업은 실행 종료 후 자동 재생.
- 좁은 터미널, 파이프, 모션 제한 환경에서는 최종 작업 요약으로 폴백.
- 재생 기록에 승인 토큰, 정확한 호출 인자, 임의 도구 원문을 보존하지 않는다.

화면 변경은 실행 권한, 승인 조건, SQLite 단일 쓰기 또는 검수 기준을 바꾸지 않는다.

### 기본 화면과 상세 화면

빈 Enter는 실행하지 않으며 합성 데모는 `/demo`로 명시적으로 선택한다.
일반 완료 화면에는 작업 상태, 카드, 변경 파일, 중단 사유만 표시한다.
책갈피 JSON, 전체 스냅샷 및 검수 영수증은 `/inspect`에서 계속 확인 가능하다.
기존 JSON CLI와 SQLite 기록/검수 불변식은 유지한다.
