<div align="center">

<a href="https://pullyo.github.io/blue-silence/"><img src="docs/brand-mark.svg" alt="Blue Silence" width="88" height="88" /></a>

# Blue Silence · 블루씰

**로컬에서 여러 에이전트를 안전하게 돌리고, 실행 증거 없으면 통과 안 시키는 제어 하네스**

*여기서 안전은 실행 범위 제한, 명시적 승인, 증거 검증을 뜻하며 OS 격리가 검증되었다는 뜻은 아닙니다.*

[프로젝트 소개](https://pullyo.github.io/blue-silence/?lang=ko) · [시작하기](#시작하기) · [구조](#구조) · [English](README.md)

[![CI](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml/badge.svg)](https://github.com/pullyo/blue-silence/actions/workflows/ci.yml)
[![PyPI v0.1.0](https://img.shields.io/badge/PyPI-v0.1.0-2874FF?style=flat-square)](https://pypi.org/project/blue-silence/0.1.0/)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-555555?style=flat-square)
![Prototype](https://img.shields.io/badge/Status-prototype-555555?style=flat-square)
[![Apache 2.0](https://img.shields.io/badge/License-Apache--2.0-555555?style=flat-square)](LICENSE)

</div>

- **독립 검수:** 작업자의 완료 보고가 아니라 실행 증거로 판단합니다.
- **선택적 복구:** 실패한 작업과 영향을 받는 후속 작업만 재실행합니다.
- **실행 범위 통제:** 명시적인 파일 범위와 1회성 승인을 적용합니다.

**무료 오프라인 데모 체험**

```sh
uvx --from 'blue-silence==0.1.0' blusil-demo
```

모의 작업자 데모에는 모델이나 API 키가 필요하지 않습니다. [PyPI 0.1.0](https://pypi.org/project/blue-silence/0.1.0/)

## Stage 8: 실행 증거 중심 프로젝트 작업 (검토 브랜치)

최신 검토 브랜치는 블루씰의 기존 범위 제한 수정 제안을 더 명확한 프로젝트 작업 흐름으로 확장합니다. 모델의 제안, 승인, 실행 증거, 최종 검수는 각각 분리합니다.

| 단계 | 블루씰이 하는 일 |
| --- | --- |
| 프로젝트 이해·계획 | 관련 파일, 의존성, 위험을 조회하고 변경 전에 제한된 쓰기 범위를 미리 확인합니다. |
| 수정 제안·격리 | 범위를 제한해 모델에 수정을 맡기고, 독립 작업은 명시적으로 선택한 경우 병렬로 제안합니다. 승인한 후보만 복사본에 반영하고 원본은 보존합니다. |
| 테스트·복구 | 신뢰하는 테스트의 실행 영수증을 후보와 연결합니다. 실패하면 기록된 실패를 바탕으로 제한적인 복구안을 준비합니다. 선택적 복구 전후 감사도 운영자가 독립적으로 정한 동일 테스트 목록을 확인하며, 별도 독립 검수가 필요합니다. |
| 독립 검수·비용 통제 | 독립 검수, 선택적 검수 실험의 예산 한도와 조회 가능한 위임 상태를 유지합니다. 선택적인 검수 실험과 외부 위임에는 명시적 승인이 필요합니다. |

**검증된 구현:** 소스 커밋 [`d1d8393`](https://github.com/pullyo/blue-silence/commit/d1d8393ff02a8eb8a48d587b4a528ddfdd67bcfe)에서 Python 3.11과 3.14의 로컬 테스트가 각각 893개 전부 통과했고, Rust 스케줄러 테스트 2개 및 [GitHub Actions의 OS·Python 조합 4개](https://github.com/pullyo/blue-silence/actions/runs/53104958792)가 모두 통과했습니다. 이는 소프트웨어 동작 검증이지 모델의 정확도나 전체 작업 토큰 절감 효과를 입증한 수치는 아닙니다. 비교 가능한 Terminal-Bench 성능 결과는 아직 확립되지 않았습니다.

이 기능은 **아직 배포되지 않은 검토 브랜치의 구현**이며, 공개된 PyPI 0.1.0 패키지와 구분됩니다. [Stage 8 작업 구조](docs/stage8-architecture.ko.md), [Stage 7 검수 예산·위임 관리](docs/stage7.ko.md), [Stage 6 검수 실험](docs/review-v2.ko.md)을 참고하세요. 오프라인 코어에는 모델이 필요하지 않습니다.

## 실제 Codex 실행: 실패 감지, 복구, 검증

<div align="center">

<img src="docs/codex-recovery-terminal.ko.gif" alt="실제 Codex 실행: 수정안 독립 검수, 테스트 실패 1개, 범위가 제한된 복구, 4개 테스트 통과, 원본 유지" width="960" />

</div>

할인 계산 버그를 일부러 심은 임시 합성 프로젝트에서 실제 Codex Sol 수정안으로 무료배송 기능을 구현했습니다. 독립 검수는 통과했지만 로컬 테스트가 남은 버그를 발견해 **3/4 통과**(기대값 3200, 실제 3800)로 기록됐습니다. 새 승인을 받은 Codex 복구안을 독립 검수한 뒤 동일한 테스트가 **4/4 통과**했습니다. 별도 unittest 재실행도 4/4 통과했으며 원본 코드와 테스트 파일은 그대로 유지됐습니다.

약 22초 GIF는 같은 합성 예제를 별도 승인받아 다시 실행하면서 직접 수집한 실제 PTY 터미널 출력을 렌더링한 영상입니다. 공개 가능한 CLI 필드만 표시하고 유휴 대기 시간을 줄였으며 원래 터미널 화면 아래에 한국어 설명 자막을 추가했습니다. GUI 화면 녹화나 재구성한 요약 영상은 아닙니다. 제한된 작업 흐름에 대한 검증이며 OS 격리나 범용 에이전트 신뢰성을 증명하지는 않습니다. [실행 절차와 제약](docs/codex-recovery-demo.md) · [공개용 터미널 실행 검증 요약](docs/codex-recovery-terminal-evidence.json) · [아래에서 별도의 오프라인 데모 체험](#시작하기).

## 시작하기

Python 3.11+와 로컬 Git이 필요합니다. macOS와 Linux를 지원하며, Windows에서는 POSIX `fcntl.flock`을 위해 WSL2를 사용하세요.

공개된 [blue-silence 0.1.0 패키지](https://pypi.org/project/blue-silence/0.1.0/)를 저장소 복제나 영구 설치 없이 한 줄로 실행하세요.

```sh
uvx --from 'blue-silence==0.1.0' blusil-demo
```

처음 패키지를 내려받을 때는 인터넷 연결이 필요할 수 있습니다. 데모 자체는 로컬 모의 작업자로 동작합니다.

공개된 v0.1.0 패키지는 변경되지 않습니다. Stage 8 작업 흐름과 아래의 대기 모델 답변·프로젝트 제안 및 함수 명세를 포함하는 Codex 검수는 **아직 배포되지 않은 소스 체크아웃 기능**입니다. 해당 기능은 [현재 검토 브랜치](https://github.com/pullyo/blue-silence/tree/stage8-final-review)에서 사용하세요.

오프라인 데모는 일부러 잘못된 결과를 만들어 검수에서 거절하고, 실패한 작업과 그에 의존하는 작업만 다시 실행한 뒤 새 스냅샷을 검증합니다. **이 데모에는 모델, API 키, 유료 서비스가 필요하지 않습니다.**

### 실제 과거 버그 재현

<div align="center">

<img src="docs/real-bug-demo.gif" alt="실제 과거 줄바꿈 입력 버그: 실패, 검수 거절, 수정, 테스트 통과" width="960" />

</div>

실제 과거 입력 처리 버그를 재현했습니다. 불완전한 수정은 독립 검수에서 거절됐고, 승인된 수정 후 **9/9 테스트**가 통과했습니다. 기존 비공개 백업의 해당 수정 커밋 GitHub Actions도 **4/4 작업 성공**입니다. 새 공개 CI는 배지로 별도 확인할 수 있습니다. 로컬 재현은 약 1초이며 GIF는 실제 출력의 편집된 재생입니다. 실시간 AI 수정이나 이번 미커밋 변경의 원격 CI는 아닙니다. [재현 명령과 증거](docs/real-bug-demo.md)

### 현재 CLI

<div align="center">

<img src="docs/screenshots/cli-startup-current.ko.png" alt="블루씰 실제 CLI 시작 화면" width="960" />

</div>

새로 시작한 격리된 세션의 실제 터미널 출력을 ANSI 셀로 렌더링했습니다. 모델·프로젝트 설정 전이며 작업을 실행하지 않은 상태입니다. [캡처 근거](docs/screenshots/cli-startup-current.manifest.json).

## 왜 블루씰인가요?

blue-silence(블루씰)는 계획과 실행, 독립 검수를 분리합니다. 지원하는 작업 경로에서는 실행 에이전트의 완료 보고만으로 결과를 승인하지 않습니다.

- **가벼운 오프라인 코어:** Python 표준 라이브러리, SQLite, 로컬 Git만으로 합성 실행이 가능합니다.
- **통제된 실행:** 명시적인 파일 범위, 1회성 승인, 실행 의도와 영수증 기록, 불확실한 상태의 재개 차단.
- **독립 검수:** 승인된 스냅샷과 실제 결과를 대조해 판단합니다.
- **제한된 문맥:** 필요한 원문만 발췌하고, 큰 출력은 보관하며, 최대 2,048 UTF-8 바이트 책갈피로 재개합니다.

> [!IMPORTANT]
> blue-silence v0.1은 오프라인 합성 코어와 별도의 제한된 실제 파일 작업을 지원하는 프로토타입입니다. 범용 자율 실행기나 검증된 OS 샌드박스는 아닙니다. 선택적 로컬 모델 연동에는 별도의 기존 MLX 환경이 필요합니다.

### 다른 설치 방법

같은 공개 버전을 독립된 환경에 지속적으로 설치하려면 다음을 사용하세요.

```sh
uv tool install 'blue-silence==0.1.0'
blusil-demo
```

v0.1.0 프리뷰의 정확한 소스 커밋을 재현하려면 다음 Git 대체 경로를 사용하세요.

```sh
uvx --from 'git+https://github.com/pullyo/blue-silence.git@9479301a4a8fd7f41a136922e288e2f4f2520057' blusil-demo
```

로컬 저장소에서는 대신 `uv tool install .`을 사용하세요.

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
```

새 uv 캐시에서 `uvx --no-config --default-index https://pypi.org/simple --from blue-silence==0.1.0 blusil-demo`로 공개 PyPI 고정 버전을 검증했습니다. 패키지 1개 설치, 데모 `VERIFIED`, 종료 코드 0을 확인했습니다. 데모 자체는 설치 시간을 제외하고 1.580초 걸렸습니다. Git 고정 커밋 설치와 로컬 wheel 시험도 검증했습니다. 빌드 도구 없이 체험하려면 기존 `./install`을 사용하세요. 이는 설치·합성 데모 검증이며 실제 모델 실행을 증명하는 것은 아닙니다. [설치·해제 및 제약](docs/install.md).

대화형 설정과 콘솔을 열려면 `./blusil`을 실행하세요. `blusil ❯`에서 선택적 로컬 모델 설정 후 자연어로 등록 도구를 요청할 수 있습니다. 모델 없이 합성 데모만 실행하려면 `/demo`를 입력하세요. `/status`는 작업 현황, `/inspect <작업 ID>`는 검수 증거를 표시합니다. 빈 Enter는 작업을 시작하지 않습니다.

설치한 CLI는 `blusil`, 저장소에서 직접 실행할 때는 `./blusil`을 사용하세요.

작업자의 완료 보고는 완료 증거와 다릅니다. 이 오프라인 데모는 고정 검수기와 임시 Git 저장소에서 그 차이를 재현합니다.

### 검증과 선택적 복구를 직접 확인하기

```sh
python3 -B examples/demo_evidence.py
```


모의 작업자가 잘못된 결과를 만들면 검수기가 이를 발견하고, 문제가 발생한 작업과 그에 의존하는 작업만 다시 실행합니다. 영향을 받지 않은 작업의 영수증은 유지하고 수정 결과를 새로 검증합니다. 한 차례 로컬 실행에서 1.511초가 걸렸습니다. 실제 CLI와 임시 합성 저장소를 사용하는 데모로, 모델이나 모델 API는 필요하지 않습니다. 범용 실사용 성능이나 OS 수준 격리를 증명하지는 않습니다. [데모 실행 기록과 검증 근거](docs/demo.md).

### 오프라인 작업을 수동으로 확인하기

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json
./blusil --state "$state" status settings
./blusil --state "$state" verify settings
```

정상 상태는 `READY_TO_VERIFY → VERIFIED`입니다. 준비된 모의 작업 카드 두 장이 서로 다른 Git worktree에서 병렬 실행되며, 후속 작업은 선행 작업을 기다립니다. 합성 검수기는 변경된 코드를 실행하지 않습니다. 복구 가능한 작업은 `resume`으로 이어가고 영수증 없는 실행 의도는 `BLOCKED`로 남습니다.

### 저장된 작업 현황 확인

`./blusil workbench`는 저장된 작업·카드 상태, 공개 가능한 실패 사유 및 승인 상태를 변경 없이 표시합니다. 저장된 상태를 읽는 화면이며 실시간 작업자 모니터링은 아닙니다. [작업 현황판](docs/workbench.md) · [확장 빠른 시작](docs/extensions-quickstart.md) · [Purify 연동 실험](docs/purify-workflow.md).

## 구조

### Stage 8 실제 구현 구조

아래 그림은 제한된 실제 프로젝트의 Codex 수정 제안 경로입니다. 기본 경로는 **복사와 테스트 전에 독립 수정안 검수**를 거칩니다. 선택 가능한 제한적 검증 우선 경로는 사전 검사 후 별도 복사 승인과 신뢰 테스트를 거치고, 테스트 후 검수가 필요합니다. 테스트 통과는 증거이며 자동 채택을 의미하지 않습니다.

```mermaid
flowchart TB
    U["사용자 요청 / Steering"] --> H["문맥 탐색 · Context Retrieval<br/>읽기 전용 스냅샷·관계·위험"]
    H --> P["작업 계획 · Task Planner<br/>작업 카드와 명시적 쓰기 범위"]
    P --> O{"실행 통제 · Orchestrator<br/>모델 입력과 범위 승인"}
    O -->|승인| W["실행 엔진 · Execution Engine<br/>범위 제한 제안, 선택적 독립 작업자"]
    O -->|거절| B["차단 / 일시 중지"]
    W --> D{"선택한 검수 방식"}
    D -->|기본| V{"독립 수정안 검수"}
    D -->|제한적 선택 기능| F["검증 우선 사전 검사"]
    V -->|거절| B
    V -->|승인| A{"별도 복사 승인"}
    F -->|조건 충족| A
    F -->|위험 미해결| B
    A -->|승인| C["검증된 복사본<br/>원본 보존·변경 목록 검증"]
    A -->|거절| B
    C --> X{"신뢰하는 테스트 별도 승인"}
    X -->|승인| T["테스트 실행<br/>정확한 후보에 영수증 연결"]
    X -->|거절| B
    T -->|실패| R["실패 영수증 기반 제한적 복구"]
    R -->|새 범위 및 승인| O
    T -->|불완전| B
    T -->|통과| E["테스트 증거 기록"]
    E --> Q{"추가 독립 검수 필요?"}
    Q -->|필요| J["테스트 후 독립 검수<br/>판정 대기"]
    Q -->|불필요| K["증거 확보<br/>채택은 별도 결정"]
    J -->|승인| K
    J -->|거절 또는 미해결| B
    E -.->|선택적 복구 전후 감사| I["동일하게 확인된 테스트 목록·부모 자식 영수증<br/>독립 검수 대기"]
    I -.-> J
    O -.-> S[("SQLite 상태 / 승인 / 검수 예산")]
    T -.-> S
    classDef control stroke:#58a6ff,stroke-width:2px;
    classDef check stroke:#3fb950,stroke-width:2px;
    classDef hold stroke:#d29922,stroke-width:2px;
    classDef optional stroke:#8c959f,stroke-dasharray:5 3;
    class O,A,X control;
    class V,T,E,J,K check;
    class B,R hold;
    class F,I,S optional;
```

점선은 선택적 감사 및 상태 기록을 나타내며 자동 자율 실행을 뜻하지 않습니다. 합성 모의 작업자 경로는 별도로 지원합니다. OS 샌드박스나 범용 자율 실행은 보장하지 않습니다. [Stage 8 구현 상세](docs/stage8-architecture.ko.md)

### Adaptive Recovery (기존 설계·통합 목표)

**Context Retrieval → Task Planner → Orchestrator → Execution Engine → Independent Verifier → 완료**

검수 결과에 따라 필요한 단계만 다시 검토하는 목표 흐름입니다. 재작업은 제어기의 새 범위 확인과 승인 없이 실행하지 않습니다.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 26, "rankSpacing": 30, "padding": 10, "useMaxWidth": true}}}%%
flowchart TB
    H["Context Retrieval<br/>문맥 탐색"] --> D["Task Planner<br/>작업 계획"]
    D --> C["Orchestrator<br/>승인 및 배정"]
    C --> W["Execution Engine<br/>범위 내 실행"]
    W --> V["Independent Verifier<br/>독립 검증"]
    V -->|통과| R(["완료"])
    V -. "정보 부족" .-> H
    V -. "계획 수정" .-> D
    V -. "재작업 검토" .-> C
    V -. "검증된 경험" .-> K["Verified Memory<br/>제한된 기억 재사용"]
    K -. "다음 작업 참고" .-> H
    S["Steering<br/>사용자 개입"] --> C

    classDef control stroke:#58a6ff,stroke-width:2px,font-weight:bold;
    classDef check stroke:#3fb950,stroke-width:2px,font-weight:bold;
    classDef memory stroke:#8c959f,stroke-dasharray:5 3;
    class C control;
    class V,R check;
    class K,S memory;
```

### 7개 책임 계층

[구성요소 명칭 및 레거시 호환성](docs/component-names.md). 공개 명칭은 역할 설명이며, 기존 명령·상태 스키마·실행 경계를 바꾸지 않습니다.

| 계층 | 역할 |
| --- | --- |
| 1. 사용자 인터페이스 | CLI, 자연어, Steering, 승인·진행 표시 |
| 2. Orchestrator · 실행 통제 | 중앙 제어, 상태, 승인, 예산, 배정, 중단·재개 |
| 3. Context Retrieval · 문맥 탐색 | 지도, 정적 관계, 원문 발췌 |
| 4. Task Planner · 작업 계획 | 작업 카드, 범위, 의존 관계 |
| 5. Execution Engine · 실행 엔진 | Worker, 모델 어댑터, 등록 도구, 스킬, MCP, 영수증 |
| 6. Independent Verifier · 독립 검증 | 범위, 스냅샷, 구조, 승인된 테스트 증거 |
| 7. 공통 데이터·기억 | SQLite, 사실, 진행 그래프, 문맥 보관함, Trace, 2KB 책갈피; Verified Memory는 합성 및 검증된 텍스트 스킬 사용 경로 연결 |

### 구성별 구현 상태

| 구성 | 역할 | 현재 상태 |
| --- | --- | --- |
| **Context Retrieval** | 제한된 스냅샷에서 필요한 원문 탐색 | 실제 Git 프로젝트 읽기 전용 시범 구현 |
| **Task Planner** | 작업 분해, 범위와 의존 관계 계획 | 실제 프로젝트 읽기 전용 카드 제안 · 합성 프리뷰 유지 |
| **Orchestrator** | 승인, 배정, 단일 쓰기 상태 관리, 영수증 | 구현; 작업 유형별 별도 경로 |
| **Execution Engine** | 모의 작업 및 제한된 실제 문서·파일 편집 | 정해진 범위에서 구현 |
| **Independent Verifier** | 스냅샷, 구조 및 별도 승인 테스트 검증 | 각 작업 경로에서 구현 |
| **Steering** | 안전한 경계에서 중단·재개·취소 | 부분 구현; 실시간 모델 중단 미지원 |
| **Verified Memory** | 검증된 기억의 심사·재사용·폐기 | 합성 검수와 검증된 실제 텍스트 스킬 사용의 제한 회수 연결 |

위 그림의 점선은 통합 목표를 나타냅니다. 실제 작업 유형별로 지원 범위가 다르며 Verified Memory는 합성 경로 및 제한된 검증된 실제 텍스트 스킬 사용에 연결되며, 일반 모델·프로젝트 기억은 미연결입니다. [통합 설계](docs/blusil-design-v02.md) · [문맥 탐색 설계](docs/cake-architecture.md) · [작업 계획 설계](docs/dynamic-planning.md) · [기억 설계](docs/kimchi-master.md).

### 간편 초기 설정

```sh
./blusil setup
./blusil setup --show
./blusil models status
./blusil shell   # /demo 입력; 모델·로그인 없이 실행
./blusil project session   # 기본 프로젝트를 설정한 경우
```

최초 `./blusil` 터미널 실행 시 English(기본값), 한국어, 일본어, 대만 번체 중국어,
스페인어, 프랑스어 또는 브라질 포르투갈어를 먼저 선택합니다.
선택 언어는 마지막 YES에서만 저장되며 재실행할 때 유지됩니다.
간편 설정은 한국어 또는 영어로 표시합니다. 다른 언어를 고르면 영어 간편 설정 안내를 표시하고 선택 언어는 유지합니다. 고급 설정과 기본 화면에는 기존 현지화가 적용되며 일부 작업 메시지는 한국어로 표시될 수 있습니다.
명시적 레거시 콘솔은 `./blusil shell`로 열 수 있습니다.
기본 콘솔에서 `/work`를 입력하면 작업 공간이 없을 때 기존 Git 원본과 별도 기존 사본 출력 폴더, 실행 정책을 직접 선택합니다. 저장·진입을 명시적으로 승인하세요. 기존 작업 공간이 있으면 표시 후 세션 진입을 확인합니다. 두 경우 모두 모델을 호출하지 않습니다.
작업 목표를 입력하고 범위 검토를 승인하면 계획을 시작합니다. Codex의 실제 전송,
수정 사본 생성, 테스트는 각각 별도의 승인과 검수를 거칩니다.
비활성·대기 상태 모델만 있으면 이 모드는 사용할 수 없습니다. 설정을 변경했다면
`/work`로 다시 선택하고, `/back`으로 기본 콘솔로 돌아오세요. 기존의 명시적
`project session`도 사용할 수 있습니다. 대화 모델이 없는 기본 콘솔의 자연어는
작업 경로만 안내하며 프로젝트나 모델을 임의로 선택하지 않습니다.

첫 실행에서는 언어를 고른 뒤 **Codex 프로젝트 작업**, **모델 없는 모의 데모**,
**고급 설정** 중 하나를 선택합니다. Codex는 설치된 공식 실행 파일과 지원하는
`gpt-6.2-sol` 모델(추론 강도 medium 고정)을 사용합니다. 설정 중에는 로그인이나
모델 접근 권한을 확인하지 않으므로 미확인 상태로 표시합니다. 실행 파일을 찾지 못하면 다시 확인하거나 시작 방식으로 돌아갈 수 있습니다. 처음에는 제공자와 모델만 선택하고 Git·출력 위치·실행 정책은 `/work`에서 정합니다. 경로를 임의로 생성하지 않습니다. 마지막 `YES` 전까지 설정은 적용되지 않습니다. 모델·MLX Python·다운로드·외부 요청은
필요하지 않습니다. `setup --advanced`는 전문 모델 설정, `setup --show`는 읽기 전용입니다.
기존 설정은 명시적으로 선택한 항목 외에는 유지합니다. 간편 설정 안내는 한국어와 영어로
표시되며 다른 선택 언어는 기존 현지화 화면에 적용됩니다.
범용 로컬 대화는 `models connect-local chat --port PORT --model ID`로 등록하고
`models answer-local chat --request TEXT`에서 별도 전송 승인을 받는 선택 기능입니다.
기존 명시적 로컬 대화 프로필은 호환되지만 자동 추천하거나 선택하지 않습니다. 고급 설정에서는
기존 대화 프로필을 유지하거나 끌 수 있습니다. `/work`, `/demo`, `/help` 등 명시적
작업 경로를 이용하며 대화 모델이 없어도 프로젝트 작업은 가능합니다.
모델 연결과 실제 추론을 분리합니다. `./blusil models status`는 설정을 읽기만 하고,
`./blusil models status --probe`는 명시적으로 설정된 로컬 엔드포인트와 지원하는
공식 CLI의 로그인 상태만 확인합니다. `models discover-local --port PORT`는
고정 루프백의 `/v1/models`를 조회하며, `models connect-local code --port PORT --model ID`로
발견된 모델을 대화·코딩·문서·추론용 대기 연결로 등록할 수 있습니다. 기존 활성 역할은
변경하지 않습니다. `models test-local code`는 고정 합성 생성 시험이며, 등록된 루프백 전문 모델은
`models answer-local code --request "..."`로 정확한 전송 미리보기를 확인하고 YES를 입력한 뒤
한 번의 텍스트 답변을 받을 수 있습니다. 답변 전용이며 활성 역할을 바꾸거나 프로젝트·도구 실행에
연결하지 않습니다. 루프백 서버가 외부로 중계할 수도 있으므로 비밀 정보는 입력하지 마세요.
아직 배포되지 않은 체크아웃에서는 `models connect-anthropic code --model ID`로 별도 대기 연결을
등록하고 `models answer-anthropic code --request "..."`에서 정확한 전송을 승인한 뒤 한 번의
답변 요청도 할 수 있습니다. 승인 이후에만 지정된 인증 정보를 읽고, 실제 API 호환성은 아직 검증되지
않았습니다. 기본 모델 활성화나 프로젝트·도구 실행과는 별개입니다.
일반 Codex CLI·Claude Code 및 다른 제공자의 작업 실행 어댑터는 대기 상태이며, 로그인이나 모델 목록
확인만으로 실제 생성 가능 여부를 보증하지 않습니다. [Anthropic 답변 전용 범위](docs/anthropic-answer-transport.md).
**Codex Sol**은 프로젝트 수정 제안에 사용하는 별도의 코딩 모델 선택지입니다.
[연결 명령 및 경계](docs/model-connections.md)
프로젝트 정책에 따라 사본 생성과 테스트 실행을 제한할 수 있습니다.

### 제한된 실제 작업

| 작업 | 사용법 | 검증 범위 |
| --- | --- | --- |
| HWPX 문서 | `./blusil document original.hwpx --list` 또는 콘솔 `/document` | 승인된 텍스트를 사본으로 편집; 구조 검증, 의미·조판은 별도 확인 |
| 코드·텍스트 파일 | 콘솔 `/agent "example.py" "./output"` | 정확히 일치하는 한 구간 수정, 원본 보존, Python/JSON 구문 확인 |
| 프로젝트 탐색 | `./blusil project map /path/to/repo` | Git으로 추적되는 UTF-8 원문과 Python 정적 관계, 읽기 전용 |
| 자연어 프로젝트 세션 | `./blusil project session /path/to/repo --output-dir /existing/output` | 자연어 목표 → 범위 검토 → 사본 수정 → 별도 테스트 승인 → 실패 시 제한된 재작업 |
| 프로젝트 계획 | `./blusil project plan /path/to/repo --request "total_price 수정"`; 콘솔 `/project-plan` | 파일·정적 의존 관계·관련 테스트 제안, 범위·수정·테스트 별도 승인 |
| 프로젝트 수정·테스트 | `./blusil project --help` | 명시적으로 선택한 최대 4개 파일의 사본 수정; 신뢰한 코드의 고정 unittest만 별도 승인 후 실행 |
| 프로젝트 재작업 | 콘솔 `/project-repair 실패작업ID calc.py` | 검수 실패 사본에서 선택 파일만 한 번 재수정 제안, 나머지 변경 및 원본 유지, 새 승인 |
| 도구·스킬·MCP | `./blusil tools list`, `./blusil skills list`, `./blusil mcp list` | 등록 도구·스킬 버전과 자동 선택, 정확한 호출 승인; 외부 로컬 MCP 결과는 미검증 상태 |

선택적 로컬 모델은 Git에서 제외되는 `.env.document-model.json`에 기존 MLX Python 환경과 모델의 절대 경로를 지정합니다. 모델은 작업을 제안할 뿐 실행 권한을 부여할 수 없습니다. [도구·스킬·MCP 상세 사용법](docs/tool-skill-mcp.md) · [전체 한국어 사용 가이드](docs/guide.ko.md).

### 큰 Python 파일에서 함수만 수정하기

Git이 추적하는 UTF-8 Python 파일은 파일당 1 MiB, 프로젝트 전체는 8 MiB까지 읽습니다. 다음 명령은 모델 없이 한 함수 안에서 한 번만 일치하는 문자열을 바꾸는 계획을 만듭니다. 저장소 밖에 출력 폴더를 먼저 만드세요.

```sh
./blusil project edit-plan /path/to/repo --output-dir /existing/output \
  --file calc.py --function Bill.total --request 'Multiply the inputs' \
  --before 'return a+b' --after 'return a*b'
```

계획의 `changes[].scope`에서 함수와 행 범위를 확인하고 `edit-run`으로 사본 생성을 별도 승인하세요. 테스트에는 별도 승인이 필요합니다. `--before`와 `--after`를 함께 생략하면 설정된 로컬 코드 모델이 제안합니다. 명령행에 민감한 내용을 넣지 마세요.

파일 하나를 지정한 `edit-plan`과 `parallel-plan`에서 `--function 이름` 또는 `--function 클래스.메서드`를 사용하세요. 함수가 4 KiB를 넘으면 `--function Bill.total@230`처럼 원본 행 번호를 붙이세요. 그 행 주변 최대 4 KiB만 수정할 수 있습니다. 큰 파일에서는 `calc.py Bill.total 수정`처럼 요청해도 됩니다. 이름이 모호하거나 범위를 벗어나면 실행을 보류합니다. 함수명 변경 및 데코레이터 수정은 지원하지 않습니다.

### 실패한 테스트를 바탕으로 함수 다시 수정하기

`project improve`는 Git이 추적하는 Python 함수 하나와 사본 안의 `tests/`를 사용합니다. 신뢰하는 프로젝트에서만 실행하세요. 테스트와 생성 코드는 운영체제 수준에서 격리되지 않습니다.

```sh
./blusil project improve /path/to/repo --output-dir /existing/output \
  --file calc.py --function Bill.total --request '기존 테스트에 맞게 계산 오류 수정' \
  --attempts 2 --approve-copies --trust-project-code
```

먼저 변경 없는 사본을 검사합니다. 이미 통과하면 모델을 호출하지 않습니다. 실패하면 로컬 코딩 모델에 최신 함수 구간과 최대 3건의 실패 정보(테스트 이름, 예외, 위치, 확인 가능한 검증식)를 전달합니다. 기본값은 제안을 검토한 뒤 `YES`로 해당 사본 생성과 테스트를 승인하는 방식입니다. **`--auto-retest`를 추가하면 생성된 코드도 매번 묻지 않고 실행합니다.** 신뢰할 수 있는 격리 환경에서만 이 옵션을 사용하세요. 모델의 진단은 가설이며 검증 결과는 `history`에 표시됩니다.

- 시도 횟수는 기본 2회, 최대 3회입니다. 문법이나 범위 검증에서 거절된 제안도 횟수에 포함합니다. 같은 파일 내용 반복, 테스트 구성 변경, 미검증 결과가 발생하면 중단합니다. 원본에 자동 반영하지 않습니다.
- 새 실행기에서 이미 실패한 단일 함수 수정 작업은 경로, 출력 폴더, 파일, 함수 대신 `--from-job 작업ID`를 지정하세요. 한 번 재작업한 작업이나 자동 실행을 다시 연장할 수 없습니다.
- 로컬 코딩 모델 설정을 따릅니다. 선택적으로 `--qwen-gguf /path/to/model.gguf`로 로컬 Qwen3 Instruct와 PATH에 설치된 `llama-completion`을 사용할 수 있습니다. 실행 금지 또는 비활성 코딩 모델 설정을 해제하지 않습니다. 외부 모델로 자동 전송하지 않습니다.
- `project edit-status 작업ID`로 각 사본과 검사 기록을 다시 확인하세요. 사본에는 인덱싱된 파일만 들어갑니다. 누락된 의존성이나 테스트 자료 때문에 실패하면 환경을 먼저 확인하세요.

### 수정할 함수를 지정하지 않고 탐색하기

```sh
./blusil project improve /path/to/repo --discover --output-dir /existing/output \
  --approve-copies --trust-project-code --attempts 3
```

`--discover`에서는 `--file`, `--function`, `--from-job`을 사용하지 않습니다. `--request`도 생략할 수 있습니다. 원본은 유지하고 인덱싱한 프로젝트 사본에 대해 `tests/`의 unittest를 실행합니다. 예외가 발생한 구현 함수 또는 검증식에서 직접 호출한 import 대상을 찾습니다. 실패가 서로 다른 함수를 가리키거나 위치가 불분명하면 자동 편집을 보류합니다. `discovery`에 탐색 범위와 선택 근거, `history`에 각 시도의 실제 결과가 표시됩니다.

- `--probe-strings`는 문자열 자료형을 확인하는 단순한 모듈 수준 판정 함수에 한글과 악센트 문자를 추가로 입력합니다. 이 검사는 예외가 났던 입력을 수정 뒤 거절해야 하는 프로젝트에 적합합니다. 일반 문자열 변환 함수나 모든 결함을 검사하지 않습니다.
- `--include-local-python`은 Git이 무시하지 않는 미추적 Python 파일 및 최상위 Python 실행 스크립트를 포함합니다. 사본에는 버전 이력과 네이티브 빌드 결과물이 없으므로 생략된 검사 수를 확인하세요.
- 기본은 수정안별 승인입니다. `--auto-retest`를 추가하면 생성된 코드를 개별 확인 없이 실행합니다. 운영체제 격리를 제공하지 않으므로 신뢰할 수 있는 격리 환경에서만 사용하세요.

### Codex Sol 프로젝트 수정 제안

`./blusil setup`의 코딩 모델 단계에서 **Codex Sol**을 선택하면 콘솔과 `project session`에서 자연어로 이용할 수 있습니다. Task Planner는 키워드로 후보를 로컬에서 찾습니다. 요청에 추적 파일명을 넣으면 범위를 좁힐 수 있습니다. 한 번만 사용하려면 콘솔에서 `/project-parallel <저장소> <출력폴더>`를 실행하거나 다음 명령을 사용하세요.

```sh
./blusil project parallel-plan /path/to/repo --output-dir /existing/output \
  --file calc.py --file label.py --request 'calc.py에서 곱셈으로 변경하고 label.py의 라벨을 수정' \
  --independent
```

서로 독립적인 변경임을 확인했을 때만 `--independent`를 사용하세요. 기본값은 순차 실행이며, 추적된 파일의 Python import 관계에서 선행 관계가 확인되면 두 파일 요청을 보류합니다. 최대 두 파일에서 파일당 한 건의 치환을 제안합니다. 작업자당 소스는 최대 4 KiB이며 큰 Python 파일에서는 함수를 지정하세요.

화면에 표시된 목표와 파일 내용을 검토한 다음 **YES**를 입력하면 기존 ChatGPT 로그인으로 공식 Codex CLI가 OpenAI에 전송합니다. 각 작업 세션에는 해당 파일과 목표만 전달하며, 별도 검수 세션에는 목표와 정확한 변경안을 전달합니다. 비밀이나 개인정보가 포함된 요청 또는 소스는 승인하지 마세요. 이전 작업을 재개하는 과정은 로컬 검토입니다.

**아직 배포되지 않은 함수 명세 검수:** 명시적 `--function NAME` 또는 파일마다
`--file-function PATH=NAME`을 지정하고 `--review-contracts`를 추가하면, 이미 작업자에게 승인한
함수 선언과 문서 문자열의 정확한 앞부분을 독립 검수자에게 목표·변경안과 함께 전달합니다.
완전한 최상위 Python 함수와 문서 문자열이 필요하며 범위를 벗어난 소스는 전송하지 않습니다.
함수가 일부만 선택되거나 명세가 없거나 한도를 넘으면 승인 전에 차단합니다. 검수 거절은 제한된
원인 코드와 선택된 파일 위치를 남길 수 있지만 수정안 실행 권한을 부여하지 않습니다.
[상세 범위](docs/extensions-quickstart.md#optional-contract-aware-review).

모델 요청은 `gpt-6.2-sol`로 고정합니다. 빈 임시 작업 폴더, 읽기 전용 모드, 임시 세션, 도구·후크·플러그인·하위 에이전트 비활성화를 사용합니다. 공식 CLI는 인증을 위해 기존 홈에 접근하며, OS 읽기 격리는 검증하지 않습니다. 별도 Codex 전송 승인 외 일반 도구의 `network_enabled`는 false입니다.

독립 검수 통과 후 `project edit-run`으로 정확한 수정 사본을 별도 승인합니다. 그다음 `project test-run <ID> --approval <토큰> --trust-project-code`에서 신뢰하는 코드의 unittest 실행을 승인할 수 있습니다. `project edit-status <ID>`에서 세션 ID와 사용량, 해시, 로컬 실행 시간의 겹침, 검수 결과와 테스트 기록을 확인하세요. 검수 실패 사본은 `project repair-plan --codex-sol`로 선택 범위에 대한 새 전송 승인을 요청할 수 있으며 테스트 로그는 로컬에 남습니다.

### 작업 복구와 문맥 관리

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json --one-batch
./blusil --state "$state" checkpoint settings
./blusil --state "$state" checkpoint-inspect settings > settings-checkpoint.json
./blusil --state "$state" handoff-check settings settings-checkpoint.json
./blusil --state "$state" resume settings
./blusil --state "$state" verify settings
```

`./blusil --state "$state" memory list`로 합성 검수 기억과 심사 이력을 읽기 전용으로 조회할 수 있습니다. 명시적 승인 전에는 회수하지 않습니다.

SQLite에는 실행 의도, 영수증, 진행 기록 및 검색 가능한 문맥 보관함(FTS5 또는 LIKE 대체 경로)을 유지합니다. 합성 호출의 문맥 상한은 8,000 UTF-8 직렬화 바이트이며 모델 토큰 수나 비용이 아닙니다. 인계 검증은 기존 로컬 증거와 대조할 뿐 실행 권한을 부여하지 않습니다.

## 추가 예정 기능

아래는 **부분 구현된 기능의 확장**과 **아직 완성된 실행 경로가 없는 기능**을 구분한 로드맵입니다. 현재 공개 배포판에 모두 반영되었다는 의미가 아니며, 격리된 개발 후보에서 검증을 마친 뒤 채택합니다.

### 부분 구현 — 기존 기능의 확장

| 기존 구현 | 추가·보완할 기능 |
|---|---|
| 범위를 제한한 프로젝트 분석 | 여러 언어·설정 파일·빌드 문맥·동적 의존성 분석 |
| 작업 카드와 실행 계획 | 규모별 동적 작업 분해, 의존성 기반 재계획, 작업별 예산 |
| 제한적 병렬 실행과 DAG 스케줄링 | 동적 3~8개 작업자 배정, 복합 의존성 및 충돌 관리 |
| 제한적 복구와 증거 기반 재시도 | 실패 원인 분류, 영향받은 작업만 재실행, 정상 결과 재사용 |
| 모델 선택과 제한적 상향 전환 | 작업·기능·위험·예산 기반 정책 라우팅 및 안전한 모델 전환 |
| 독립 검수와 실행 영수증 | 오통과·오반려·정보 부족 판단 개선, 복구 증거 보존 |
| 검증 상태 및 프로젝트 기록 | 검증된 장기 프로젝트 지식 검색·재사용, 출처·무효화 관리 |
| 범위 제한·사본·프로세스 통제 | 실제 OS 격리, 자원 제한 및 신뢰되지 않은 실행 차단 |
| CLI·도구·테스트 연동 | 범용 빌드·디버깅·테스트, 다중 파일 실행, 대화형 작업 조작 |
| 선택적 Rust 구성요소 | 상위 승인 계약을 유지하는 네이티브 스케줄링 경계 확장 |

### 미구현 또는 완성된 실행 경로가 없는 기능

- 중대형 프로젝트의 범용 자율 개발 루프: 계획→코딩→빌드→디버깅→검증→복구.
- 제한된 독립 작업을 넘어서는 동적 에이전트 그래프 배정, 작업자 충돌 관리 및 선택적 재실행.
- 여러 언어를 이해하는 프로젝트 분석 및 범용 작업자·도구 플러그인 확장 규격.
- 신뢰되지 않은 코드에 대한 실제 OS 수준 샌드박스. 기존 범위 제한 로컬 실행과는 구분합니다.
- 외부 런타임의 선택적 연동을 위한 최소 공개 인터페이스. 외부 런타임에 대한 필수 의존성을 만들지 않습니다.

**검증과 구현은 별개입니다.** 동일 모델·조건 Terminal-Bench, 실제 토큰·비용 효율, 중대형 실제 프로젝트 성공률은 재현 가능한 실측 이후에만 공개합니다.

## 검증과 현재 한계

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

과거 검증(2026년 12월 27일): Codex Sol 프로젝트 병렬 실행 연결 후 로컬 **391개 테스트 및 Ruff 통과** (Python 3.15.2). 2026년 12월 27일 임시 프로젝트의 실제 CLI 실행에서 Sol 작업 세션 두 개가 3.71초 동안 겹쳐 실행됐고 별도 Sol 검수(PASS)와 신뢰된 unittest 3개를 통과했습니다. 원본 스냅샷과 테스트 파일은 보존됐습니다. 한국어 자연어 프로젝트 세션도 4.18초의 실행 중첩과 정확한 수정 승인 전 일시중지를 확인했습니다. 제한된 로컬 실증이며 범용 안정성이나 OS 격리를 증명하지는 않습니다. 환경별 최신 결과는 [GitHub Actions](https://github.com/pullyo/blue-silence/actions), 과거 기록은 [CI·PTY 검증 근거](docs/ci-validation.md)를 참고하세요. 합성 테스트 통과만으로 범용 실사용 성능을 입증하지는 않습니다.

**Rust 전환 1단계:** 실제 Codex Sol 병렬 프로젝트 작업에 Rust 스케줄러를 연결했습니다. 당시 1단계 로컬 검증(2026년 12월 27일): Python 407개·Rust 실행 파일 테스트 2개 통과, 실제 작업 두 개의 중첩 3.808초, 별도 독립 검수와 사본 테스트 3개 통과. [빌드 방법과 통신 규격, 남은 작업](docs/rust-migration.md)을 참고하세요.

**아직 개발 중인 기능:** 실제 작업 경로를 잇는 선택적 순환, 범용 자동 작업 분해, 실행 중 실시간 중단, 범용 실제 모델·프로젝트 기억 관리 및 OS 수준 격리. 모델이 임의 셸 명령을 실행할 수 없으며, 테스트 실행은 명시적으로 신뢰한 프로젝트에만 허용합니다. 사본 작업 공간은 보안 샌드박스가 아닙니다. 일반화된 토큰 절감이나 비용 절감 효과는 아직 측정·입증하지 않았습니다.

## 소스 구성

| 경로 | 역할 |
| --- | --- |
| `blusil`, `kimjang` | 기본 CLI 및 호환 명령 |
| `ownerchef/controller.py`, `store.py` | 합성 제어기와 SQLite 상태 |
| `ownerchef/project_cake.py`, `project_work.py` | 제한된 실제 프로젝트 탐색과 사본 수정 |
| `ownerchef/agent_runtime.py`, `document_execution.py` | 로컬 모델 도구 계획과 문서 작업 |
| `ownerchef/worker.py`, `workspace.py`, `verifier.py` | 합성 worktree 실행과 검수 |
| `ownerchef/visual/` | 선택적 터미널 연출 |
| `tests/`, `examples/`, `docs/` | 테스트, 합성 예시 및 상세 문서 |

제품 이름은 blue-silence(블루씰), 기본 CLI는 `blusil`입니다. 기존 `./kimjang`, `python3 -B -m ownerchef`, 내부 패키지명, `.owner-chef-state`, 저장 형식은 호환성을 위해 유지합니다.

### 등록 스킬과 검증된 사용 기억

SKILL.md를 명시적으로 등록하면 작업 유형·키워드에 맞는 스킬을 자동 선택하고, 대화형 작업 계획 검토에서는 같은 버전을 수정안에 연결합니다. 독립 검수된 내장 텍스트 도구 사용만 심사 후 제한적으로 회수하며, 스킬의 스크립트를 실행하거나 승인 범위를 확장하지 않습니다. [스킬 명령과 제한 사항](docs/tool-skill-mcp.md#7-registered-skill-lifecycle-and-project-integration).

## 라이선스

[Apache License 2.0](LICENSE)을 적용합니다. 라이선스 조건을 준수하면 상업적 이용, 수정, 재배포가 가능합니다. 저작권 및 고지 사항은 [NOTICE](NOTICE)를 참고하세요.
