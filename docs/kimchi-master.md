# Verified Memory — 검증 기반 기억 생명주기

> 현재 공개 명칭은 [구성요소 명칭표](component-names.md)를 따릅니다. 아래 기록의 날짜, 당시 구현 범위 및 내부 코드·스키마 이름은 유지합니다.

상태: 2026-12-25 KST · 고정 합성 제어기와 SQLite 연결 (실제 모델·프로젝트 경로는 미연결)
최초 설계 기준(역사적): 로컬 Context Retrieval 포함 당시 126개 테스트가 통과한 합성 전용 Blue Silence v0.1.
초기 설계 당시 Verified Memory는 미구현이었으며, 이 수치는 현재 테스트 총수나 CI 상태가 아니다.

## 1. 목적과 차별성

기록은 과거의 근거이지 그 자체로 교훈이 아니다. 모든 관찰 가능한 작업 이벤트를
정확히 기록하고, 미래 작업에 실제로 도움이 되는 기억만 제한적으로 제공한다.
반복 성공은 관련성의 근거가 될 수 있지만, 기억 때문에 성공했다는 인과관계의
증명이 아니다. 신뢰도 승격은 별도의 규칙에 따라 검증하며, 평가되지 않은 가설은
현재 작업의 자동 지시나 권한으로 변환하지 않는다.

```text
  실제 이벤트·영수증·검수 (사실 기록)
                  │
        후보 생성 (중요도 판단은 여기서)
                  │
     검증 근거 / 재사용 가치 / 충돌 여부
         ┌────────┼────────┐
        KEEP     DEFER     DROP
         │         │         └─ 폐기 결정 이력
     제한된 조언 회수  재확인 대기
         │
     다음 합성 작업에서 실제 사용 영수증
         │
     독립 검수와 범위 일치 검증
         │
   검증·승격된 조언 ← 반복 검증 / 실패 시 신뢰도 하락
         │
   변경/만료 → 재확인 필요 → 철회 또는 새 버전 심사
```

Verified Memory는 메모리 관리 및 검증된 참고 정보 제공 계층이다.
기존 제어기가 유일한 상태 작성자이며, 작업 실행·승인·검수 구조는 그대로 둔다.
기억이 승격되어도 시스템 정책, 계약, allow_files/forbid_files, 승인, 테스트 판정,
실행 권한을 변경하지 않는다. 모델 출력은 제안뿐이고 외부 시스템 실행 권한은 없다.

## 2. 기존 모듈 재사용 (실제 파일 확인)

| 코드 | 확인된 역할 | 제안 |
|---|---|---|
| ownerchef/store.py: SCHEMA, connect(), locked(), state_root() | 단일 SQLite 작성자, jobs/attempts/checks/snapshots | 같은 DB의 추가 모듈 테이블; 별도 DB 서버 없음 |
| ownerchef/controller.py: _prepare_batch(), _commit_batch() | 실행 의도 선기록 및 결과·상태·사실 원자적 반영 | 실제 시도 결과를 기존 레코드로 연결 |
| ownerchef/orchestration.py: fact(), edge(), execution_traces | 콘텐츠 해시 사실·진행 그래프·고정 사유 요약 | 후보 증거의 참조; 자유 텍스트 기억과 혼합하지 않음 |
| ownerchef/controller.py: verify() | 고정 스냅샷 검수 영수증을 checks와 jobs에 기록 | 성공/실패 증거 및 승격 평가 접점 |
| ownerchef/verifier.py: validate_receipt(), validate_action_bindings() | 독립 검수 영수증 및 실행 승인 검증 | 후보 생성, 승격과 재사용 직전 근거 확인 |
| ownerchef/context_filter.py: filter_output(), store.py: context_entries/context_refs | 큰 결과 보관과 참조 pin | 원문 중복 저장 금지, 필요한 근거만 참조 |
| ownerchef/worker.py: ContextPacker.pack() | 직렬화 8,000B/누적 호출 한도 | 승격된 참고 정보도 해당 한도 안에서만 주입 |
| ownerchef/resume_block.py: build_resume_block() | 2,048B 이하 상태 책갈피 | 기억 전체가 아니라 관련 ID·재확인 사유만 선택적 표시 가능 |
| ownerchef/cake.py | 합성 경로·원문 근거 조회 | 기억 범위 해시 불일치의 재확인 접점 후보. 새로운 실제 파일 읽기 권한 아님 |

## 3. 4단계 생명주기

### 1단계. Evidence Capture: 사실 기록

목표/계약 해시, 카드/시도 ID, 관찰 해시, 실행 의도와 멱등 키, 실제 결과, 예산
사용량, 상태 변경, 독립 검수 영수증, 알려진 오류와 미확인 구간을 구조화해 남긴다.
모델의 중요도 판단을 이 단계에 개입시키지 않는다. 성공과 실패 모두 기록한다.

기존 attempts, checks, snapshots 및 execution_traces를 원본 근거로 사용한다.
새 journal에는 원본의 참조와 당시 계약 버전 및 이벤트 유형을 넣어 중복을 줄인다.
조회되지 않은 결과, 읽을 수 없는 로그, 중단된 실행은 UNKNOWN/NO_RECEIPT 등으로
명시한다. 없거나 불완전한 결과를 0, 성공, 완료 등으로 꾸미지 않는다.

기록은 모든 **관찰된 사건과 기록 공백**을 포괄하되 원문 전체를 무제한으로
복제한다는 뜻은 아니다. 원래 기록된 에이전트 지시·로그·문서의 제어문자는 데이터
표시 규칙으로 처리한다. 보관함의 비식별·바이트 상한 및 기존 참조 보존 원칙을 유지한다.
자격 증명, 개인 정보, 외부 파일, 임의 사용자 설정을 추가로 읽거나 기록하지 않는다.

제어기가 기존 실행 의도 기록, 영수증 반영, 검수 결과 반영과 같은 트랜잭션 안에서
이벤트를 연결한다. 실패·롤백 시 모순되는 별도 성공 이벤트를 남기지 않는다.
이미 기록된 동일 source_ref/event_type은 멱등하게 재사용한다.
이 단계는 향후 정책, 기억 또는 실행 기능을 자동으로 변경하지 않는다.

### 2단계. Candidate Review: 후보 심사

합성 v0.1은 신뢰된 고정 후보 종류(예: 관찰 해시 불일치로 과거 스냅샷 증거를
재사용하면 안 된다는 참고 사실)만 다룬다. 자유 문장으로 등록된 명령, 코드,
권한 지시를 실행 가능한 규칙으로 해석하지 않는다. 실제 모델/외부 API 호출 없음.

세 기준의 처리:
1. **검증 증거**: 정규 계약, 시도 영수증, 독립 검수의 연결을 확인한다.
   exit_code=0만으로는 부족하다. 스냅샷과 check receipt의 바인딩이 유효해야 한다.
   실패 기록 자체는 가치 있는 사실일 수 있으나 별도의 재현/검증 없이 장기 조언으로
   승격하지 않는다.
2. **재사용 가치**: 후보가 적용될 합성 fixture 종류, 적용 조건, 예상되는 판단 가치,
   구체적인 반례 또는 만료 조건을 기록한다. 일회성 목표나 사용자 특정 비밀은 제외한다.
   실제 효과 검증 전에는 재사용 가치가 가설이라는 점을 명시한다.
3. **중복/충돌**: (고정된 claim_key, scope_digest, value_digest)로 동일 내용 식별.
   같은 scope와 claim_key에 다른 value이면 충돌. 자동 병합하거나 최신 내용을
   무조건 우선하지 않는다. 범위가 불명확한 경우도 DEFER.

| 심사 결과 | 상태 | 이유 예시 |
|---|---|---|
| keep | ACTIVE_CANDIDATE | 유효 근거 확인 및 제한된 재사용 범위, 충돌 없음 |
| defer | DEFERRED | 독립 검수가 아직 없거나 적용 범위/충돌이 미해결 |
| drop | DROPPED | 중복, 유효하지 않은 근거, 허용 외 지시 또는 일회성 정보 |

결정마다 코드화된 reason_code + 사람이 읽을 수 있는 한 줄 이유 + 유효 근거 ID +
시간/버전을 남긴다. 배경에서 조용히 단일 장기 기억으로 바꾸지 않는다.
동일한 사실 참조와 후보 내용의 재심사는 상태를 임의로 초기화하지 않는다.
후보의 keep 판정은 자격 심사일 뿐 회수 허가나 자동 승격이 아니다. 실제 회수 전에
사용자가 정확한 memory_id/version/scope_digest의 참고 사용을 승인해야 한다.

### 3단계. Evidence-Gated Promotion: 검증 기반 승격

실제 회수된 기억을 전부 성공으로 계산하지 않는다. 먼저 ReuseReceipt를 기록해
어떤 memory_id/version이 어떤 새 작업의 한정된 참고 정보로 사용되었는지 묶는다.
나중에 그 작업에 독립 검수 결과가 저장되면, 현재 적용 범위와 증거를 확인하고
피드백 이벤트를 반영한다.

초기 합성 규칙 후보:
- 최소 2개의 **서로 다른 검증된 합성 작업**에서 동일 버전 기억을 사용하고
  실제 검수를 통과했을 때 재사용 관찰상 신뢰 점수를 올릴 수 있다.
- 동일 작업의 재시도, 중복 영수증, checkpoint/handoff 열람 자체는 새 성공이 아니다.
- 실패한 검수와 해당 참고 정보의 사용이 연결되어 있으면 즉시 신뢰도를 하향하고
  NEEDS_RECHECK로 보낸다. 단순 동시 발생은 인과관계 증명으로 간주하지 않는다.
- 검수 결과가 누락되거나 기존 범위/버전과 맞지 않으면 성공 횟수에 포함하지 않는다.
- 충분한 독립 사례 또는 별도 비교 실험의 검토 결과가 없으면 MATURE_ADVISORY를
  부여하지 않는다. 숫자 점수는 보조 지표이고 실제 판단 가치의 확률이 아니다.
- MATURE_ADVISORY로의 승격도 별도의 사용자 검토가 필요하다. 승격된 항목을 승인하더라도 지시 우선순위나 허용 권한을 부여하지 않는다.
  장기 규칙이라는 이름은 읽기 전용 조언·가설에 한정한다. 실행 정책 승격은 금지한다.

```text
ACTIVE_CANDIDATE → MATURE_ADVISORY
         │                │
         └──→ NEEDS_RECHECK ←── 실패 또는 적용 조건 변화
                       │
             새 버전 후보 심사 / RETIRED
```

### 4단계. Revalidation and Retirement: 재확인 및 폐기

기억의 scope_digest는 해당 합성 명세/프로필 버전·관련 파일 콘텐츠 해시·고정 검수기
버전·정책 버전으로 구성한다. 넓은 시스템 상태를 추측해 저장하지 않는다.
관련 관찰이 달라졌으면 기존 기억을 바로 회수 대상에서 제외하고 NEEDS_RECHECK로
표시한다. 불변 파일이나 다른 작업의 무관한 변경은 불필요한 재검증을 유발하지 않는다.

유통기한 예: 마지막 실제 사용 후 30일 또는 해당 scope의 새 작업 20회 경과 중 하나.
이는 설계 초기값으로 합성 테스트에서 조정할 수 있다. 전역 자동 폴링은 추가하지 않고
작업 시작/명시적 memory-review 시점에만 제어기가 확인한다. 시계 테스트는 주입된
고정 시간을 사용하고 불일치/누락이면 보수적으로 재확인한다.

재확인이 끝나면 변경된 판정 근거와 함께 새 버전의 후보를 추가하거나 RETIRED로
남긴다. 기존 항목을 조용히 수정·덮어쓰지 않는다. 후보 drop/retire는 논리적 삭제다.
기억이 과거 근거를 참조하고 있는 동안 기존 보관함/영수증을 강제로 삭제하지 않는다.
본문 정리와 삭제는 별도 참조 확인 정책을 통해 제어기만 수행할 수 있다.

## 4. 제안 스키마 (SQLite, 설계용)

원본 작업 레코드는 기존 jobs, attempts, checks, snapshots 및 context_refs를 유지.
아래 명칭은 추가할 경우의 제안이다. 원문과 자유 텍스트를 복제하지 않는다.

| 테이블 | 최소 필드 | 불변식 |
|---|---|---|
| memory_journal | event_id, job_id, card_id?, attempt_seq?, check_seq?, event_type, source_ref, observed_status, observation_hash?, contract_hash, occurred_at | source_ref+event_type 유일; 참조된 원본 사실과 일치 |
| memory_items | memory_id, version, parent_version?, claim_key, value_json, scope_digest, applicability_json, status, last_used_at?, expires_at?, created_at | (id,version) 유일; 최신 활성 버전 하나; 과거 버전 불변 |
| memory_evidence | memory_id, version, event_id, evidence_kind, job_id, snapshot_hash?, check_seq?, outcome | 후보/재사용/재확인의 증거, 복합키 중복 금지 |
| memory_reviews | review_id, memory_id, version, scope_digest, decision, approved_at?, revoked_at?, expires_at?, evidence_refs, rationale | 명시적 사용자 결정; 해당 버전·범위에만 적용, 철회/만료 이후 사용 금지 |
| memory_events | seq, memory_id, version, kind, from_status, to_status, reason_code, reason_summary, reuse_job_id?, reuse_attempt_seq?, evidence_event_id?, at | append-only 심사·회수·피드백·철회 결정 이력 |

신뢰 점수/서로 다른 작업 성공 횟수는 memory_evidence 집합에서 결정론적으로 계산하거나
캐시해도 되지만 캐시 불일치는 무효화한다. 직접 외부 DB 쓰기나 worker 쓰기는 금지.
schema version 및 조회 경로의 구형 DB 호환을 테스트한다. 조회 OSError/SQLite 오류/불완전
근거는 fail-closed. 아무 기억도 넣지 않는 것이 전체 작업을 실패시키는 것보다
불필요한 위험을 줄이는 경우는 기존 경로로 진행하되, 기억 실패 사유는 기록한다.
기록·영수증 무결성이 깨지는 경우는 기존 controller의 fail-closed 원칙을 유지한다.

### 기억 레코드 예시 (합성 데이터, 실행 지시가 아님)

```json
{
  "memory_id": "memo-001",
  "version": 1,
  "claim_key": "fixture.ready-evidence",
  "claim": "이 합성 검사에서 완료 근거는 스냅샷과 일치한 검수 영수증이다.",
  "scope_digest": "<fixture/policy/verifier version digest>",
  "evidence_event_ids": ["event-001"],
  "review": {"decision": "keep", "reason_code": "EVIDENCE_BOUND", "reason_summary": "고정 검사 통과의 근거와 범위를 확인"},
  "status": "ACTIVE_CANDIDATE",
  "recall_approval": null,
  "independent_verified_reuses": 0,
  "failed_reuses": 0,
  "execution_authority": false
}
```

claim_key는 승인된 고정 합성 분류다. 사람이 읽을 수 있는 claim 문구는 인용 자료이며
실행 파일·프롬프트·명령·자동 권한으로 승격하지 않는다.

## 5. 초기 인터페이스 제안 (아래 2단계 구현 범위와 구분)

| 인터페이스 | 입력 및 결과 |
|---|---|
| record_event(db, source_ref, event_type, scope) | 원래 기록 확인 후 이벤트 ID, 멱등; 제어기 트랜잭션 안에서만 |
| propose_candidate(journal_refs, claim_key, applicability) | Candidate; 실행 권한 없는 한정된 합성 제안 |
| review_candidate(db, candidate, current_scope) | ReviewDecision(keep/defer/drop, 사유 코드, 한 줄 이유) |
| recall(db, task_scope, budget_bytes, limit) | RecallPack(선택된 항목의 버전·범위·근거·생략 수). stale/conflict/미승인/철회/만료 조언 제외 |
| record_reuse(db, memory_id, version, job_id, attempt_seq) | 실제 ContextPacker에 전달된 기억과 시도 연결, 같은 연결 중복 금지 |
| evaluate_reuse(db, reuse_ref, check_seq, observed_scope) | 검수 증거에 맞는 성공/실패/미판정 이벤트; 기억이 결과 원인이라고 주장하지 않음 |
| review_freshness(db, current_scope, now, event_count) | 필요한 경우 NEEDS_RECHECK 전환; 시간이 불명확하면 보수적으로 제외 |
| set_review_decision(db, id, expected_version, scope_digest, decision, reason) | 버전·범위에 묶인 사용자 심사/승인/철회 결정; 불일치·금지 권한 요청 거부 |
| export_memory(state, task_scope) | 읽기 전용 JSON/Markdown 보고서. 원문/비밀/로컬 절대 경로 전송하지 않음 |

회수 규칙: 적용 범위 일치 → 증거 유효성 → 상태 → 같은 memory_id/version/scope_digest에
묶인 유효한 사용자 승인 → 현재 카드 관련 태그 및 신뢰 순서. 미승인, 철회, 만료,
이전 버전 또는 범위 불일치는 모두 회수 대상에서 제외하고 사유를 남긴다. 새 버전은
이전 승인 내역을 상속하지 않는다. 빈 결과가 기본이며 승인 없는 자동 회수는 없다. 동일 순위에서는 안정적인 ID 순서. 기본 최대 3항목·2,048 UTF-8
직렬화 바이트를 제안하되, 기존 8,000B/누적 예산 중 작은 값에 맞춘다. 응답이 내용
자체로 별도 명령을 의미하지 않도록 명시한다. 지금 사용 중인 의미적 임베딩 서버나
실제 모델 API를 추가하지 않는다. 제목/태그 및 범위 해시 비교로만 합성 데모를 평가한다.

사람이 읽고 수정하는 방식: DB를 직접 편집하도록 안내하지 않는다. 읽기 전용 CLI
보고서로 판단 근거를 확인하고, 사용자 버전 지정 편집은 명시적 제어기 경유 명령에서
새 버전을 만든 다음 재심사한다. 오래된 export를 돌아오게 해도 현재 메모리로 덮어쓰지
않는다.

## 6. 최소 변경 파일과 단계별 테스트

1단계(추천, 순수 합성): 신규 ownerchef/kimchi.py + tests/test_kimchi.py.
기존 런타임 및 SQLite에는 아직 손대지 않고 가상의 검증 이벤트/후보 데이터에서
심사 결정, 버전, 만료, 충돌, recall 제한 및 상태 전이를 검증한다.

2단계(별도 승인 후): store.py에 스키마 추가, controller.py의 기존 기록 트랜잭션과
verify()에 좁은 참조용 훅을 추가. worker.ContextPacker.pack()에서만 한정된 참고
정보를 포함하고, 기존 검수/승인/원문 경계는 불변. UI 및 CLI는 필요 시 read-only
memory-list/memory-inspect/export와 명시적 memory-review만 최소 추가한다.
기억의 임의 명령 실행, 범용 프로젝트 자동 수정, 모델 호출 또는 스킬 파일 자동 갱신 없음.

| 예정 테스트 | 관찰할 합격 조건 |
|---|---|
| 기록 완전/멱등 | 성공/실패/NO_RECEIPT 포함, 중복 이벤트 방지 |
| 트랜잭션 롤백 | 원본 영수증 없이 별도 성공 후보가 남지 않음 |
| 증거 위조·누락 | 테스트 통과 주장만으로 keep/승격 불가, 해시 불일치 거부 |
| 재사용 가치 | 일회성 기록 drop, 미확정 조건 defer, 정확 중복 제거 |
| 충돌 | 상충 조언 defer, 자동 덮어쓰기 및 조용한 승격 금지 |
| 승인 버전 | 미승인/철회/만료/다른 버전·범위 제외, 새 버전은 이전 승인 미상속 |
| 승격 | 서로 다른 작업의 실제 사용+독립 검수만 중복 없이 집계 |
| 실패와 만료 | 사용 후 실패 즉시 재확인, 경과 시간/관련 해시 변경으로 stale 회수 차단 |
| 관련 범위 | 같은 정책·조건에만 회수, 무관한 파일 변경은 불필요한 폐기 안 함 |
| 출력 예산 | UTF-8 바이트 정확 계산, 2KB recall 상한 및 생략 수 |
| 권한 경계 | 기억 내용이 승인·허용 범위·검수·시도 상한을 변경하지 못함 |
| 읽기 전용 보고서 | DB 또는 WAL을 생성하지 않고 공유 락 및 현재 상태 안전 검사 |
| 호환성 및 원자성 | 기존 전체 테스트 유지(초안 작성 당시 126개), SQLite 단일 작성자, ResourceWarning 0건 |

## 7. 연구 효과를 판단하는 방법

처음부터 메모리를 자동 승격시키기보다는 비교 실험을 먼저 한다.
같은 합성 작업, 같은 입력 예산, 같은 조건으로 (A) 기억 없음, (B) 모든 사실의
단순 회수, (C) 검증된 후보만 회수, (D) 승격 및 stale 차단까지 적용한 조건을 비교한다.
모의 작동 테스트는 스키마와 제어 경계 검증이지 실제 모델 판단 성능 증거가 아니다.
모델 실험은 별도 연구 공간에서 신뢰도·새로운 상황에서의 성공·불필요 개입·토큰 비용을
실측하고 나서만 본체에 반영 여부를 결정한다.

기억을 잘 많이 모은다고 판단 능력이 개선되는 것은 아니다. 현재 관찰과 적용 조건을
우선하며, 기억을 불러오는 것이 더 나은 결과를 만드는지 검증할 수 있어야 한다.


## 첫 단계 합성 메모리 구현

`ownerchef/kimchi.py`와 `tests/test_kimchi.py`는 메모리 내 합성 기록으로만
후보 심사, 독립 합성 근거와 범위/버전에 묶인 승인, 철회, 승격·재확인 및 제한된
읽기 전용 회수를 검증한다. 회수 상한은 UTF-8 2KB이고 실행 권한은 없다.
이 첫 단계에서는 SQLite 스키마와 본체 실행 훅이 설계 후보였다. 아래 2단계에서
합성 경로에 적용하며 자동 정책 승격은 하지 않는다. 호출자가 공급한 합성 영수증은 실제
독립 검수 출처에 대한 검증이나 권한이 아니다.

첫 단계는 동일 승인·철회·승격 요청의 중복 기록 방어와 명시적 폐기 후 회수 금지를 포함한다.
영구 이력의 전체 크기 상한은 2단계에서도 추가 과제다.

## 2단계: 합성 제어기 연결 (2026-12-25)

기존 `attempts`와 `checks`는 사실 기록이며, 별도 원문 복제 없이 참조한다.
`kimchi_runtime.py`는 독립 검수에서 실제 승인된 스냅샷과 영수증이 일치하고 통과했을 때
동일 SQLite 트랜잭션 안에서 `KEEP` 후보를 한 건 생성한다. 실패·영수증 누락은 성공 후보가 아니다.
후보의 출처는 확인 번호이며, 동일 범위의 중복 후보를 만들지 않는다.
기억의 범위는 작업 ID를 제외한 전체 계약·기준 트리·관련 제어/검수 코드의 해시로 고정한다.

```sh
./blusil --state "$state" memory list
./blusil --state "$state" memory approve <memory_id> --version 1 --scope <scope_digest>
./blusil --state "$state" memory mature <memory_id> --version 1 --scope <scope_digest>
./blusil --state "$state" memory revoke <memory_id> --version 1 --scope <scope_digest>
./blusil --state "$state" memory retire <memory_id> --version 1 --scope <scope_digest>
./blusil --state "$state" memory recheck <memory_id> --version 1 --scope <scope_digest> --source-job <new-verified-job>
```

목록은 공유 락을 사용하는 읽기 전용 조회다. 승인은 30일 유효하며, 출처의 현재 상태와 실제
산출물 해시를 재확인한다. 같은 범위의 이후 작업에서만 고정 참고 문구를 기존 `ContextPacker`에
포함하고 2KB 및 전체 호출 예산을 넘으면 생략한다. 정확 호출 승인 카드와 Context Retrieval 옵션 카드는
이번 통합의 회수 대상에서 제외한다. 해당 사용은 의도 해시와 고정 워커의 문맥 영수증에 묶이며,
서로 다른 작업의 독립 검수 통과를 중복 없이 계산한다. 두 번 통과 후에도 승격에는 명시적 심사가
필요하다. 검수 실패, 철회, 만료, 출처 불일치 시 참고를 차단한다. 다른 검증 완료 작업을
명시적으로 재확인한 경우 새 버전을 만들며, 기존 승인과 성공 횟수를 상속하지 않는다. 기존 상태·승인·검수 조건은 바꾸지 않는다.

이 단계의 기억은 `fixture.ready-evidence` 한 가지 고정 참고 문구에 한정된다. 실제 모델의
판단 개선, 유용한 자연어 교훈 추출, 범용 프로젝트 기억, 자동 정책 승격은 입증되지 않았으며
실행 권한은 항상 `false`다.

### 검증 결과

2026-12-25 macOS Python 3.15.2: 기존 277개 + 신규 6개 = 283개 unittest 통과,
`-W error::ResourceWarning`과 Ruff 통과. 실제 `./blusil` CLI 임시 상태에서
`settings-demo`의 동일 계약을 다른 작업 ID로 두 번 실행: 첫 작업 `VERIFIED` 후
미승인 후보 생성, 명시적 승인 후 두 번째 작업의 3개 카드에 각각 386B 회수 묶음 전달,
두 번째 `VERIFIED` 후 독립 재사용 1건으로 기록. `execution_authority: false`.
모델 호출·학습 효과 또는 원격 CI는 이 검증에 포함되지 않는다.
