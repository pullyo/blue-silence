# blue-silence v0.1 · 합성 실행 데모

Task Planner(고정 작업 정의) → 작업 카드 → 준비된 카드 배정(최대 2장 동시) →
분리된 Git worktree의 모의 Execution Engine → Orchestrator 통합 → Independent Verifier.

실제 프로젝트 지원이나 OS 샌드박스가 아닙니다. Python 3.11+와 로컬 Git만
필요합니다. 외부 Python 패키지, 네트워크, 모델 API, Hermes/OMH가 필요 없습니다.
합성 텍스트 파일만 지원하고 임의 셸 명령이나 작업자가 만든 파일은 실행하지 않습니다.
이 합성 데모의 Task Planner는 지정된 고정 작업 정의를 작업 카드로 바꿉니다. 자유문장으로 계획을
생성하지 않습니다. 직접 작성한 단일 카드나 {id, cards} 작업 명세도 받습니다.

## 요구사항과 이름

- Python 3.11+와 로컬 Git이 필요합니다. 지원 환경은 POSIX Linux와
  macOS입니다. 상태 잠금에 `fcntl.flock`을 사용하므로 Windows에서는
  네이티브 실행 대신 WSL2의 Linux 환경에서 실행하세요.
- 제품·저장소 이름은 blue-silence(블루씰), 기본 CLI는 `blusil`입니다. 기존 `./kimjang`도 호환 명령으로 유지합니다. 기존 구현과
  로컬 상태의 호환성을 위해 내부 패키지 `ownerchef`, 상태 디렉터리
  `.owner-chef-state`, 레거시 진입점 `python3 -B -m ownerchef`를 유지합니다.

[한국어 빠른 시작](../README.ko.md)

## 맥 터미널에서 시작

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
./blusil
```

설정 후 콘솔에서 `/demo`를 명시적으로 입력하면 합성 데모를 실행합니다. 빈 Enter는 작업을 시작하지 않습니다.
기존 설치는 프로젝트 폴더에서 `./blusil`을 실행하면 됩니다.
기존 `python3 -B -m ownerchef` 명령도 계속 사용할 수 있습니다.

## JSON 명령으로 데모 실행

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json
./blusil --state "$state" status settings
./blusil --state "$state" verify settings
```

정상 상태는 READY_TO_VERIFY → VERIFIED입니다. start의 attempt_log에서
storage와 screen의 실행 구간이 겹치고 summary는 그 둘이 끝난 뒤 시작합니다.
시간은 같은 컴퓨터 내 비교를 위한 단조 시계 나노초 값입니다. Git 작업 공간
준비는 직렬이며, 모의 워커 실행 구간만 병렬입니다.

같은 셸에서 중단된 데모에 대해
`./blusil --state "$state" resume settings`를 실행합니다.
영수증 없는 실행 의도는 BLOCKED로 남기며 자동 재실행하지 않습니다.
검수 실패 시 관련 카드와 그 후속 카드를 예산 안에서 한 번 재배정합니다.
재배정 후 READY_TO_VERIFY이면 verify를 다시 실행합니다. 결과는 JSON의
status를 기준으로 읽으세요. 종료 코드 2는 잘못된 입력 또는 실행 환경 오류입니다.

## 경계와 증거

- 제어기만 SQLite에 씁니다. 의도와 멱등 키를 먼저 저장하고 영수증과 통합
  결과는 같은 트랜잭션에 기록합니다.
- 알려진 합성 경로만 수정할 수 있고, 새 파일·삭제·테스트 변경은 허용하지 않습니다.
  동시 수정 범위가 겹치면 자동으로 덮어쓰지 않습니다.
- 검수기는 변경된 코드를 실행하지 않고, 저장된 스냅샷과 현재 산출물 해시를
  확인한 뒤 고정 조건을 검사합니다. 이전 검수 기록은 보관되지만, 산출물 변경 후
  status/verify에서 현재 완료 판정에는 사용되지 않습니다.
- 문맥 상한은 호출당 UTF-8 직렬화 바이트 8,000(토큰의 근사 단위)과
  카드별 누적 입력량, 총 12회 호출입니다. 캐시 히트도 문맥 입력량에는 포함합니다.
  실제 모델 토크나이저나 비용·성능 수치가 아닙니다.
- 상태 디렉터리는 로컬 사용자가 관리하는 신뢰 경계입니다. 적대적인 프로세스와
  동시 파일 변경을 견디는 보안 경계, 실사용 프로젝트 실행은 범위 밖입니다.

## 파일

- ownerchef/chef.py, contracts.py: 작업 분해, 카드 검증
- ownerchef/controller.py, store.py: 배정/상태/재개와 SQLite 기록
- ownerchef/worker.py, workspace.py: 모의 실행 엔진/문맥 조립과 합성 Git 작업 영역
- ownerchef/verifier.py, __main__.py: 검수와 CLI
- examples/settings-demo.json, tests/test_cli.py, docs/implementation-plan.md

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

## 터미널 콘솔

```sh
./blusil
```

`blusil ❯`에서 첫 입력으로 Enter를 누르거나 `/demo`를 입력하면 새 모의 작업을
엽니다. 넓은 터미널은 작업 카드가 한 줄에서 갱신되고, 좁은 창이나 파일로
출력할 때는 각 카드를 텍스트로 남깁니다. 작업 목표, 병렬 배정, 통합과 독립
검수를 화면에서 확인할 수 있습니다.

- `/inspect`: 가장 최근 등록된 작업의 변경 파일, 검수 이름과 종료 코드,
  로그와 스냅샷 해시를 확인합니다. 특정 작업은 `/inspect <작업 ID>`로 엽니다.
  산출물이 바뀌면 과거 검수 기록은 남아도 현재 통과로 표시하지 않습니다.
- `/status`: 작업 목록과 현황. `/start "경로에 공백이 있는 파일.json"`: 작업 명세 열기.
- `/help`: 전체 명령. `/exit`: 종료.

콘솔은 일반 문장이나 임의 셸 명령을 실행하지 않습니다. 모드를 명시하려면
`./blusil shell`을 사용하세요.

`./blusil`은 프로젝트의 기존 `.owner-chef-state`를 그대로 사용합니다.
별도 상태를 원하면 `--state <경로>`를 지정할 수 있습니다.
기존 번호 메뉴는 `./blusil ui`에서, JSON 자동화는
기존 `start`·`status`·`resume`·`verify` 명령에서 그대로 쓸 수
있습니다. 새 UI는 `ownerchef/console.py`에 있습니다.

맥 기본 터미널의 기본 시작 화면은 그림 없이 이름, 모의 모드, 자주 쓰는 명령을
먼저 표시합니다. 창이 좁으면 기호를 빼고 명령을 여러 줄로 나눕니다.

가마솥 애니메이션을 다시 보려면 `OWNER_CHEF_BANNER=cauldron ./blusil`를
실행하세요. 충분히 넓은 컬러 창에서는 첫 입력을 기다리는 동안 김과 거품이 움직입니다.
`OWNER_CHEF_NO_MOTION=1`을 주면 움직이지 않습니다.

iTerm2의 직접 세션은 내장 GIF를 표시합니다. 별도 `imgcat` 설치는 필요하지 않습니다.
iTerm2에서도 텍스트 시작 화면을 쓰려면
`OWNER_CHEF_BANNER=minimal ./blusil`를 실행하세요.

## 좌우 분할 터미널

```sh
./blusil split
```

왼쪽은 로컬 영상의 흑백 문자 프레임, 오른쪽은 기존 작업 명령과 검수 로그입니다.
맥의 FFmpeg로 영상만 디코딩하며 소리는 나지 않습니다.
기본 파일은 `~/.local/share/owner-chef/bad-apple.mp4`입니다.
다른 로컬 MP4는 `split --video "/경로/영상.mp4"`로 고를 수 있습니다.
`/video`는 처음부터 재생, `/stop`은 정지, `/exit`는 종료입니다.
창이 좁거나 낮으면 오른쪽 터미널만 표시됩니다.
영상 파일은 저장소에 포함하지 않습니다.
출처: [Bad Apple!! 그림자 PV 원본](https://www.nicovideo.jp/watch/sm8628149),
[Internet Archive 보존본](https://archive.org/details/nicovideo-sm8628149).

영상만 터미널에 꽉 차게 재생하려면 `./blusil video`를 실행하세요.
문자 글리프 대신 터미널 칸 전체를 배경색으로 채웁니다. 기본은 가운데를
기준으로 여백 없이 표시하므로 창 비율에 따라 가장자리가 잘릴 수 있습니다.
`video --fit`은 검은 여백을 허용해 전체 장면을 표시합니다.
`q`나 Esc로 종료합니다. 이 모드 역시 무음입니다.

## 오프라인 오케스트레이션

- **변경 기반 배정:** CLI 진입이나 실행 영수증이 커밋된 뒤에만 준비 상태를
  확인합니다. 작업 상태·완료 카드·관련 사실·영수증 수가 같으면 저장된 배정을
  재사용합니다. 별도 백그라운드 프로세스나 폴링은 없습니다.
- **상태와 사실 분리:** SQLite의 `asset_facts`는 합성 파일 경로와 원본
  SHA-256으로 중복을 제거합니다. 요약은 본문을 저장하지 않고 합성 파일이
  준비 표시를 담는지만 코드로 기록합니다. `progress_graph`는 작업별 카드·
  실행 의도·사실·검수 결과를 연결하며, 최종 스냅샷과 맞는 사실에만
  `proves`를 기록합니다. 일반 소스의 심볼 분석은 하지 않습니다.
- **단발성 워커와 로그:** 카드별 격리 worktree에서 고정 Python 자식 프로세스가
  한 번 실행됩니다. 작업 범위 안에서 `Traces.search_traces`와
  `get_trace_excerpt`로 제한된 줄만 조회합니다. 재배정에는 같은 카드나
  직접 선행 카드의 실패 조각을 최대 2개 붙입니다. 텍스트는 비신뢰 데이터로
  표시하고, 전체 대화나 원시 stderr를 보내지 않습니다.
- **모의 라우팅:** 작업 명세 최상위의 `"provider_chain": ["A", "B"]`,
  `"rotate": true`로 교대 배정합니다. 기본은 단일 `mock`입니다.
  프로바이더 실패·429·프로바이더별 예산 소진은 해당 작업에서 30초 제외합니다.
  모든 후보가 제외되면 자동 폴링하지 않고 멈춥니다. 이후 `resume`하며,
  전환 시에도 카드의 기존 시간·시도·문맥 상한은 그대로 적용됩니다.
  실제 제공자 연결이나 네트워크 호출은 없습니다.
- **검수 증거:** 변경된 파일은 실행하지 않습니다. 고정 검수 프로세스의
  실제 종료 코드, 결과 요약, diff 대상 경로와 현재 스냅샷 해시가 모두
  맞아야 새 작업을 VERIFIED로 기록합니다.
- **환경 제한:** Git과 워커·검수 자식은 허용 목록 기반 환경을 사용합니다.
  자격 증명뿐 아니라 대부분의 부모 환경 변수를 넘기지 않습니다. worktree와
  제한된 환경은 OS 수준 파일·네트워크 샌드박스가 아닙니다.

이후 과제: 실제 모델 연결 전 OS 격리 검증, 작업 공간 간 상태 이동,
구조화된 심볼 추출 및 이벤트 소스 통합. 현재 구현은 합성 작업만 다룹니다.

독립 검수가 통과한 뒤에는 영수증이 남고 내부 Git 등록이 일치하는 합성 시도 폴더만
정리합니다. 진행 중·검수 대기·실패한 작업, 검증에 쓰는 고정 결과와 SQLite 기록은
그대로 둡니다. 손상되었거나 예상과 다른 시도 폴더도 자동 삭제하지 않습니다.

## Codex Sol 파일별 함수 선택

기존 합성 워크플로와는 별도로 실제 Codex Sol의 범위 제한 수정 제안 기능을
사용할 수 있습니다. 큰 Python 파일을 포함해 한 요청으로 서로 다른 추적 파일
최대 2개를 선택할 때 `--file-function PATH=NAME[@LINE]`을 각 `--file`마다
한 번씩 지정하세요. 이름은 함수 또는 `Class.method`이고, 함수 전체가 너무 크면
함수 내부 행 번호를 `@LINE`으로 지정합니다. 워커별로 지정된 함수 안의 최대 4KiB
소스 구간만 전송 대상으로 삼으며, 파일당 정확한 텍스트 교체 1건만 허용합니다.
`--function`과 혼용할 수 없고, 누락·중복·미선택 경로·모호한 함수는 전송 승인 전에
거부합니다.

다음 합성 예제는 전송 미리보기만 확인한 뒤 취소합니다. 실제 모델을 호출하지 않습니다.

```sh
pair="$(mktemp -d)"
mkdir -p "$pair/repo" "$pair/out"
printf 'def total(a, b):\n    return a + b\n' > "$pair/repo/calc.py"
printf 'def label_text():\n    return "old"\n' > "$pair/repo/label.py"
git -C "$pair/repo" init -q
git -C "$pair/repo" add calc.py label.py

printf 'NO\n' | ./blusil --state "$pair/state" project parallel-plan "$pair/repo" \
  --output-dir "$pair/out" --file calc.py --file label.py \
  --file-function calc.py=total --file-function label.py=label_text \
  --request 'Multiply in total and return new in label_text' --independent
```

각 함수 2개의 전송 미리보기와 `CANCELLED`가 표시되고 원본과 출력 디렉터리는
변경되지 않습니다. 기본은 순차 제안이며, 두 수정이 독립적이라고 확인했을 때만
`--independent`를 지정합니다. 정적 import 경로로 연결된 파일은 중간 파일을 통한
의존성까지 확인하여 `CODEX_DEPENDENCY_DEFERRED`로 거부하므로 파일 하나씩 요청해야
합니다. 정적 연결이 없다는 사실만으로 실행 시점의 독립성이 보장되지는 않습니다.

실제 사용 시 미리 표시된 소스 구간과 목표를 확인해 OpenAI에 전송해도 되는 경우에만
`YES`를 입력하세요. 별도 검수 세션은 정확한 수정안과 범위·해시를 검토합니다.
통과하더라도 `project edit-run JOB_ID --approval TOKEN`으로 따로 승인해 사본을 만들고,
신뢰하는 테스트 코드에 한해 별도 토큰과 `project test-run JOB_ID --approval TEST_TOKEN
--trust-project-code`로 실행해야 합니다. 원본 작업 트리는 보존하며 실제 OS 수준의
샌드박스를 제공하지 않습니다. 자세한 연결 조건과 사용법은
[확장 기능 빠른 시작](extensions-quickstart.md#4-adopt-an-already-installed-official-cli)을 참고하세요.

## 다른 하네스로 작업 인계

```bash
./blusil handoff settings                  # 기존 작업 ID를 지정
# 대화형 blusil shell에서도 /handoff settings 사용 가능
./blusil handoff settings > settings-handoff.json
# 다른 상태 폴더에서 작업했다면:
./blusil --state "$state" handoff settings
```

`blusil-handoff/v1` JSON에는 작업 목표, 카드 의존관계, 허용·금지 경로와
예산, 남은 작업, 확인된 스냅샷 해시와 변경 경로가 들어갑니다. 검수 결과는
실제 검수 기록이 있고 현재 산출물이 같은 해시일 때만 포함합니다. 산출물이
바뀌거나 검수 기록이 없으면 이전 통과를 내보내지 않습니다. 작업 중 잠금이
걸렸거나 아직 DB에 반영되지 않은 기록이 있으면 인계를 중단합니다.

인계는 읽기 전용입니다. 검수를 새로 실행하거나 실행 권한을 주지 않으며,
파일 본문, 로컬 절대 경로, 원본 로그, 환경 변수는 포함하지 않습니다.
작업 카드에 직접 입력한 목표 문구는 들어가므로 외부에 공유하기 전에
확인하세요. 받는 쪽은 같은 스냅샷임을 먼저 확인해야 하며 JSON 자체를
서명된 증명으로 간주하면 안 됩니다. 이 버전은 합성 작업만 대상으로 하며,
다른 하네스의 자동 가져오기·재개는 제공하지 않습니다.

### 중간 체크포인트 (합성 데모)

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json --one-batch
./blusil --state "$state" checkpoint settings
# 별도 터미널 또는 프로세스에서 같은 로컬 상태 디렉터리를 지정한다.
./blusil --state "$state" checkpoint-inspect settings
```

`checkpoint-inspect`는 로컬 SQLite와 스냅샷을 읽기 전용으로 대조해
`PARTIAL_VERIFIED`, 검증된 `screen`·`storage`, 남은 `summary`를 표시한다.
`start --one-batch`는 배치 한 번만 실행하며, 미완료 작업의 상태는 기존 `RUNNING`으로
남아도 실행 중인 워커는 없다. `checkpoint`는 완료 카드의 고정 검사 영수증을 계약·시도·
스냅샷에 묶는다. 파일이나 영수증이 달라졌거나 미확인 실행 의도가 있으면 거부한다.
다른 시스템의 JSON을 신뢰하거나 작업을 자동 실행하는 기능이 아니다.
완료하려면 같은 상태에서 기존 `resume settings`, `verify settings`를 차례로 실행한다.

### 인계 수신 대조 (읽기 전용)

```sh
# 위의 중간 체크포인트를 별도 보고서로 보낸다.
./blusil --state "$state" checkpoint-inspect settings > settings-checkpoint.json
# 수신 측 별도 프로세스에서 동일한 신뢰된 로컬 증거와 대조한다.
./blusil --state "$state" handoff-check settings settings-checkpoint.json
```

일치하면 `MATCHED_LOCAL_CHECKPOINT`, 재사용 가능한 카드 2개, 남은 카드 1개,
`worker_runs: 0`을 반환한다. 계약·스냅샷·영수증이 현재 로컬 상태와 일치하지
않거나 JSON이 변조되면 거부한다. 보고서는 최대 16KB이며 중복 키도 거부한다.
이 명령은 상태를 쓰거나 작업을 실행하지 않는다. 다른 기기로 증거를 옮기는
기능이나 Hermes/OMH/Codex와의 자동 체크포인트 인계 호환은 아직 제공하지 않는다.
별도 범위 제한 Codex Sol 수정 제안 기능은 위의 [파일별 함수 선택](#codex-sol-파일별-함수-선택)을 참고한다.
로컬 증거와 비교하는 합성 프로토타입이며 서명 검증이나 실행 권한 발급은 아니다.

### 관찰에 묶인 작업과 정확 호출 승인 (합성 데모)

기본 데모에는 승인이 필요 없다. `requires_approval: true` 카드만 다음 순서로 진행한다.

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/approval-demo.json
./blusil --state "$state" approval-request approval-demo approval-demo
# 출력된 arguments를 확인하고 approval_id를 아래 ID에 넣는다.
./blusil --state "$state" approve approval-demo ID
./blusil --state "$state" resume approval-demo --approval ID
./blusil --state "$state" verify approval-demo
```

승인은 작업·카드·모델 없는 모의 호출의 정규 JSON 해시·관찰 ID·기준 해시에 묶이며,
실행 의도와 함께 한 트랜잭션에서 한 번만 소비된다. 예약 시각과 작업용 임시 Git 경로는
러너가 정한다. 기준 해시는 제어기가 보관하는 합성 기준 디렉터리의 내용과
파일 메타데이터를 묶고, 통합 직전 다르면 `STALE_OBSERVATION`으로 막는다.
`status`, `verify`, 콘솔의 `/inspect`에서 관찰·승인과 소비 여부를 확인할 수 있다.
이는 신뢰된 로컬 SQLite와 합성 작업에 한정된 통제이며 OS 샌드박스가 아니다.

## 컨텍스트 보관함과 재개 책갈피 (합성 데모)

기존 작업은 기본 동작 그대로 유지됩니다. 대용량 합성 진단 출력만 실험하려면
새 임시 상태에서 다음을 실행하세요.

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json --context-demo
./blusil --state "$state" context-search settings "fixture_demo_marker"
./blusil --state "$state" status settings
./blusil --state "$state" resume settings
./blusil --state "$state" verify settings
```

- 16,384 UTF-8 바이트 이하 출력은 그대로 통과하고, 초과한 합성 출력은
  SQLite의 보관함에 기록합니다. 문맥에는 참조 ID·크기·절감률·제한된
  미리보기만 전달합니다. 기존 카드 호출당 8,000바이트 제한은 그대로입니다.
- `context-search`와 콘솔의 `/context "검색어"`는 일치 조각만 보여주는 읽기
  전용 조회입니다. 콘솔은 가장 최근 작업을 대상으로 합니다. FTS5가 없는
  Python SQLite 빌드에서는 LIKE로 검색합니다. 조각은 비신뢰 데이터입니다.
- `resume_block`은 현재 작업 상태, 카드 상태, 최근 보관 참조, 다음 액션
  안내를 담은 2,048 UTF-8 바이트 이하의 데이터입니다. 실행 권한이나 검수
  증명이 아니고, 실제 재개는 기존 제어기 검증을 거쳐야 합니다.
- `raw_bytes`와 `returned_bytes`는 출력 원문과 압축 JSON 결과의 실제 바이트
  크기입니다. 실제 모델 토큰·비용 절감률과는 다릅니다. 이 기능은 합성 데이터
  전용이며 외부 API, 명령 실행, OS 샌드박스를 추가하지 않습니다.

## 실행·승인·보관 통제 (합성 데모)

- **실행 전 검사:** 제어기는 모의 워커를 호출하기 전에 행동과 대상이 고정
  정책에 맞는지 검사합니다. 정책을 읽거나 확인할 수 없으면 허용하지 않습니다.
  승인도 편집 가능 합성 경로와 카드별 허용·금지 목록을 우회하지 못합니다.
- **로컬 승인 대기:** 승인 요청에는 기한이 있는 대기 기록이 붙습니다.
  승인 전달 경로가 없으면 `NO_CHANNEL`로 거부하고, 실행이 종료되면 남은
  대기 기록을 취소합니다. 정확 호출 승인과 일회 소비 규칙은 그대로입니다.
  외부 서비스로 알림을 보내거나 실제 메시지 전달을 확인하는 기능은 아닙니다.
  새 임시 상태에서 `./blusil --state "$state" start examples/approval-demo.json --no-channel`로
  승인 경로 부재를 재현할 수 있습니다. 이전 버전의 미결 승인에 새 대기 기록이
  없으면 다시 승인 요청해야 하며 기존 승인을 임의로 연장하지 않습니다.
- **보관과 정리:** 큰 출력의 보관 참조와 압축 완료 기록은 해당 실행 영수증과
  같은 SQLite 트랜잭션에서 확정합니다. 정리는 커밋된 이력이나 참조가 없는
  원문만 제거합니다. 링크 관계를 확실히 확인할 수 없으면 삭제하지 않습니다.
- **검색 반복 억제:** 합성 검색의 `SearchLedger`는 같은 턴·카드에서 새 결과 ID가
  없는 완료 검색이 연속 3회면 안내하고, 6회 이후 추가 검색을 차단합니다.
  미완료·일시 실패는 새 결과 없는 완료 검색으로 세지 않으며, 운영자의 읽기 전용
  `context-search`에는 이 내부 한도를 적용하지 않습니다. 제어기의 `search_context_for_card`에서
  작업·카드·턴별 검색 결과 ID를 집계합니다. 실제 모델 기반 검색 루프는 아직 없습니다.

이 통제들은 로컬 합성 실행용입니다. 실제 알림 채널, 네트워크·모델 호출,
OS 수준 격리나 외부 시스템의 보안 보증은 제공하지 않습니다.

선택적 화면 모듈의 호환성 계획은 [시각화 계층](visual-layout.md),
임의 경로를 허용하지 않는 확장 방향은 [합성 픽스처 제안](fixture-expansion-proposal.md)을
참고하세요. MIT LICENSE는 저작권자와 연도 확인이 필요한 초안입니다.
