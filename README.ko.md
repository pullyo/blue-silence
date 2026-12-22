<div align="center">

<img src="docs/blue-silence-art.png" alt="Blue Silence (blusil) artwork" width="280" />

# Blue Silence (blusil)

**작업을 병렬로 실행하고, 결과를 독립적으로 검수하는 무의존성 오프라인 프로토타입**

<p>
  <a href="README.md">English</a> · <strong>한국어</strong>
</p>

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Git worktree](https://img.shields.io/badge/Git-worktree-F05032?style=flat-square&logo=git&logoColor=white)
![Zero dependencies](https://img.shields.io/badge/Zero-dependencies-2ea44f?style=flat-square)
![Offline only](https://img.shields.io/badge/Offline-only-1e3a8a?style=flat-square)
![v0.1 prototype](https://img.shields.io/badge/v0.1-prototype-f59e0b?style=flat-square)

</div>

---

많은 멀티 에이전트 데모는 계획·실행·검수를 한 루프에 섞어 버립니다. 중간에 실패하거나 파일이 바뀌면 실제로 무엇이 실행됐는지, 결과를 계속 믿어도 되는지 판단하기 어렵습니다.

**Blue Silence(`blusil`)**는 이 역할을 분리해 **Python 3.11+**와 **로컬 Git**만으로 검증하는 미니멀·결정론적 오프라인 프로토타입입니다.

- **격리된 병렬 실행** — 준비된 작업 카드를 최대 2장 동시에 별도 Git worktree에서 실행합니다.
- **단일 쓰기 상태 저장소** — 제어기만 SQLite에 쓰며, 의도와 멱등 키를 먼저 저장하고 영수증과 통합 결과를 같은 트랜잭션에 기록합니다.
- **독립 검수** — 검수기는 작업자 코드를 실행하지 않고, 스냅샷 해시와 고정 조건만 확인합니다.
- **블랙박스 없음** — 외부 패키지, 네트워크, 모델 API가 전혀 필요 없습니다.

> [!NOTE]
> `v0.1`은 **오프라인 합성 실행 데모**입니다. 알려진 합성 텍스트 파일만 다루고 고정 레시피(또는 직접 작성한 `{id, cards}` JSON 명세)로 카드를 만들며, 임의 셸 명령 실행이나 OS 샌드박스는 제공하지 않습니다.

## 구조

```mermaid
flowchart LR
    A["주방장<br/>(고정 레시피)"] --> B["작업 카드 검증"]
    B --> C["배정기<br/>(최대 2장 동시)"]
    C --> D["분리된 Git worktree<br/>모의 셰프 A / B"]
    D --> E["제어기 통합<br/>(SQLite 단일 쓰기)"]
    E --> F["독립 검수기<br/>(스냅샷 해시 기반)"]
```

## 요구사항과 호환성

Python 3.11+와 로컬 Git이 필요합니다. 대상 플랫폼은 macOS와 Linux(POSIX)이며 Windows에서는 WSL2를 사용하세요(`fcntl.flock` 사용). 최신 수정본의 Ubuntu/macOS 원격 CI 통과는 아직 확인하지 않았습니다. CLI는 `blusil`, 내부 패키지 `ownerchef`와 `.owner-chef-state`는 기존 상태 호환성을 위해 유지합니다.

## 추가된 핵심 기능

- 상태 변경 기반 배정, 공유 사실 DB, 진행 그래프, 제한된 실행 기록 검색.
- 관찰과 행동의 버전 바인딩, 정확한 인자에 묶인 1회성 승인 및 실행 전 강제 검사.
- 컨텍스트 보관함(FTS5 또는 LIKE), 짧은 미리보기, 2KB 재개 책갈피.
- 중간 체크포인트와 읽기 전용 인계 수신 검증. 기존 로컬 증거와 대조하며 실행 권한을 부여하지 않습니다.
- **Cake(탐색):** 명시적인 합성 카드의 `cake_context: true` 옵션으로 제어기·워커가 승인 범위 내 원문 발췌를 선택합니다. 기존 독립 검수는 유지됩니다. [설계](docs/cake-architecture.md)
- **Steering(제어):** 안전한 배치 경계에서 멈추고 실행 가능한 기존 카드의 우선순위를 조정합니다. 실제 LLM 생성 중단은 미구현입니다.
- 선택적 시각화 모듈 분리 및 기존 import 호환성 유지.

위 구현 기능은 로컬 합성 데모입니다. Cake의 합성 연동만으로 실제 모델 토큰 절감이나 임의 프로젝트 탐색 성능을 입증하지는 않습니다. 자세한 명령과 동작 범위는 [전체 한국어 사용 가이드](docs/guide.ko.md)를 참고하세요. 실제 모델 실행·외부 하네스 연동과 OS 격리는 아직 검증하지 않았습니다.

### 설계 및 연구 (런타임 미구현)

- **Kimchi Master(기억):** 증거 기반 기억 숙성·폐기와 버전별 사용자 검토를 다루는 [설계안](docs/kimchi-master.md).
- **동적 계획:** 제한된 읽기 전용 계획 미리보기와 합성 스케줄 후보를 다루는 [설계안](docs/dynamic-planning.md).
- **로컬 Advisor:** 합성 의도 분류를 대상으로 한 [독립 연구](docs/local-advisor-pilot.md). 자동 배정이나 도구 권한 없음.
- [v0.2 설계와 검토 우선순위](docs/blusil-design-v02.md): 탐색 바이트, 전달 문맥 바이트, 실제 측정된 모델 토큰·비용을 구분하는 계측을 제안합니다. 모델 절감 효과를 주장하지 않습니다.

## 빠른 시작

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
./blusil
```

`blusil ❯` 프롬프트에서 **Enter**를 누르거나 `/demo`를 입력하면 합성 데모가 실행됩니다. 기존 `python3 -B -m ownerchef` 명령도 그대로 사용할 수 있습니다.

### JSON 명령으로 실행

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json
./blusil --state "$state" status settings
./blusil --state "$state" verify settings
```

- 정상 상태 흐름: `READY_TO_VERIFY → VERIFIED`.
- `start`의 `attempt_log`에서 `storage`와 `screen`의 실행 구간이 겹치고, `summary`는 둘 다 끝난 뒤 시작합니다(단조 시계 나노초 기준). Git 작업 공간 준비는 직렬이며, 모의 워커 실행 구간만 병렬입니다.
- 작업 중 개입(합성 터미널 전용): `./blusil --state "$state" start examples/settings-demo.json --interactive` 실행 중 Enter 또는 `/pause`를 입력하면 현재 배치의 영수증을 보존하고 안전한 경계에서 `PAUSED`가 됩니다. 명시적으로 재개하기 전에는 다음 배치를 시작하지 않습니다. 두 선행 카드 완료 후 `resume settings --prefer summary`, 콘솔에서는 `/resume settings summary`로 우선 카드를 지정할 수 있습니다. 기존 계약과 의존성·승인은 바뀌지 않으며 입력 문장을 명령으로 실행하지 않습니다. 일반 콘솔에서는 `잠깐 멈춰줘`, `계속해줘`, `요약 먼저 해줘` 같은 제한된 자연어 표현도 사용할 수 있습니다. 해석되지 않는 지시는 멈춘 채 유지하며 실행하지 않습니다. 실제 모델 생성 중단과 자유형 목표 변경은 미지원입니다.
- 품질 벌점은 JSON 상태의 `quality`에 표시됩니다. 확인된 변경안 계약 위반 3점, 독립 검수 실패 2점, 같은 경로의 재검수 실패 4점입니다. 영수증은 한 번만 집계하며 이후 통과해도 이전 벌점이 사라지지 않습니다. 프로바이더 장애, 승인 대기, 사용자 요청 중단, 불완전한 증거에는 벌점을 주지 않습니다. 벌점은 참고 지표이며 실행 권한이나 배정 규칙을 바꾸지 않습니다.
- 중단된 실행은 `./blusil --state "$state" resume settings`로 재개합니다. 영수증 없는 실행 의도는 `BLOCKED`로 남고 자동 재실행하지 않습니다.
- 검수 실패 시 관련 카드와 후속 카드를 예산 안에서 한 번 재배정합니다. 상태가 `READY_TO_VERIFY`로 돌아오면 `verify`를 다시 실행하세요.
- 자동화에서는 JSON의 `status`를 기준으로 판단하세요. 종료 코드 `2`는 잘못된 입력 또는 실행 환경 오류입니다.

## 경계와 증거

| 항목 | 내용 |
| --- | --- |
| **제어기 / SQLite** | 제어기만 SQLite에 씁니다. 의도와 멱등 키를 먼저 저장하고 영수증과 통합 결과는 같은 트랜잭션에 기록합니다. |
| **파일 수정 범위** | 알려진 합성 경로만 수정할 수 있고, 새 파일·삭제·테스트 변경은 허용하지 않습니다. 동시 수정 범위가 겹치면 자동으로 덮어쓰지 않습니다. |
| **독립 검수 / 스냅샷 해시** | 변경된 코드를 실행하지 않고, 저장된 스냅샷과 현재 산출물 해시를 확인한 뒤 고정 조건을 검사합니다. 산출물이 바뀌면 이전 검수 기록은 보관되지만 현재 완료 판정에는 쓰이지 않습니다. |
| **문맥 상한** | 호출당 UTF-8 직렬화 바이트 8,000(토큰 근사 단위), 카드별 누적 입력량, 총 12회 호출 상한(캐시 히트 포함). 실제 모델 토크나이저나 비용 수치가 아닙니다. |
| **신뢰 경계** | 상태 디렉터리는 로컬 사용자가 관리하는 신뢰 경계입니다. 적대적 프로세스, 동시 외부 변경, 실사용 프로젝트 실행은 범위 밖입니다. |

## 터미널 콘솔

```sh
./blusil
```

`blusil ❯`에서 쓸 수 있는 주요 명령:
- `Enter` 또는 `/demo` — 새 모의 작업 실행
- `/inspect` (또는 `/inspect <작업 ID>`) — 변경 파일, 검수 이름과 종료 코드, 로그, 스냅샷 해시 확인
- `/status` — 작업 목록과 현황
- `/start "경로에 공백이 있는 파일.json"` — 직접 작성한 작업 명세 실행
- `/help` / `/exit` — 전체 명령 / 종료

콘솔은 일반 문장이나 임의 셸 명령을 실행하지 않습니다. 모드를 명시하려면 `./blusil shell`, 기존 번호 메뉴는 `./blusil ui`를 사용하세요. 상태는 기본 `.owner-chef-state`에 저장되며 `--state <경로>`로 분리할 수 있습니다.

<details>
<summary><strong>배너 및 선택적 영상 모드 (cauldron, split, video)</strong></summary>

#### 터미널 배너
- 맥 기본 터미널의 시작 화면은 그림 없는 텍스트(이름, 모의 모드, 자주 쓰는 명령)가 기본입니다.
- `OWNER_CHEF_BANNER=cauldron ./blusil`로 움직이는 가마솥 배너를 켤 수 있습니다(`OWNER_CHEF_NO_MOTION=1`로 정지).
- iTerm2 직접 세션은 내장 GIF를 표시합니다(`imgcat` 불필요). 텍스트 모드를 쓰려면 `OWNER_CHEF_BANNER=minimal ./blusil`을 실행하세요.

#### 좌우 분할 & 전체 영상 모드 (로컬 무음 재생)
```sh
./blusil split
```
왼쪽에 로컬 영상의 흑백 문자 프레임, 오른쪽에 작업 명령과 검수 로그를 표시합니다(FFmpeg 필요, 무음). 기본 파일은 `~/.local/share/owner-chef/bad-apple.mp4`이며 `split --video "/경로/영상.mp4"`로 변경할 수 있습니다. `/video`, `/stop`, `/exit`를 지원하며 영상 파일은 저장소에 포함하지 않습니다.

출처: [Bad Apple!! 그림자 PV 원본](https://www.nicovideo.jp/watch/sm8628149) · [Internet Archive 보존본](https://archive.org/details/nicovideo-sm8628149).

영상만 터미널에 꽉 차게 재생하려면 `./blusil video`를 실행하세요(`video --fit`은 검은 여백 포함 전체 화면). `q`나 `Esc`로 종료합니다.

</details>

## 파일 구조

- `ownerchef/chef.py`, `contracts.py` — 작업 분해, 카드 검증
- `ownerchef/controller.py`, `store.py` — 배정/상태/재개와 SQLite 기록
- `ownerchef/worker.py`, `workspace.py` — 모의 셰프/문맥 조립과 합성 Git 작업 영역
- `ownerchef/verifier.py`, `__main__.py` — 검수와 CLI
- `ownerchef/console.py`, `ui.py` — 터미널 콘솔과 기존 번호 메뉴
- `ownerchef/visual/` — 선택적 배너, 좌우 분할, 전체 영상 모드(기존 모듈 호환 유지)
- `ownerchef/checkpoint.py`, `handoff.py`, `context_filter.py`, `resume_block.py` — 인계, 컨텍스트 보관함, 재개
- `examples/settings-demo.json`, `tests/test_cli.py`, `docs/implementation-plan.md`, `docs/console-workboard.md`
- `docs/blue-silence-art.png` — README 대표 이미지

## 테스트

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

## 라이선스

Blue Silence는 앞으로 [PolyForm Noncommercial License 1.0.0](LICENSE)에 따른 소스 공개형 소프트웨어로 배포합니다. 라이선스 조건 내 비상업적 사용·수정·재배포를 허용합니다. 상업적 이용은 라이선스가 허용하는 경우(특정 기관 예외 포함)를 제외하고 해당 권리자의 별도 허가가 필요합니다.

이미 [AGPL-3.0-only로 공개된 버전](https://github.com/pullyo/blue-silence/tree/4d41664148bb3ada9e02d81f5ec88261e4455d31)은 기존 라이선스로 이용할 수 있으며 이전에 부여된 권한을 소급 철회하지 않습니다. 제삼자 자료가 있는 경우 각 권리와 라이선스가 그대로 적용됩니다.
