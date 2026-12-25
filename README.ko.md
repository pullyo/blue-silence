<div align="center">

<img src="docs/kimjang-plate.png" alt="직접 담근 김치와 수육 한 접시" width="240" />

# KIMJANG (김장)

**계획과 실행, 검수를 분리하는 에이전트 통제 계층**

*필요한 정보를 수확하고, 작업을 나누고, 승인된 범위에서 실행하고, 결과를 독립적으로 검증합니다.*

[English](README.md) · 한국어

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Stdlib core](https://img.shields.io/badge/Core-zero%20dependencies-2ea44f?style=flat-square)
![SQLite](https://img.shields.io/badge/State-SQLite-003b57?style=flat-square&logo=sqlite)
![Git worktree](https://img.shields.io/badge/Git-worktree-F05032?style=flat-square&logo=git&logoColor=white)
![v0.1 prototype](https://img.shields.io/badge/Status-v0.1%20prototype-f59e0b?style=flat-square)
[![CI](https://github.com/pullyo/kimjang/actions/workflows/ci.yml/badge.svg)](https://github.com/pullyo/kimjang/actions/workflows/ci.yml)

</div>

## 왜 김장인가요?

*KIMJANG은 여럿이 함께 김치를 담그는 한국의 공동체 문화인 김장에서 이름을 따왔습니다. 김장에서는 재료를 정성껏 준비하고, 일을 나누고, 간을 보고 확인한 뒤 결과를 함께 나눕니다. KIMJANG은 그 정신을 소프트웨어에 담았습니다. 작업은 분리된 작업 공간에서 병렬로 진행되며, 결과는 독립적인 검수를 거쳐 받아들여집니다.*

- **가벼운 오프라인 코어:** Python 표준 라이브러리, SQLite, 로컬 Git만으로 합성 실행이 가능합니다.
- **통제된 실행:** 명시적인 파일 범위, 1회성 승인, 실행 의도와 영수증 기록, 불확실한 상태의 재개 차단.
- **독립 검수:** 승인된 스냅샷과 실제 결과를 대조해 판단합니다.
- **제한된 문맥:** 필요한 원문만 발췌하고, 큰 출력은 보관하며, 최대 2,048 UTF-8 바이트 책갈피로 재개합니다.

> [!IMPORTANT]
> KIMJANG v0.1은 오프라인 합성 코어와 별도의 제한된 실제 파일 작업을 지원하는 프로토타입입니다. 범용 자율 실행기나 검증된 OS 샌드박스는 아닙니다. 선택적 로컬 모델 연동에는 별도의 기존 MLX 환경이 필요합니다.

## 구조

### 선택적 순환

**수확 → 도마 → 승인·배정 → 실행 → 독립 검수 → 완료**

검수 결과에 따라 필요한 단계만 다시 검토하는 목표 흐름입니다. 재작업은 제어기의 새 범위 확인과 승인 없이 실행하지 않습니다.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 26, "rankSpacing": 30, "padding": 10, "useMaxWidth": true}}}%%
flowchart TB
    H["Harvest<br/>수확 · 정보 탐색"] --> D["Doma<br/>도마 · 작업 분해"]
    D --> C["Controller<br/>김장 반장 · 승인 및 배정"]
    C --> W["Workers / Tools<br/>김치 담그기 · 실행"]
    W --> V["Verifier<br/>간 보기 · 독립 검수"]
    V -->|통과| R(["완료"])
    V -. "정보 부족" .-> H
    V -. "계획 수정" .-> D
    V -. "재작업 검토" .-> C
    V -. "검증된 경험" .-> K["Kimchi Master<br/>김치 장인 · 실험적 기억"]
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

| 계층 | 역할 |
| --- | --- |
| 1. 사용자 인터페이스 | CLI, 자연어, Steering, 승인·진행 표시 |
| 2. 중앙 제어 | Controller, 상태, 승인, 예산, 배정, 중단·재개 |
| 3. Harvest | 지도, 정적 관계, 원문 발췌 |
| 4. Doma | 작업 카드, 범위, 의존 관계 |
| 5. 실행 | Worker, 모델 어댑터, 등록 도구, 스킬, MCP, 영수증 |
| 6. 독립 검수 | 범위, 스냅샷, 구조, 승인된 테스트 증거 |
| 7. 공통 데이터·기억 | SQLite, 사실, 진행 그래프, 문맥 보관함, Trace, 2KB 책갈피; Kimchi Master는 합성 경로 연결 |

### 구성별 구현 상태

| 구성 | 역할 | 현재 상태 |
| --- | --- | --- |
| **Harvest** (기존 Cake) | 제한된 스냅샷에서 필요한 원문 탐색 | 실제 Git 프로젝트 읽기 전용 시범 구현 |
| **Doma** | 작업 분해, 범위와 의존 관계 계획 | 실제 프로젝트 읽기 전용 카드 제안 · 합성 프리뷰 유지 |
| **Controller** | 승인, 배정, 단일 쓰기 상태 관리, 영수증 | 구현; 작업 유형별 별도 경로 |
| **Workers / Tools** | 모의 작업 및 제한된 실제 문서·파일 편집 | 정해진 범위에서 구현 |
| **Verifier** | 스냅샷, 구조 및 별도 승인 테스트 검증 | 각 작업 경로에서 구현 |
| **Steering** | 안전한 경계에서 중단·재개·취소 | 부분 구현; 실시간 모델 중단 미지원 |
| **Kimchi Master** | 검증된 기억의 심사·재사용·폐기 | 합성 검수 증거·승인·제한 회수 연결 |

위 그림의 점선은 통합 목표를 나타냅니다. 실제 작업 유형별로 지원 범위가 다르며 Kimchi Master는 합성 경로에만 연결되며 실제 모델·프로젝트의 기억은 미연결입니다. [통합 설계](docs/kimjang-design-v02.md) · [수확 설계](docs/cake-architecture.md) · [도마 설계](docs/dynamic-planning.md) · [기억 설계](docs/kimchi-master.md).

## 시작하기

Python 3.11+와 로컬 Git이 필요합니다. macOS와 Linux를 지원하며, Windows에서는 POSIX `fcntl.flock`을 위해 WSL2를 사용하세요.

```sh
git clone https://github.com/pullyo/kimjang.git
cd kimjang
./kimjang
```

`kimjang ❯`에서 선택적 로컬 모델 설정 후 자연어로 등록 도구를 요청할 수 있습니다. 모델 없이 합성 데모만 실행하려면 `/demo`를 입력하세요. `/status`는 작업 현황, `/inspect <작업 ID>`는 검수 증거를 표시합니다. 빈 Enter는 작업을 시작하지 않습니다.

### 오프라인 합성 데모 실행

```sh
state="$(mktemp -d)/state"
./kimjang --state "$state" start examples/settings-demo.json
./kimjang --state "$state" status settings
./kimjang --state "$state" verify settings
```

정상 상태는 `READY_TO_VERIFY → VERIFIED`입니다. 준비된 모의 작업 카드 두 장이 서로 다른 Git worktree에서 병렬 실행되며, 후속 작업은 선행 작업을 기다립니다. 합성 검수기는 변경된 코드를 실행하지 않습니다. 복구 가능한 작업은 `resume`으로 이어가고 영수증 없는 실행 의도는 `BLOCKED`로 남습니다.

### 제한된 실제 작업

| 작업 | 사용법 | 검증 범위 |
| --- | --- | --- |
| HWPX 문서 | `./kimjang document original.hwpx --list` 또는 콘솔 `/document` | 승인된 텍스트를 사본으로 편집; 구조 검증, 의미·조판은 별도 확인 |
| 코드·텍스트 파일 | 콘솔 `/agent "example.py" "./output"` | 정확히 일치하는 한 구간 수정, 원본 보존, Python/JSON 구문 확인 |
| 프로젝트 탐색 | `./kimjang project map /path/to/repo` | Git으로 추적되는 UTF-8 원문과 Python 정적 관계, 읽기 전용 |
| 프로젝트 계획 | `./kimjang project plan /path/to/repo --request "total_price 수정"`; 콘솔 `/project-plan` | 파일·정적 의존 관계·관련 테스트 제안, 범위·수정·테스트 별도 승인 |
| 프로젝트 수정·테스트 | `./kimjang project --help` | 명시적으로 선택한 최대 4개 파일의 사본 수정; 신뢰한 코드의 고정 unittest만 별도 승인 후 실행 |
| 도구·스킬·MCP | `./kimjang tools list`, `./kimjang skills list`, `./kimjang mcp list` | 등록 도구, 정확한 호출 승인; 외부 로컬 MCP 결과는 미검증 상태 |

선택적 로컬 모델은 Git에서 제외되는 `.env.document-model.json`에 기존 MLX Python 환경과 모델의 절대 경로를 지정합니다. 모델은 작업을 제안할 뿐 실행 권한을 부여할 수 없습니다. [도구·스킬·MCP 상세 사용법](docs/tool-skill-mcp.md) · [전체 한국어 사용 가이드](docs/guide.ko.md).

### 작업 복구와 문맥 관리

```sh
state="$(mktemp -d)/state"
./kimjang --state "$state" start examples/settings-demo.json --one-batch
./kimjang --state "$state" checkpoint settings
./kimjang --state "$state" checkpoint-inspect settings > settings-checkpoint.json
./kimjang --state "$state" handoff-check settings settings-checkpoint.json
./kimjang --state "$state" resume settings
./kimjang --state "$state" verify settings
```

`./kimjang --state "$state" memory list`로 합성 검수 기억과 심사 이력을 읽기 전용으로 조회할 수 있습니다. 명시적 승인 전에는 회수하지 않습니다.

SQLite에는 실행 의도, 영수증, 진행 기록 및 검색 가능한 문맥 보관함(FTS5 또는 LIKE 대체 경로)을 유지합니다. 합성 호출의 문맥 상한은 8,000 UTF-8 직렬화 바이트이며 모델 토큰 수나 비용이 아닙니다. 인계 검증은 기존 로컬 증거와 대조할 뿐 실행 권한을 부여하지 않습니다.

## 검증과 현재 한계

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

김치 장인 합성 경로 연결 후 로컬 **283개 테스트 및 Ruff 통과** (Python 3.15.2). 환경별 최신 결과는 [GitHub Actions](https://github.com/pullyo/kimjang/actions), 과거 기록은 [CI·PTY 검증 근거](docs/ci-validation.md)를 참고하세요. 합성 테스트 통과만으로 범용 실사용 성능을 입증하지는 않습니다.

**아직 개발 중인 기능:** 실제 작업 경로를 잇는 선택적 순환, 범용 자동 작업 분해, 실행 중 실시간 중단, 실제 모델·프로젝트 기억 관리 및 OS 수준 격리. 모델이 임의 셸 명령을 실행할 수 없으며, 테스트 실행은 명시적으로 신뢰한 프로젝트에만 허용합니다. 사본 작업 공간은 보안 샌드박스가 아닙니다. 일반화된 토큰 절감이나 비용 절감 효과는 아직 측정·입증하지 않았습니다.

## 소스 구성

| 경로 | 역할 |
| --- | --- |
| `kimjang`, `blusil` | 기본 CLI 및 호환 명령 |
| `ownerchef/controller.py`, `store.py` | 합성 제어기와 SQLite 상태 |
| `ownerchef/project_cake.py`, `project_work.py` | 제한된 실제 프로젝트 탐색과 사본 수정 |
| `ownerchef/agent_runtime.py`, `document_execution.py` | 로컬 모델 도구 계획과 문서 작업 |
| `ownerchef/worker.py`, `workspace.py`, `verifier.py` | 합성 worktree 실행과 검수 |
| `ownerchef/visual/` | 선택적 터미널 연출 |
| `tests/`, `examples/`, `docs/` | 테스트, 합성 예시 및 상세 문서 |

기존 Blue Silence(BluSil)의 새 이름은 KIMJANG(김장)입니다. 기존 `./blusil`, `python3 -B -m ownerchef`, 내부 패키지명, `.owner-chef-state`, 저장 형식은 호환성을 위해 유지합니다.

## 라이선스

[PolyForm Noncommercial 1.0.0](LICENSE)에 따른 소스 공개형 소프트웨어입니다. 라이선스 조건에 따라 비상업적 사용·수정·재배포를 허용하며, 허용되는 경우를 제외한 상업적 이용에는 별도 권리자 허가가 필요합니다.
