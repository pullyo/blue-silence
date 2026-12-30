# Purify × Blue Silence — 검증된 작업 시작 게이트 (외부 파일럿)

**상태:** 2026-12-28 로컬 검증. Purify와 Blue Silence의 기존 코드를 외부 예제로 연결한 합성 재현이며, Blue Silence Controller에 보안 게이트가 내장된 것은 아닙니다.

## 1. 역할을 섞지 않습니다

| 구성 | 책임 | 지금 가능한 것 |
|---|---|---|
| Purify (보안 관문) | 에이전트가 읽을 지침·설정·파일의 위험 신호 및 검사 범위 보고 | 로컬 정적 검사, JSON 결과, 시작 지침 검사 및 통과한 정확한 바이트 반환 |
| Blue Silence (작업 통제) | 사용자가 선택한 프로젝트 탐색, 계획, 승인, 작업 실행 및 독립 검수 | 읽기 전용 Context Retrieval 지도, 작업별 승인·사본·검수 경로 |
| 외부 파일럿 | 두 도구 결과를 대조하고 읽기 전용 탐색을 시작할지 결정 | 고정된 합성 파일 검사, 내용 해시 대조, 실패 및 변경 시 중지 |

Purify는 위험 패턴을 보고하지만 파일을 자동 수정하거나 소독하지 않습니다. Blue Silence는 Purify 통과를 작업 실행 권한으로 취급하지 않습니다. 둘을 붙여도 운영체제 수준 격리나 악성 코드 차단 성능이 증명되는 것은 아닙니다.

실제로 확인한 로컬 저장소는 `~/Projects/audit-harness`이며, Git 원격은 `https://github.com/pullyo/purify.git`입니다. Blue Silence는 `~/Projects/blue-silence`입니다. Purify 모델 벤치마크 임시 폴더를 저장소로 사용하지 않습니다.

## 2. 1회 실행으로 재현하기

Python 3.11 이상, 로컬 Git, 신뢰하고 검토한 두 저장소가 필요합니다. 아래 예제는 임시 폴더에 직접 만든 **두 개의 합성 Git 프로젝트**만 다룹니다. 실제 사용자 프로젝트나 홈 전체를 검사하지 않습니다.

```sh
cd ~/Projects/blue-silence
python3 -B examples/purify_replay.py --purify-root ~/Projects/audit-harness
```

이 예제는 매 실행마다 임시 상태·홈·정책 디렉터리를 사용하고, 종료 시 임시 파일을 정리합니다. Purify의 CLI 구현 `aharness.cli.main(..., trust_root=...)`을 별도 프로세스에서 호출하며 명시된 임시 신뢰 루트에서 내장 기본 정책을 사용합니다. 기본 정책은 네트워크 OFF, 모델 판정 비활성, 빈 예외 목록입니다. 사용자 기존 `~/.audit-harness`의 정책을 읽거나 바꾸지 않습니다. `--assist`, `--assist-local`, `audit`, 온라인 패키지 조회, 모델 실행, 실제 작동 명령, 커밋을 호출하지 않습니다.

별도 파일로 결과를 남기려면 출력 경로를 검사 대상이 아닌 곳에 정합니다.

```sh
python3 -B examples/purify_replay.py --purify-root ~/Projects/audit-harness > /tmp/blusil-purify-result.json
```

> 실행하는 Python과 두 체크아웃 자체는 신뢰한 코드여야 합니다. 이 예제에는 임의 프로젝트 경로를 추가로 받는 기능이 없습니다. 일반 자료나 비밀 파일을 넣어서 재현하지 마세요.

## 3. 실제 재현 경로

1. 정상 지침 `AGENTS.md` 및 계산 예시 파일 `calc.py`를 가진 합성 Git 작업 트리를 생성하고 추적 파일로 등록합니다.
2. Purify `scan --json -- PROJECT`의 프로세스 종료값과 JSON 문서를 대조합니다.
3. 별도로 Purify `preflight --emit -- AGENTS.md`를 실행합니다. 통과 시 반환된 정확한 바이트의 SHA-256을 검사 전 지침 해시와 대조합니다.
4. 정상 검사, 범위 완전성, 오류 없음, 내용 동일 조건이 모두 성립할 때만 Blue Silence `project map`을 호출합니다.
5. Context Retrieval 결과의 두 파일별 해시, 스냅샷 해시, 인덱싱 범위 및 실행 권한 없음 표시를 검사합니다. 동일한 허용 파일로 한 번 더 실행해 지도 결과를 비교합니다.
6. Purify가 위험 패턴을 찾은 별도 합성 지침에서는 종료값과 차단 규칙을 보고하며 Context Retrieval를 호출하지 않습니다.
7. 정상 검사 후의 파일을 일부러 변경한 사례에서도 이전 허용 결과를 무효화하고 새 검사 요구로 중지합니다.

```mermaid
flowchart TD
    A[고정된 합성 파일] --> P[Purify 정적 검사 + 지침 preflight]
    P --> Q{CLEAN · 범위 완전 · 해시 동일}
    Q -->|아니오| X[중지 · 새로운 확인]
    Q -->|예| H[BluSil 읽기 전용 Context Retrieval]
    H --> V[파일별 해시 · 스냅샷 대조]
    V --> M[검사된 지도 증거]
    V -->|불일치| X
```

정상 지침과 위험 신호의 내용은 오직 시험용 데이터입니다. 위험 신호 문자열은 Purify 자체의 시작 지침 테스트 사례에서 사용하는 표시이며, 명령으로 실행하거나 모델의 지침으로 사용하지 않습니다.

## 4. 로컬 실행에서 확인된 결과

Python 3.15.2의 실제 로컬 실행에서 다음을 확인했습니다. Purify 규칙집은 `2026.12.18+rules.m1`입니다.

| 검사 | 실제 확인 |
|---|---|
| 정상 합성 프로젝트 | `CLEAN`, 스캔 종료값 0, 검사 파일 2개, `complete=true`, 범위 누락 없음 |
| 정상 시작 지침 | `preflight` 종료값 0, 반환 40바이트, 입력 해시 동일 |
| 정상 Context Retrieval | 두 파일의 해시가 같음, `execution_authority=false`, `os_sandbox_verified=false` |
| 동일 스냅샷 재생 | 두 번의 Context Retrieval 결과가 동일 (`repeat_same=true`) |
| 위험 신호 합성 프로젝트 | `HARD_BLOCK`, 스캔 종료값 1, 규칙 `AGT-001`, 검사 파일 2개 |
| 차단된 시작 지침 | `preflight` 종료값 2, 출력 0바이트 |
| 차단 후 Context Retrieval | 미실행 (`started=false`) |
| 이전 허용 이후 파일 변경 | 미실행 (`started=false`) |

정상 상태의 Context Retrieval 스냅샷 해시: `fd05214b7c58822b7ce8fc2a8b470d198c088cd2920655d52d14d52af7e83386`

추가로 Purify 기존 시작 지침 검사 테스트 5개와 Blue Silence 기존 프로젝트 탐색 테스트 7개도 각각 통과했습니다.

이는 특정 두 합성 파일에서의 기능 동작 검증으로, 실사용 토큰/속도/환각/공격 탐지율 등을 측정한 벤치마크가 아닙니다.

## 5. 실제 연동 시 허용 조건과 제한

기존 Purify 실행 명령은 다음과 같습니다.

```sh
./purify scan --json /path/to/project
./purify preflight --emit /path/to/project/AGENTS.md
```

일반 명령은 Purify의 신뢰 루트 정책을 사용합니다. 정책이 네트워크 OFF이고 모델 판정이 꺼져 있는지 직접 확인해야 하며, 위 시험 예제는 그 정책의 영향을 피하기 위해 독립된 임시 신뢰 루트를 사용합니다.

스캔 결과의 `CLEAN`은 구성 규칙에 걸린 문제가 없다는 뜻이지 안전을 증명하지 않습니다. `GRAY`, `HARD_BLOCK`, `ERROR`, 비정상 종료, 보고서 파싱 실패, 검사 범위 누락 또는 변경 감지에는 자동 진행을 허용하지 않습니다. 전체 프로젝트와 시작 지침은 서로 다른 검사입니다. `preflight`가 통과해도 기타 설정이나 다른 지침 파일까지 통과한 것은 아닙니다.

Purify의 `hook`은 현재 Claude Code의 PreToolUse 파일 읽기 규약에 대한 별도 진입점입니다. 이 파일럿은 훅을 설치하지 않으며 Blue Silence의 내장 도구나 MCP에 등록하지도 않습니다. 기존 BluSil의 외부 MCP 결과는 `COMPLETED_UNVERIFIED`이고, 자동 보안 승인 근거로 사용할 수 없습니다.

### 정식 연동을 승인하기 전 필요한 작업

- **입력 경계**: 등록 스킬, 프로젝트 지침, 모델에게 보여줄 실제 발췌·파일, 외부 도구 설명 및 응답 등 각각의 검사 범위를 명확히 정의합니다.
- **내용 바인딩**: 신뢰한 게이트가 받은 정확한 bytes, 정책 및 규칙집 해시, 입력 스냅샷과 검사 범위를 작업 계획·승인에 연결합니다. 특히 `preflight --emit`의 통과한 지침 bytes를 실제 로더가 그대로 사용해야 합니다.
- **TOCTOU 대응**: 이 예제는 검사 전후와 Context Retrieval 직전/직후 해시를 비교하지만, 일반 파일 시스템 경합을 완벽히 막지 않습니다. 일반적인 작업에서 검사 후 경로를 다시 읽어 권한을 얻게 하는 방식은 그대로 사용하면 안 됩니다.
- **독립 검수 및 승인**: 작업을 시작하더라도 Controller의 기존 정확한 호출 승인과 실행 영수증, 독립 검수는 유지합니다. Purify 검사 결과만으로 승인·실행 또는 `VERIFIED`로 자동 전이하지 않습니다.
- **산출물 재검사**: 편집 이후 새로운 결과물이 사용될 때 별도 검사하고 변경된 해시와 새로운 범위에 맞춰 새 승인 필요 여부를 판단합니다.
- **회귀 테스트**: 정상, 차단, 검사 범위 누락, 해시 변경, 정책 변경, 비정상 종료, 시간 초과, 외부 도구 결과를 자동화된 Controller 경계에서 검증해야 합니다.

**현재 완료한 것은 외부 합성 재현입니다.** 실제 작업경로에서 Purify를 자동 호출하거나, 사용자 입력을 차단하거나, 모델 문맥에 검사한 지침을 강제하는 기능은 아직 구현하지 않았습니다.

### 참고 소스

- Purify: `README.md`, `aharness/cli.py`, `aharness/preflight.py`, `aharness/trust.py`, `aharness/core.py`, `tests/test_preflight.py` (로컬 `~/Projects/audit-harness`)
- Blue Silence: `README.ko.md`, `ownerchef/project_cake.py`, `docs/tool-skill-mcp.md`
- 이 파일럿: [examples/purify_replay.py](../examples/purify_replay.py)
