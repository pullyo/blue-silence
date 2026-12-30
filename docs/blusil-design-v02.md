# blue-silence v0.2 재설계 초안 — 교차 검증 기반

> 현재 공개 명칭은 [구성요소 명칭표](component-names.md)를 따릅니다. 아래 기록의 날짜, 당시 구현 범위 및 내부 코드·스키마 이름은 유지합니다.

작성: 2026-12-22 KST
상태: **제안·검토용. 구현 및 배포 미승인.**
근거: [독립 리뷰](review-2026-12-22.md), [이전 동적 계획 설계](dynamic-planning.md),
[Context Retrieval](cake-architecture.md), [Verified Memory](kimchi-master.md),
[로컬 모델 실험](local-advisor-pilot.md).

## 1. 재설계의 판단

blue-silence의 목적은 모델의 능력을 높이는 것과 작업의 통제 책임을 섞지 않는 것이다.
모델은 판단 후보를 만들고, 제어기는 승인된 범위에서 무엇이 검증되었는지 관리한다.
검증 결과는 모델의 말이나 점수가 아니라 독립적인 증거로 결정한다.

현재 로컬 macOS Python 3.11.18/3.14.9에서 각각 147개가 통과했고,
Ruff도 통과했지만 새로운 합성 교차 검증에서 중단 지연이 확인됐다.
첫 배치 후 2카드에서 멈춰야 하는 작업이 3카드 이후 PAUSED가 됐다.
기존 공개 GitHub CI는 네 환경 모두 실패했으며 수정분은 아직 원격 검증되지 않았다.
Context Retrieval는 선택적 합성 카드 연동, Advisor는 실행권한 없는 연구, Verified Memory와 동적 계획은 설계 단계다.

**결론: 기능 확장보다 제어의 신뢰성과 증거의 정확성을 먼저 고친다.**
이번 문서는 스냅샷에 대한 읽기 전용 계획 미리보기와 고정 합성 테스트만 대상으로 한다.
실제 프로젝트 수정, 임의 명령 실행, 외부 네트워크 도구 연결, 실제 작업을 무인 수행하는
실행기는 포함하지 않는다. 기존 Git worktree는 OS 샌드박스가 아니며
`os_sandbox_verified: false`, `execution_authority: false` 경계를 유지한다.

## 2. 전체 구조

```text
사용자 목표·명시적 승인 범위
        |
        v
[Steering: 중단/입력 제어]  ---> 안전한 중단 상태·재검토
        |
        v
[Context Retrieval: 허용 자료 내 원문·관계 확인] ---> UNKNOWN / 불완전
        |
        v
[Advisor: 모델의 판단 후보]  <--- [Verified Memory: 승인된 읽기 전용 참고]
        |
        v
[Planning Preview: 카드·의존성·검수 조건 제안]
        |
        v
[사용자 검토 + 별도 계약 검사]
        |
        v
[고정 합성 스케줄 시뮬레이션]
        |
        v
[기존 독립 검수·증거 기록] ---> [참고 품질 벌점·기억 후보]
```

그림은 책임의 관계를 나타낸다. 모듈 사이에 자동 실행 권한 전달이 발생한다는 뜻이 아니다.
실제 모델 연결은 연구용 읽기 전용 분류까지만 허용하며 출력은 검토용 자료다.
실제 프로젝트에 대해서는 사용자가 지정한 읽기 자료의 계획 미리보기까지만 제안한다.

| 계층 | 책임 | 금지하거나 분리할 책임 |
|---|---|---|
| Steering | 사용자 입력 및 중단 상태 | 실행 허용 또는 계약 수정 |
| Context Retrieval | 출처·스냅샷 기반 탐색 | 임의 파일 열기, 실행 권한 생성 |
| Advisor | 판단 후보·불확실성 | 도구 호출, 자동 승격 |
| Planning | 검토 가능한 카드·스케줄 표 | 실제 작업 배정 권한, 셸 문자열 실행 |
| Controller/Store | 상태의 단일 작성자와 증거 기록 | 검수 기준 완화 |
| Verifier/Quality | 독립 검수 및 참고 점수 | 모델 출력만으로 완료, 점수 기반 권한 변경 |
| Verified Memory | 검토·재검증된 참고 자료 | 자동 시스템 정책 작성, 자동 기억 승격 |

## 3. P1: Steering 중단 경계 재설계

### 문제와 목표

검토에서 확인한 문제는 일반 입력과 중단 요청이 같은 대기열에 있을 때 배치 경계에서
일반 입력 하나만 소비하면 다음 카드로 진행할 수 있다는 점이다. 단일 입력 소유자는
유지하되 일반 명령 FIFO와 중단 상태의 의미를 분리한다.

- 일반 명령은 순서 보존. 사용자 중단 요청은 승인된 기존 합성 동작의 배치 경계에서
  안전하게 감지한다. 중단이 확인된 뒤 새 카드는 시작하면 안 된다.
- 아직 처리하지 못한 입력이 남아 있거나 관측이 불완전하면 새 배치를 시작하지 않고
  검토 상태로 둔다. 입력을 버린 뒤 계속하는 방식은 금지한다.
- 이미 시작된 합성 작업의 영수증을 임의 삭제하거나 성공으로 바꾸지 않는다.
  실행 종료 여부가 불명확하면 기존 BLOCKED 규칙을 유지한다.
- 자유형 입력은 모델의 도구 호출로 변환하지 않는다. 현재 정해진 모의 의도 외에는
  사용자 검토가 필요하며, 재개는 명시적 의사에 따라 기존 범위 안에서만 한다.
- UI의 화면 갱신과 입력·상태 관측은 별도 책임으로 유지한다. 단일 SQLite 작성자는 그대로다.

### 스키마 후보 (제어 기록만)

| 레코드 | 필드 |
|---|---|
| OperatorInput | job_id, input_seq, kind, received_at, observed_at, source |
| PauseRecord | job_id, observation_id, input_seq, boundary_id, status, reason_code |
| ResumeReview | job_id, pause_record_id, decision, review_at, contract_hash |

상태 값: `RUNNING`, `PAUSE_REQUESTED`, `PAUSED`, `BLOCKED`.
아직 실제 상태 전이 코드를 변경하지 않으며, 이 필드들은 차후 합성 구현에서 검토할 후보이다.
사용자 입력 수신 사실과 실제 중단, 명시적 재개는 각각 구분해 표시한다.

### 합격선

1. 기존의 2카드 → 3카드 지연 재현에서 정확히 2카드 경계에서 멈춘다.
2. 일반 명령은 유실·중복되지 않고 FIFO를 유지한다. 입력 한도/채널 오류 시 계속하지 않는다.
3. 부분 Unicode 입력, EOF, 좁은 터미널, 대기 중 입력, 명시적 재개의 회귀 테스트.
4. 모든 PTY 관측에는 제한 시간을 적용한다. 실패 로그는 단계와 실제 관측을 표시한다.
5. 애니메이션은 일정 시간에 고정된 프레임 수를 가정하지 않고 실제 12개 프레임과
   입력 수락 상태를 판정한다. 시간이 초과되어도 테스트를 숨기거나 통과 처리하지 않는다.

## 4. P2: Context Retrieval의 계측 및 근거 재설계

기존 Context Retrieval는 고정 합성 카드의 첫 허용 파일을 그래프에서 찾아 원문 첫 줄을 가져온다.
그래프 전체를 모델에 전달하지 않으며 적응형 실제 코드 탐색이나 토큰 절감이
입증된 것은 아니다. 현행 코드는 탐색 상한과 팩 상한을 별도 적용한다.

### 구분해야 할 비용

- `exploration_bytes`: 실제 로컬 조회 결과의 직렬화 바이트.
- `delivered_context_bytes`: 기존 ContextPacker를 통해 전달된 직렬화 바이트.
- `combined_units`: 두 단계의 유한 자원 사용을 비교하는 제어용 바이트 합계.
  중복 자료가 각 단계를 통과하면 각 단계 사용량으로 계산한다.
- `model_input_tokens`, `model_output_tokens`, `billed_cost`: 실제 모델 계측값을
  얻은 경우에만 채운다. 합성 모드에서는 null 또는 '미측정'이다.
- 로컬 조회가 실제 모델 입력 토큰이라는 뜻이 아니다. 캐시 사용량도 조회 절감과
  모델에 전달된 논리량을 분리한다.

### 근거 레코드 후보

`CakeObservation`: version, snapshot_sha256, card_id, source_ref,
expected_queries, observed_queries, exploration_bytes, delivered_context_bytes,
combined_units, coverage_status, verification_status, execution_authority=false.

고정된 예상 수치(현재 queries=2)와 실제 세션 관측값을 별개 필드로 표시한다.
관측 누락, 범위/스냅샷 불일치, 계산 근거 불완전 시 `UNCONFIRMED`다.
이는 원문 관측 증거를 나타내는 레코드이며 기존 독립 검수 영수증이나 승인이 아니다.

### 정책 후보 및 테스트

처음에는 합성 한 호출의 기존 8,000 직렬화 바이트 상한, 최대 6회 조회 및 3회 발췌,
카드별 기존 누적 예산을 유지한다. 공통 한도는 별도 유한 상한으로 명시·검토하고
기존 호출 상한을 완화하지 않는다. 새 실제 모델 비용 최적화 주장은 허용하지 않는다.
고정 1파일, 다중 허용 파일, 빈 파일, 관측값 누락, 예상/관측 불일치, 상한 도달,
비허용 경로·오래된 스냅샷을 각각 테스트한다.

## 5. P2: 동적 계획 스키마 정합성

기존 v0.1 실행 계약은 그대로 유지한다. 새 계획 인터페이스의 이름을
`planning-preview/v1`로 통일한다. 이 스키마는 **제안·검토 전용**이며 현행 실행
TaskSpec으로 자동 변환되지 않는다. 모드 `PREVIEW_ONLY`와 검토 상태
`PROPOSED / DEFERRED / REJECTED / REVIEWED`를 구별한다.

| 레코드 | 필수 필드 |
|---|---|
| ProjectObservation | schema_version, project_alias, observation_id, snapshot_sha256, approved_read_scope[], coverage_status, unknowns[] |
| ProposedPlan | schema_version, mode, plan_id, revision, goal, observation_id, cards[], status, review_reason, execution_authority |
| ProposedCard | card_id, goal, read_scope[], write_scope[], depends_on[], verification_conditions[], evidence_refs[], unknowns[], estimated_budget |
| VerificationCondition | condition_id, description, expected_result, evidence_required, review_status |
| PlanReview | plan_id, revision, plan_digest, reviewer, decision, reason |
| SchedulePreview | plan_id, cards[], unresolved_dependencies[], conflicts[], recommendation, execution_authority |

경로는 승인된 읽기 자료 내 상대 별칭이며 쓰기 범위는 **제안**이다.
검수 조건은 고정된 합성 조건이나 검토할 설명만 표현하며 임의 셸 명령을 받지 않는다.
실제 작업에 대한 실행 허가와 사용자 계획 검토는 서로 다른 사건이다.
도구 실행, 네트워크 작업, 사용자 범위 밖 요소는 제안만으로 활성화되지 않는다.

### 완전한 예시

가상의 합성 문서 계획, 미실행 상태. 예시 해시는 설명용 값이다.

```json
{
  "schema_version": "planning-preview/v1",
  "mode": "PREVIEW_ONLY",
  "plan_id": "doc-demo",
  "revision": 1,
  "goal": "합성 설정 설명의 표현 일치 여부 검토",
  "observation_id": "obs-demo-1",
  "status": "PROPOSED",
  "review_reason": "사용자 검토 대기",
  "execution_authority": false,
  "cards": [{
    "card_id": "docs",
    "goal": "설정 설명을 비교할 계획 제안",
    "read_scope": ["docs/settings.txt"],
    "write_scope": ["docs/settings.txt"],
    "depends_on": [],
    "verification_conditions": [{
      "condition_id": "fixture-text-consistency",
      "description": "합성 문장의 일치 여부",
      "expected_result": "문장이 일치함",
      "evidence_required": "고정 합성 검수 증거",
      "review_status": "UNCONFIRMED"
    }],
    "evidence_refs": ["src-demo-1"],
    "unknowns": ["실제 프로젝트 테스트 미확인"],
    "estimated_budget": {"max_bytes": 8000, "max_calls": 2, "max_seconds": 30}
  }]
}
```

초기 계획 시뮬레이션의 제안 한도: 1–8개 카드, 카드별 8KB 이하 입력 묶음,
명시된 호출·시간 상한. 읽을 자료와 최대 범위는 사용자가 먼저 지정한다.
미확인 동적 의존성 및 공유 설정은 `UNKNOWN`으로 유지한다.
쓰기 범위가 겹치면 순차 후보, 불명확하면 보류 후보로 계획표에 표시한다.
실제 병렬 실행이나 병합 명령으로 변환하지 않는다.

합격선: 누락 필드, 중복/순환 의존성, 범위 불일치, 불명확한 검수 조건 및
계획 수정 후 이전 검토 재사용을 거부한다. 모의 입력에서 스케줄 표의
순차/병렬/보류 분류를 비교하고, 계획 생성·검토 시 워커 실행이 0인 것을 확인한다.

## 6. Verified Memory와 Advisor: 검토된 조언만

### 기억

기억의 상태는 사용자 검토 결정과 버전에 연결되어야 한다.
`MemoryReview`: memory_id, version, scope_digest, decision, review_id,
approved_at, revoked_at, expires_at, evidence_refs, rationale.
승인되지 않았거나 철회·만료·범위 변경된 기억은 회수하지 않고 재확인 상태로 둔다.
동일한 기억을 다시 읽거나 같은 작업으로 재시도한 것은 신규 성공이 아니다.
서로 다른 검증된 합성 과제에서 다시 사용하고 검증된 경우만 참고 신뢰도를
평가하며, 자동 정책 변경이나 권한 부여에는 연결하지 않는다.

테스트: 미승인/철회/구버전 제외, 만료·범위 변경, 중복 재사용 무집계,
실패 연결의 재확인 전환, 2KB 회수량 상한 및 기존 8KB 문맥 상한.
승격은 사용자 검토가 필요하며 증거가 부족하면 보류한다.

### 모델 판단

Qwen 4B 실제 연구: 24문장 중 21개 정답(87.5%), 고정 인식기 12개(50%).
그러나 보류 요구 7개 중 3개를 잘못 판단했다. 모델 제안을 자동 실행에 사용하는 것은
아직 검증되지 않았다. 모델 결과는 `review_required: true`로 유지하며,
자유 문장을 실행기로 전달하지 않는다. 향후 실험은 새로운 합성 홀드아웃에서
정확도, 보류 오판율, 바이트/토큰, 지연을 분리하여 평가한다.

## 7. 단계별 구현 순서 (승인 이후)

| 단계 | 범위 | 변경 후보 | 통과 기준 |
|---|---|---|---|
| 0 | 중단 경합 수정 | steering.py, console.py, controller.py, tests/test_steering.py | 재현 2카드/3카드 문제 해소, FIFO 증거, 기존 테스트 전부 |
| 1 | Context Retrieval 계측 | cake.py, worker.py, controller.py, tests/test_cake_integration.py | 관측/기대 분리, 공통 예산 검토, 범위·승인·고정 검수 유지 |
| 2 | 문서 정합성 | docs/cake-architecture.md, docs/kimchi-master.md, README 양국어 | 역사적 기록·현재 구현·연구·설계 분리 |
| 3 | 교차 검증 | tests/test_logo.py, 기존 테스트, CI | 로컬 3.11·3.14 통과, 원격 Ubuntu/macOS 각 버전 실제 검증 |
| 4 | 계획 미리보기 연구 | 별도 planning 제안 모듈과 합성 테스트 | 실행 0, 승인 없는 자료/불명확 조건 제외, 스키마 정합성 |
| 5 | 기억 검토 연구 | 별도 합성 기억 스키마/테스트 | 미승인·철회 제외, 증거·상한·버전 확인 |

각 단계 검증 후 다음 단계로 진행한다. 실패나 누락을 숨기거나 테스트 기준을
약화하지 않는다. GitHub CI는 리뷰한 수정본을 사용자가 공개 푸시하도록 승인한 이후
실제로 확인한다. 실패/취소/대기/성공을 각각 구분한다.

기존 구현이 작동하는 범위는 고정 합성이며 실제 프로젝트 변경·테스트 실행 또는
실제 모델에 도구 권한을 부여하는 구현은 별도 검증 및 승인 과제로 남긴다.
이 문서는 기존 코드, 테스트, 실행 계약, 라이선스 원문을 변경하지 않는다.
