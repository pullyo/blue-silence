# Dynamic Task Planning — 동적 작업 분해 설계 초안

> 현재 공개 명칭은 [구성요소 명칭표](component-names.md)를 따릅니다. 아래 기록의 날짜, 당시 구현 범위 및 내부 코드·스키마 이름은 유지합니다.

상태: 2026-12-25 KST · 기존 합성 계획에 더해 실제 프로젝트의 읽기 전용 제안 파일럿 연결.
일반 자동 실행·동적 병렬 스케줄러·OS 격리 미구현. 아래 원래 설계는 목표로 유지한다.

## 실제 프로젝트 계획 파일럿

`./blusil project plan /path/to/repo --request "total_price 수정"`은 Context Retrieval가
찾은 관련 Git 추적 UTF-8 파일의 원문 발췌를 기존 로컬 모델에 8,000바이트 이하로
제공한다. 모델은 최대 네 개의 파일별 작업 목표만 제안한다. 임의 명령, 새 파일,
테스트 경로 쓰기, 후보 밖 파일을 거부한다. 명시된 추적 파일 경로가 있으면 해당 범위로만 제안을 제한한다. 정적 import 연결과 정확한 테스트 파일명으로 선행 카드와 관련
테스트 후보를 표시하되 런타임 관계는 미확인으로 남긴다. 정적 순환은 보류한다.

`--heuristic` 옵션은 모델 없이 검색 후보를 보여 주는 방식이며 의미 기반 작업 분해가 아니다.
`PREVIEW_ONLY`와 `execution_authority: false`를 유지하고 스냅샷 해시와 제안 해시를 반환한다.
CLI의 `project edit-plan --snapshot <검토한 해시>`는 원본이 바뀌면 모델 호출 전에 거부한다.
콘솔에서는 `/project-plan <Git 프로젝트> <외부 출력폴더>`를 실행하고 자연어로 목표를
입력한다. 파일 범위를 YES로 검토한 후에만 실제 변경 제안이 생성되며,
정확한 변경안과 복사본 생성, 신뢰하는 테스트 실행은 각각 별도 승인한다.
범위 검토는 승인된 실제 수정 호출이 아니며, 이 단계가 일반 병렬 실행을 제공하지 않는다.

## 1. 목적과 경계

고정된 합성 파일명에 의존하는 현재 v0.1과 달리, 사용자가 명시적으로
선택하고 읽기 범위를 승인한 로컬 개발 프로젝트 및 목표를 바탕으로
작업 카드 계획을 만들고 설명할 수 있게 한다. 여기서 '동적'은 임의의 실행 권한을
뜻하지 않는다. 카드의 제안·검토·검증 결과를 모델과 분리한다.

첫 구현 후보는 **읽기 전용 계획 미리보기 + 합성 카드 시뮬레이션**이다.
실제 저장소의 수정, 커맨드 실행, 모델의 도구 연결, 네트워크 대상 작업 및
무인 반복 실행은 이 설계의 구현 범위가 아니다. 실제 프로젝트에서의 테스트
실행 및 변경 적용은 사용자 승인과 검증된 실행 격리를 갖춘 별도 후속 과제로 둔다.
Git worktree는 작업 복사본 분리일 뿐 OS 샌드박스가 아니다.
기존 `os_sandbox_verified: false`, `execution_authority: false`,
단일 SQLite 작성자, 영수증 없는 의도 차단, 고정 검수 등은 그대로 유지한다.

## 2. 현재 모듈과 변경 경계

| 현재 코드 | 확인된 책임 | 제안 방향 |
|---|---|---|
| `cake.py: build_map, Exploration, card_scope` | 고정 합성 텍스트의 제한된 그래프 조회·발췌 | 사용자 선택 범위의 읽기 전용 지도 제안을 위한 별도 인터페이스; 미확인 관계 표시 |
| `contracts.py: BASE, EDITABLE, validate` | 고정 허용 경로, 제한된 카드 및 검수 ID | 기존 계약은 v1 호환으로 유지; 새 계획은 별도 버전의 **제안 스키마** |
| `controller.py: _prepare_batch, _check_batch, _commit_batch, resume` | 실행 의도/영수증, 단일 상태 변경, 충돌 거부 | 계획 검토 및 합성 스케줄 표를 별도 상태로 관리; 기존 실행 루프 우회 금지 |
| `approval_gate.py: authorize_action, action_binding` | 실패 시 차단, 정확한 기존 합성 호출 승인 | 계획에 대한 사용자 동의와 실제 호출 승인을 명확히 분리 |
| `workspace.py: observation_hash, worktree, changes` | 고정 합성 트리, 분리된 복사본, 변경 범위 점검 | 현재 실행 경계 유지; 실제 프로젝트 적용은 격리 검증 이후 별도 설계 |
| `verifier.py: run, validate_receipt` | 고정된 합성 검수와 스냅샷 기반 증거 | 검증 조건 ID와 미검증 항목 분리, 고정 검수 외 명령 자동 실행 금지 |
| `quality.py, store.py` | 증거 기반 참고 벌점, 단일 SQLite 작성자 | 계획 상태/검토 이력의 참고 지표만 저장; 벌점은 권한이나 검증 결과를 바꾸지 않음 |

## 3. 제안 흐름

```text
사용자 목표 + 명시적으로 선택한 로컬 읽기 범위
                 |
                 v
Context Retrieval 읽기 전용 지도 -----> UNKNOWN / 미확인 / 범위 밖
                 |
                 v
동적 카드 계획 (제안) ----> 독립 계약 검사
                 |
              사용자 검토
           /               \
        보류/거부        승인된 계획 기록
                              |
                    합성 스케줄 시뮬레이션
                              |
                    고정된 합성 독립 검수
                              |
                   계획·검수 증거 및 미확인 항목
```

실제 프로젝트 계획에는 `PREVIEW_ONLY` 표시가 붙고, 계획 승인만으로 소스 변경이나
검증 명령 실행이 허용되지 않는다. 현재 합성 전용 기능만 기존 `VERIFIED`까지 갈 수 있다.

### 3.1 지도 기반 범위

- 입력은 사용자가 선택한 프로젝트의 읽기 전용 자료 또는 고정 스냅샷이다.
  에이전트는 위치를 임의 지정하거나 범위를 확대할 수 없다.
- 각 노드는 경로 별칭, 내용 해시, 확인한 유형 및 근거 위치를 기록한다.
  의존성은 관찰된 증거가 있을 때만 표현한다. 실행 중 생기는 호출, 생성 파일,
  외부 의존성 및 분석할 수 없는 형식은 `UNKNOWN` 또는 `UNCONFIRMED`로 남긴다.
- 관련 파일이나 테스트 위치를 찾지 못한 부분은 없다고 단정하지 않는다.
  범위 밖 파일은 탐색하지 않는다. 지도와 요약은 권한이 아니며 원문은 비신뢰 데이터다.
- 실제 프로젝트에 대한 지도는 계획 작성용 자료에 한정하며, 작업 실행 도구와 연결하지 않는다.

### 3.2 작업 카드 제안

계획 생성 모델 또는 결정론적 모의 계획기가 목표를 여러 카드로 **제안**한다.
검토 가능한 크기와 이유, 소스 근거, 선행 조건, 검수 기준을 함께 표시한다.
실제 경로나 실행 명령을 모델의 자유 생성 결과대로 신뢰하지 않는다.

제안 카드가 누락·중복·의존성 순환·승인 범위 밖 항목·불명확한 검수 조건을 포함하면
승인할 수 없는 상태로 표시한다. 계획을 수정하면 기존 동의를 재사용하지 않는다.
계획에 대한 동의는 계획을 검토했다는 기록이며 실제 변경과 검증 실행의 권한이 아니다.

### 3.3 병렬 계획 시뮬레이션

카드의 선행 조건과 경로별 충돌 여부를 계획표에 표시한다.

- 선행 카드의 검증 근거가 없는 경우 현재 카드는 대기한다.
- 쓰기 범위가 겹치면 병렬 후보가 아닌 순차 후보로 제시한다.
- 쓰기 범위가 달라도 읽기/쓰기 영향, 공용 설정, 테스트 및 생성물 의존성이
  불명확하면 충돌 없음으로 간주하지 않는다. `UNKNOWN`은 사람이 검토할 때까지 보류한다.
- 기존 v0.1 합성 워커 범위 밖의 카드, 실제 코드 실행, 임의 셸 실행은 거부한다.
  모의 스케줄 표는 실행 의도·영수증 대신 쓰지 않는다.

이 단계의 합격선은 서로 충돌하지 않는 작은 합성 카드 사례에서만
순차/병렬 후보가 정확히 표시되고, 실제 작업 구동 없이 그 결과를 설명할 수 있는 것이다.

### 3.4 병합 및 독립 검증

기존 합성 실행은 현재의 불변 스냅샷, 고정 검수 ID 및 실제 러너 영수증을 사용한다.
향후 실제 프로젝트에 대해서는 카드가 제안한 검수 조건을 먼저 사용자가 검토하며,
영향받는 테스트의 검증 실행 및 결과 수집 방식은 별도로 신뢰 경계 검토가 필요하다.
현재 문서에서는 임의 `verify_cmd`를 실행 가능한 문자열로 받지 않는다.

검수 실패는 실패 카드와 의존 카드의 재검토 대상으로 표시한다. 전체를 성공으로
간주하거나 실제 작업을 자동 반복하지 않는다. 같은 스냅샷·계약에 묶인 실행 증거가
없으면 `VERIFIED`가 아니다. 예산 소진, 미해결 충돌 또는 불완전 증거는 보류·차단하며,
기존 고정 합성 재시도 상한을 완화하지 않는다.

## 4. 제안 데이터 스키마 (실행 권한 없음)

기존 `TaskSpec` / `allow_files` / `requires` / `verify_cmd=fixture-ready`
스키마는 변경하지 않는다. 새 `planning-preview/v1`은 별도의 계획 제안 스키마이며
기존 실행 계약으로 자동 형변환하지 않는다. 모드 `PREVIEW_ONLY`는 실행 권한이
없음을 뜻하며 검토 상태 `PROPOSED / DEFERRED / REJECTED / REVIEWED`와 별개다.
`REVIEWED`도 실행 승인을 의미하지 않는다.

| 레코드 | 필드 |
|---|---|
| ProjectObservation | schema_version, project_alias, observation_id, snapshot_sha256, approved_read_scope[], coverage_status, unknowns[] |
| ProposedPlan | schema_version, mode, plan_id, revision, goal, observation_id, cards[], status, review_reason, execution_authority=false |
| ProposedCard | card_id, goal, read_scope[], write_scope[], depends_on[], verification_conditions[] (고정 조건 ID 또는 사람이 검토할 조건 설명), evidence_refs[], unknowns[], estimated_budget |
| VerificationCondition | condition_id, description, expected_result, evidence_required, review_status; 실행 가능한 셸 문자열이 아님 |
| PlanReview | plan_id, revision, plan_digest, reviewer, decision, reason; 실행 승인과 별도 |
| SchedulePreview | plan_id, cards[{card_id,state,conflicts[],unresolved_dependencies[]}], recommendation, execution_authority=false |
| EvidenceReference | observation_id, snapshot_sha256, source_or_receipt_id, kind, validation_status |

정규화·해시·버전은 제안의 일관성을 확인하는 수단이며 서명이나 신뢰 인증은 아니다.
모든 제안/검토 상태는 나중에 필요할 때 제어기만 SQLite에 쓴다. 우선 순수 합성
레코드로 검증하므로 이번 초안에는 테이블 DDL이나 DB 마이그레이션을 넣지 않는다.

초기 계획 전용 합성 실험의 제안 한도는 카드 1–8장, 카드별 문맥 8,000 UTF-8
직렬화 바이트 이하, 명시된 호출 및 시간 상한이다. 더 넓은 새 자원 한도를 부여하지
않는다. 사용자가 먼저 읽기 자료와 최대 범위를 정한다. 계획 생성기는 승인 범위 밖
자료를 열거나 프로젝트 파일을 수정하지 않으며 초과/불완전 입력은 보류한다.
검수 조건은 검토할 설명을 포함하더라도 실행 가능한 명령이 아니다.

예시 (완전한 ProposedPlan 형식, 가상 합성 문서 계획, 별도 ProjectObservation 및
EvidenceReference 레코드는 설명상 생략):

```json
{
  "schema_version": "planning-preview/v1",
  "mode": "PREVIEW_ONLY",
  "plan_id": "doc-demo",
  "revision": 1,
  "observation_id": "obs-demo-1",
  "goal": "합성 설정 설명과 도움말의 표현을 일치시키기",
  "execution_authority": false,
  "status": "PROPOSED",
  "review_reason": "사용자 검토 대기",
  "cards": [
    {
      "card_id": "docs",
      "goal": "합성 설정 문장 비교 계획 제안",
      "read_scope": ["docs/settings.txt"],
      "write_scope": ["docs/settings.txt"],
      "depends_on": [],
      "verification_conditions": [{
        "condition_id": "fixture-text-consistency",
        "description": "합성 설정 문장의 일치 여부",
        "expected_result": "문장이 일치함",
        "evidence_required": "고정 합성 검수 증거",
        "review_status": "UNCONFIRMED"
      }],
      "evidence_refs": ["src-demo-1"],
      "unknowns": [],
      "estimated_budget": {"max_bytes": 8000, "max_calls": 2, "max_seconds": 30}
    },
    {
      "card_id": "help",
      "goal": "합성 도움말 문장 비교 계획 제안",
      "read_scope": ["docs/help.txt", "docs/settings.txt"],
      "write_scope": ["docs/help.txt"],
      "depends_on": ["docs"],
      "verification_conditions": [{
        "condition_id": "fixture-text-consistency",
        "description": "합성 도움말 문장의 일치 여부",
        "expected_result": "문장이 일치함",
        "evidence_required": "고정 합성 검수 증거",
        "review_status": "UNCONFIRMED"
      }],
      "evidence_refs": ["src-demo-2"],
      "unknowns": ["실제 프로젝트 테스트는 미확인"],
      "estimated_budget": {"max_bytes": 8000, "max_calls": 2, "max_seconds": 30}
    }
  ]
}
```

위 예시는 계획 자료일 뿐 현재 v0.1에서 실행할 수 있는 카드가 아니다.

## 5. 예상 변경 파일 및 단계

| 단계 | 파일 | 변경 제안 |
|---|---|---|
| 1. 계획 전용 | `ownerchef/cake.py`, 새 `ownerchef/planning.py` | 승인 범위의 읽기 전용 자료와 합성 지도, 카드 제안 검증 |
| 1. 계약 전용 | `ownerchef/contracts.py` | 기존 v1을 유지하고 `planning-preview/v1` 검증만 분리 |
| 1. 출력 | `ownerchef/controller.py`, `ownerchef/__main__.py` | 실행 없는 계획/검토 출력, 작업 상태와 분리 |
| 2. 검토 | `ownerchef/approval_gate.py`, `ownerchef/store.py` | 계획 동의 이력 및 단일 작성자 제약, 실제 실행 권한 없음 |
| 2. 합성 검증 | `ownerchef/workspace.py`, `ownerchef/verifier.py`, `ownerchef/quality.py` | 기존 합성 범위에서 충돌·스냅샷·검수 증거 확인; 기존 실행 규칙 유지 |
| 3. 문서 | `README.md`, `README.ko.md` | 계획 미리보기와 실제 실행 미지원 구분 |

실제 프로젝트 수정·테스트 실행 지원은 위 단계의 일부가 아니며, 명시적 별도 승인·OS
격리 검증·고정된 실행 단위 검토가 선행되어야 한다.

## 6. 예상 테스트 목록

- 기존 전체 단위 테스트 유지(초안 당시 147개), 계획 생성 자체가 워커 실행/파일 수정으로 이어지지 않음.
- 사용자 승인된 읽기 자료만 사용. 카드 수, 카드별 직렬화 바이트, 호출 및 시간 상한 초과 시 계획을 보류.
- 스냅샷 일치 확인, 관찰 근거 없는 의존성은 UNKNOWN, 범위 밖/미지원 자료 제외.
- 유효한 합성 계획과 필수 필드 누락·중복 카드·순환·미검증 조건을 구분.
- 동일한 쓰기 범위 또는 미확인 충돌을 순차 후보/보류로 표시.
- 확인된 비충돌 합성 계획은 병렬 후보로 표시하되 실제 실행 권한 없음.
- 계획 재작성·스냅샷 변경 시 이전 계획 동의 재사용 금지.
- 승인 누락 또는 불완전한 실행 증거가 있는 경우 VERIFIED 금지.
- 기존 합성 검수 실패는 관련 카드·의존 카드에 미해결 근거를 남기고 상한 준수.
- 새 제안 스키마가 기존 실행 명세로 자동 변경되지 않음.
- 외부 경로·임의 명령·네트워크 작업·실제 코드 실행이 계획을 통해 활성화되지 않음.
- 단일 작성자·ResourceWarning 0건·기존 체크포인트 재개/승인/검수 회귀 확인.

## 7. 완료 정의 및 다음 단계

먼저 계획 제안의 정확도와 보류 판정률을 기존 고정 카드 계획과 비교한다.
계획 생성, 사용자의 판단, 실제 실행, 결과 검증을 사건별로 구분해 보고한다.
이번 문서의 완료는 설계 초안 작성이며 새 런타임 구현이나 실제 프로젝트 지원 완료가 아니다.


## Task Planner: 읽기 전용 첫 단계 구현 (후속 합성 단계)

`ownerchef/planning.py: build_plan_preview`는 호출자가 작성한 제한된 합성 카드
제안을 기존 Context Retrieval 고정 트리 및 검증한 그래프와 대조한다. 출력은 PREVIEW_ONLY이며
경로 범위, 선행 카드, 고정 검수 조건, 중복/순환, 바이트·호출·시간 제한을 검증한다.
충돌 또는 미확인 부분은 DEFERRED로 표시한다. 자동으로 새로운 작업을 만들거나
실행 순서를 배정하지 않는다. `approval_gate.review_plan_preview`는 동일한 입력을
검사하여 REVIEW_REQUIRED 또는 DENY만 반환하며 실제 실행 승인, 토큰 소비,
컨트롤러 및 워커 시작은 연결하지 않는다. 실제 임의 프로젝트 적용은 미지원이다.
