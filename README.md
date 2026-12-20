<div align="center">

<img src="docs/blue-silence-art.jpg" alt="Blue Silence (blusil) artwork" width="420" />

# Blue Silence (blusil) · v0.1

**병렬 작업 실행과 독립 검수를 검증하는 오프라인 합성 실행 데모**

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Git worktree](https://img.shields.io/badge/Git-worktree-F05032?style=flat-square&logo=git&logoColor=white)
![Zero dependencies](https://img.shields.io/badge/Zero-dependencies-2ea44f?style=flat-square)
![Offline only](https://img.shields.io/badge/Offline-only-1e3a8a?style=flat-square)
![v0.1 prototype](https://img.shields.io/badge/v0.1-prototype-f59e0b?style=flat-square)

</div>

## 무엇인가, 무엇이 아닌가

**Blue Silence**는 주방장(고정 레시피)이 작업 카드를 만들고, 배정기가 준비된 카드를 최대 2장 동시에 분리된 Git worktree의 모의 셰프에게 맡기고, 제어기가 결과를 통합한 뒤 독립 검수기가 스냅샷 해시로 확인하는 흐름을 검증하는 **합성 실행 데모**입니다.

- **합성 텍스트 파일만 다룹니다.** 실제 프로젝트 지원이나 OS 샌드박스가 아닙니다. 임의 셸 명령이나 작업자가 만든 파일은 실행하지 않습니다.
- **Python 3.11+와 로컬 Git만 필요합니다.** 외부 Python 패키지, 네트워크, 모델 API, Hermes/OMH가 필요 없습니다.
- **계획은 고정 레시피에서 나옵니다.** 주방장은 지정된 고정 레시피를 작업 카드로 바꾸며, 자유문장으로 계획을 생성하지 않습니다. 직접 작성한 단일 카드나 `{id, cards}` 작업 명세도 받습니다.

## 구조

```mermaid
flowchart LR
    A["주방장<br/>(고정 레시피)"] --> B["작업 카드 검증"]
    B --> C["배정기<br/>(최대 2장 동시)"]
    C --> D["분리된 Git worktree<br/>모의 셰프 A / B"]
    D --> E["제어기 통합<br/>(SQLite 단일 쓰기)"]
    E --> F["독립 검수기<br/>(스냅샷 해시 기반)"]
```

## 빠른 시작

맥 터미널에서:

```sh
git clone https://github.com/pullyo/blue-silence.git
cd blue-silence
./blusil
```

첫 입력에서 Enter나 `/demo`를 누르면 합성 데모를 실행합니다.
기존 설치는 프로젝트 폴더에서 `./blusil`을 실행하면 됩니다.
기존 `python3 -B -m ownerchef` 명령도 계속 사용할 수 있습니다.

## JSON 명령으로 데모 실행

```sh
state="$(mktemp -d)/state"
./blusil --state "$state" start examples/settings-demo.json
./blusil --state "$state" status settings
./blusil --state "$state" verify settings
```

정상 상태는 `READY_TO_VERIFY → VERIFIED`입니다. `start`의 `attempt_log`에서 `storage`와 `screen`의 실행 구간이 겹치고 `summary`는 그 둘이 끝난 뒤 시작합니다. 시간은 같은 컴퓨터 내 비교를 위한 단조 시계 나노초 값입니다. Git 작업 공간 준비는 직렬이며, 모의 워커 실행 구간만 병렬입니다.

같은 셸에서 중단된 데모에 대해 `./blusil --state "$state" resume settings`를 실행합니다. 영수증 없는 실행 의도는 `BLOCKED`로 남기며 자동 재실행하지 않습니다. 검수 실패 시 관련 카드와 그 후속 카드를 예산 안에서 한 번 재배정합니다. 재배정 후 `READY_TO_VERIFY`이면 `verify`를 다시 실행합니다. 결과는 JSON의 `status`를 기준으로 읽으세요. 종료 코드 `2`는 잘못된 입력 또는 실행 환경 오류입니다.

## 경계와 증거

| 항목 | 내용 |
| --- | --- |
| 제어기 / SQLite | 제어기만 SQLite에 씁니다. 의도와 멱등 키를 먼저 저장하고 영수증과 통합 결과는 같은 트랜잭션에 기록합니다. |
| 파일 수정 범위 | 알려진 합성 경로만 수정할 수 있고, 새 파일·삭제·테스트 변경은 허용하지 않습니다. 동시 수정 범위가 겹치면 자동으로 덮어쓰지 않습니다. |
| 독립 검수 / 스냅샷 해시 | 검수기는 변경된 코드를 실행하지 않고, 저장된 스냅샷과 현재 산출물 해시를 확인한 뒤 고정 조건을 검사합니다. 이전 검수 기록은 보관되지만, 산출물 변경 후 `status`/`verify`에서 현재 완료 판정에는 사용되지 않습니다. |
| 문맥 상한 | 호출당 UTF-8 직렬화 바이트 8,000(토큰의 근사 단위)과 카드별 누적 입력량, 총 12회 호출입니다. 캐시 히트도 문맥 입력량에는 포함합니다. 실제 모델 토크나이저나 비용·성능 수치가 아닙니다. |
| 신뢰 경계 | 상태 디렉터리는 로컬 사용자가 관리하는 신뢰 경계입니다. 적대적인 프로세스와 동시 파일 변경을 견디는 보안 경계, 실사용 프로젝트 실행은 범위 밖입니다. |

## 터미널 콘솔

```sh
./blusil
```

`blusil ❯`에서 첫 입력으로 Enter를 누르거나 `/demo`를 입력하면 새 모의 작업을 엽니다. 넓은 터미널은 작업 카드가 한 줄에서 갱신되고, 좁은 창이나 파일로 출력할 때는 각 카드를 텍스트로 남깁니다. 작업 목표, 병렬 배정, 통합과 독립 검수를 화면에서 확인할 수 있습니다.

- `/inspect`: 가장 최근 등록된 작업의 변경 파일, 검수 이름과 종료 코드, 로그와 스냅샷 해시를 확인합니다. 특정 작업은 `/inspect <작업 ID>`로 엽니다. 산출물이 바뀌면 과거 검수 기록은 남아도 현재 통과로 표시하지 않습니다.
- `/status`: 작업 목록과 현황. `/start "경로에 공백이 있는 파일.json"`: 작업 명세 열기.
- `/help`: 전체 명령. `/exit`: 종료.

콘솔은 일반 문장이나 임의 셸 명령을 실행하지 않습니다. 모드를 명시하려면 `./blusil shell`을 사용하세요.

`./blusil`은 프로젝트의 기존 `.owner-chef-state`를 그대로 사용합니다. 별도 상태를 원하면 `--state <경로>`를 지정할 수 있습니다. 기존 번호 메뉴는 `./blusil ui`에서, JSON 자동화는 기존 `start`·`status`·`resume`·`verify` 명령에서 그대로 쓸 수 있습니다. 새 UI는 `ownerchef/console.py`에 있습니다.

맥 기본 터미널의 기본 시작 화면은 그림 없이 이름, 모의 모드, 자주 쓰는 명령을 먼저 표시합니다. 창이 좁으면 기호를 빼고 명령을 여러 줄로 나눕니다.

가마솥 애니메이션을 다시 보려면 `OWNER_CHEF_BANNER=cauldron ./blusil`을 실행하세요. 충분히 넓은 컬러 창에서는 첫 입력을 기다리는 동안 김과 거품이 움직입니다. `OWNER_CHEF_NO_MOTION=1`을 주면 움직이지 않습니다.

iTerm2의 직접 세션은 내장 GIF를 표시합니다. 별도 `imgcat` 설치는 필요하지 않습니다. iTerm2에서도 텍스트 시작 화면을 쓰려면 `OWNER_CHEF_BANNER=minimal ./blusil`을 실행하세요.

## 좌우 분할 & 전체 영상 모드

```sh
./blusil split
```

왼쪽은 로컬 영상의 흑백 문자 프레임, 오른쪽은 기존 작업 명령과 검수 로그입니다. 맥의 FFmpeg로 영상만 디코딩하며 소리는 나지 않습니다. 기본 파일은 `~/.local/share/owner-chef/bad-apple.mp4`입니다. 다른 로컬 MP4는 `split --video "/경로/영상.mp4"`로 고를 수 있습니다. `/video`는 처음부터 재생, `/stop`은 정지, `/exit`는 종료입니다. 창이 좁거나 낮으면 오른쪽 터미널만 표시됩니다. 영상 파일은 저장소에 포함하지 않습니다.

출처: [Bad Apple!! 그림자 PV 원본](https://www.nicovideo.jp/watch/sm8628149), [Internet Archive 보존본](https://archive.org/details/nicovideo-sm8628149).

영상만 터미널에 꽉 차게 재생하려면 `./blusil video`를 실행하세요. 문자 글리프 대신 터미널 칸 전체를 배경색으로 채웁니다. 기본은 가운데를 기준으로 여백 없이 표시하므로 창 비율에 따라 가장자리가 잘릴 수 있습니다. `video --fit`은 검은 여백을 허용해 전체 장면을 표시합니다. `q`나 Esc로 종료합니다. 이 모드 역시 무음입니다.

## 파일 구조

- `ownerchef/chef.py`, `contracts.py`: 작업 분해, 카드 검증
- `ownerchef/controller.py`, `store.py`: 배정/상태/재개와 SQLite 기록
- `ownerchef/worker.py`, `workspace.py`: 모의 셰프/문맥 조립과 합성 Git 작업 영역
- `ownerchef/verifier.py`, `__main__.py`: 검수와 CLI
- `ownerchef/console.py`, `ui.py`: 터미널 콘솔과 기존 번호 메뉴
- `ownerchef/cauldron.py`, `split.py`, `fullvideo.py`: 가마솥 배너, 좌우 분할, 전체 영상 모드
- `examples/settings-demo.json`, `tests/test_cli.py`, `docs/implementation-plan.md`, `docs/console-workboard.md`
- `docs/blue-silence-art.jpg`: README 대표 이미지

## 테스트

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```
