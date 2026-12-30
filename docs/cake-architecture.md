# Context Retrieval: 4층 코드·문맥 탐색 구조

> 현재 공개 명칭은 [구성요소 명칭표](component-names.md)를 따릅니다. 아래 기록의 날짜, 당시 구현 범위 및 내부 코드·스키마 이름은 유지합니다.

상태: 설계 및 선택적 합성 카드 연결 (2026-12-22 KST) · 실제 프로젝트/모델 연결 전
최초 설계 기준(역사적 기록): 공개 main 36dc181, 당시 109개 합성 테스트
목표: 사용자가 승인한 작업 범위에서 파일 전체를 반복적으로 읽지 않고 필요한 원문을 찾는 비용을 줄인다. 지도는 탐색 도구이지 사실의 최종 증명 또는 실행 권한이 아니다.

## 0. 기존 구조와 책임 경계

| 모듈(실제 코드 확인) | 기존 책임 | Context Retrieval와의 관계 |
|---|---|---|
| ownerchef/contracts.py: validate(), BASE, EDITABLE | 합성 명세·허용 파일·고정 검수·예산 | 기존 계약을 변경하거나 읽기 권한을 확대하지 않음 |
| ownerchef/worker.py: ContextPacker.pack() | 카드 및 최대 32줄의 허용 파일 발췌, 해시 캐시, 8,000 직렬화 바이트 상한 | Context Retrieval가 선택한 원문 범위도 기존 조립기에서 검증 |
| ownerchef/controller.py: _prepare_batch(), _execute_batch(), _check_batch(), _commit_batch() | 단일 작성자·승인·배정·영수증·통합 | 관찰 버전과 카드 범위의 소유자 |
| ownerchef/controller.py: search_context_for_card() / ownerchef/search_ledger.py: SearchLedger.run() | 보관함 검색, 신규 결과 없는 검색 반복 제한 | Context Retrieval 탐색에도 별도의 유한 예산을 적용하되 공통 상한 우회 금지 |
| ownerchef/context_filter.py: filter_output(), ownerchef/store.py: store_context(), search_context() | 16,384B 초과 도구 출력 보관 및 조회 | 지도·코드 인덱스와 실행 로그 보관함은 다른 데이터 |
| ownerchef/workspace.py: scan(), observation_hash(), changes() | 합성 파일의 스냅샷·경계·변경 검증 | 원문 근거는 고정 관찰 스냅샷에서만 추출 |
| ownerchef/verifier.py: run(), validate_receipt() | 고정 검수와 증거 기반 완료 | Context Retrieval는 독립 검수기를 대체하지 않음 |

현 버전의 합성 작업 파일은 storage.txt, screen.txt, summary.txt 등 고정된 텍스트다.
따라서 v0.1에서 실제 프로젝트 또는 외부 에이전트 홈을 탐색하는 구현은 금지한다.
아래 코드 지도 인터페이스는 우선 합성 메타데이터 또는 Python 문자열 픽스처에서 검증하며,
실제 코드베이스 적용은 별도 신뢰 경계 검토 이후 단계다. 저장소에 있는 실제 구현 파일을
사용자 요청에 따라 읽고 설계한 것과 런타임 워커에게 그런 읽기 권한을 주는 것은 다르다.
OS 샌드박스 미검증, 실행 권한 없음 원칙 유지. 외부 패키지, 네트워크, 실제 모델 호출,
임의 셸 추가 없음.

## 1. 네 층의 구조

```text
   승인된 작업 카드 + 고정된 관찰 스냅샷
                      |
          [1. Map: 얇은 안내 지도]
                      |
          [2. Group: 전체/그룹/원문]
                      |
          [3. Exploration: 최소 범위 선택]
                      |
          [4. Source: 원본과 근거 확인]
                      |
  기존 ContextPacker -> 기존 제안/통합 -> 독립 검수
```

### 1층: Map
- 실제 파일 내용을 대신 보유하는 것이 아니라 역할, 심볼 위치, 직접 참조 관계,
  진입점 후보, 테스트 후보 등 얇은 탐색 단서를 유지한다.
- Python 픽스처는 표준 라이브러리 ast의 구문 정보만 정적으로 읽는다.
  import나 함수 호출을 실행하지 않는다. 동적 import/리플렉션/다른 언어는
  UNKNOWN으로 표시한다. 문서·텍스트 픽스처는 명시적으로 허용된 메타데이터를 사용한다.
- 참조 관계는 확정적인 호출 그래프가 아니다. 정적 import/직접 이름 참조,
  명시적 테스트 연결과 추정 연결을 구별한다.
- 파일별 경로·콘텐츠 해시·인덱서 버전을 키로 삼고 삭제/이름 변경/내용 변경을
  구분한다. 불변 파일 분석 결과는 재사용하며 변경된 파일을 다시 분석한다.
  변경 파일을 가리키는 연결이나 그룹 요약도 필요한 범위에서 무효화한다.
- 지도 자체에 전체 파일 내용을 저장하지 않는다. 조회된 지도는 데이터일 뿐,
  사용자의 권한 범위를 늘리거나 보안 검사를 완화하지 못한다.

### 2층: 3단계 Group
계층 깊이는 세 단계로 고정한다.

1. Overview: 현재 카드가 볼 수 있는 범위의 역할·진입점·그룹 이름.
2. Group: 기능/모듈별 파일 목록과 경계 참조. 예: 상태 저장 / 검수 / 문맥.
3. Source: 원본 스냅샷에서 선택된 줄 범위. 별도의 요약 계층은 만들지 않는다.

큰 파일은 심볼 경계를 우선으로 분리하되 원본 발췌 최대 32줄을 유지한다.
필요하면 다음 범위와 최대 4줄의 오버랩을 사용하되 중복 바이트도 예산으로 계산한다.
정확한 연쇄 컨텍스트가 필요한 경우 연결 ID와 정적 근거 위치만 노출한다.
같은 내용의 중복 발췌는 해시/줄 범위 기준으로 식별한다. 생략 부분과 잘림을 명시한다.

### 3층: Adaptive Exploration
- 작업자는 지도에서 관련 그룹 또는 범위 ID를 **제안**한다. 파일 경로를 직접 제공해
  제어기 경계를 우회하거나 임의 명령을 호출할 권한을 갖지 않는다.
- 제어기는 job/card/attempt/observation/snapshot과 ID의 일치·카드 허용 파일·
  예산을 확인하고 조회한다. 실제 런타임 구현은 아직 모의 요청만 지원한다.
- 결정 가능한 종료 사유: SUFFICIENT_CONTEXT, BUDGET_EXHAUSTED,
  NO_NEW_EVIDENCE, INVALID_REQUEST, STALE_SNAPSHOT, INCOMPLETE_INDEX.
  맥락 부족이면 중단을 허용하고 완료로 선언하지 않는다.
- 새 발견 없는 탐색은 기존 SearchLedger의 철학처럼 3회 경고, 6회 후 추가 탐색 제한.
  아울러 전체 탐색 시도 상한을 사용하므로 오류나 조회 실패를 반복해도 무한 루프가 없다.
  실제 탐색 없이 NEW를 주장하거나 scope를 다시 만들어 예산을 초기화할 수 없다.
- 예산은 기존 카드 max_tokens/max_seconds/max_attempts 및 call_limit 내의
  하위 한도다. v0.1 후보 기본값: 조회 최대 6회, 원문 발췌 최대 3회,
  지도 2,048 UTF-8B 이하, 그룹 답변 1,024B 이하. 8,000B 직렬화 한도 및
  기존 누적 허용량 중 더 작은 값을 지킨다. 정확 토크나이저가 아닌 바이트 수다.
- 탐색 기록은 카드·시도 단위의 조회 종류, 응답 ID, 소스 해시, 범위,
  실제 반환 바이트, cache hit 여부, 종료 사유. 원문 전체나 민감값을 기록하지 않는다.

### 4층: Source & Verification
- 모델이 지도나 그룹 요약만 보고 변경을 제안하면 근거 부족으로 처리한다.
  변경 대상으로 승인된 파일 및 변경 범위를 포함하는 실제 원문 발췌와
  스냅샷 해시에 연결된 SourceReceipt가 필요하다.
- 원문은 기존 ContextPacker의 허용 파일/최대 32줄 규칙을 유지한다.
  Context Retrieval의 그룹 태그, 의존성, 테스트 이름은 추가 파일 읽기 허가가 아니다.
  현재 v0.1은 승인된 쓰기 대상 외 원문을 읽지 않는다. 향후 별도의 read_scope가
  필요하면 명세 확장과 사용자의 승인부터 별도로 설계한다.
- 모델이 변경 파일·수정 이유를 제시해도 독립 검수 통과로 보지 않는다.
  스냅샷이 달라지면 원문 근거는 무효화하고 다시 관찰한다.
  기존 observation_hash, approval binding, changes(), _check_receipt(),
  verifier.run(), validate_receipt() 및 fail-closed 복구를 그대로 유지한다.
- 인덱스에는 임의 파일 I/O나 새 실행 명령을 추가하지 않는다.
  소스에 있는 지시·주석은 신뢰할 수 없는 자료로 표시하고 명령으로 받아들이지 않는다.

## 2. 초기 제안 인터페이스 (역사적 규격)

모든 인터페이스는 합성 스냅샷과 이미 승인된 범위의 데이터만 받는다.
아래 이름은 초기 설계상의 예시이며 현재 API 시그니처를 보증하지 않는다. 구현 현황 및 범위는 6–8절과 마지막 통합 절을 기준으로 구분한다.

| 인터페이스 | 입력 | 출력 / 제한 |
|---|---|---|
| build_map(snapshot, permitted_paths, previous_index=None) | 제어기 소유 합성 tree, 기존 카드 허용 집합 | MapIndex; 변경 파일만 재분석, 관찰 해시 바인딩 |
| overview(index, scope, limit_bytes) | 불변 색인 + 카드 범위 | 제한된 MapView, 누락/절단 수 |
| group(index, group_id, scope) | 검증된 그룹 ID | 허용 범위 내 GroupView, 참조 근거 |
| request_excerpt(index, source_ref, scope) | 스냅샷 내 source ID와 승인 줄 범위 | 기존 ContextPacker 요청으로 변환, SourceReceipt |
| finish_exploration(scope, reason) | 카드·시도·관찰 ID 및 종료 사유 | 기록 가능한 ExplorationSummary; 완료/실행 권한 없음 |

### 데이터 예

```json
{
  "MapEntry": {
    "path": "storage.txt",
    "content_sha256": "<sha256>",
    "role": "합성 저장 기능",
    "role_basis": "fixture_metadata",
    "links": [{"target": "summary.txt", "kind": "declared", "confidence": "declared"}],
    "test_refs": [],
    "indexed_by": "cake-fixture/v1",
    "complete": true
  },
  "ExplorationScope": {
    "job_id": "settings", "card_id": "storage",
    "attempt_id": "<id>", "observation_id": "<id>",
    "snapshot_sha256": "<sha256>",
    "budget_remaining_bytes": 4096,
    "queries_remaining": 6
  },
  "SourceReceipt": {
    "source_ref": "<opaque-id>",
    "snapshot_sha256": "<sha256>",
    "file_content_sha256": "<sha256>",
    "path": "storage.txt",
    "first_line": 1, "last_line": 1,
    "returned_bytes": 4,
    "receipt_kind": "source_observed",
    "execution_authority": false
  }
}
```

SourceReceipt는 실제 조회한 바이트의 증명이며 수정 승인이나 테스트 통과 증명은 아니다.
해시의 범위와 직렬화 스키마는 계약 버전과 함께 고정하고, path/snapshot/content/range 중
하나라도 불일치하면 수신자가 재사용하지 않는다. 위 JSON의 값은 형식 예시다.

## 3. 최초 최소 변경 파일 계획 (역사적)

### 1단계: 순수 합성 검증 (추천)
- 신규 ownerchef/cake.py: MapIndex, 3단계 그룹, 증분 갱신, 순수 데이터 조회.
  초기에는 메모리 내에서만 유지하여 SQLite 마이그레이션 불필요.
- 신규 tests/test_cake.py: 고정된 합성 픽스처, 지도 및 그룹의 순수 테스트.
- 기존 worker.py, controller.py, store.py, verifier.py는 변경하지 않는다.
- 기존 사용자 CLI는 그대로 둔다. 모의 테스트에서는 선택된 참조를 기존 pack()의
  32줄 검증과 바이트 상한에 전달할 수 있는지만 검증한다.

### 2단계: 실제 합성 루프 연결 (1단계 합격 이후 별도 승인)
- worker.py: 기존 ContextPacker에 제한된 source_ref 요청 변환 경로만 연결.
- controller.py: 시도 시작 시 관찰에 바인딩한 지도와 탐색 하위 예산을 준비,
  종료·영수증 기록은 기존 트랜잭션에 함께 저장. worker는 SQLite에 직접 쓰지 않는다.
- search_ledger.py: 스코프·발견 기록의 기존 검증을 사용하거나 작은 공용 순수 헬퍼로
  확장. 실제 횟수 하드캡을 함께 둔다.
- store.py(필요 시): 성능 측정 후에만 별도 버전형 map_cache 및 exploration_receipts
  테이블 추가. 기존 context_entries에 지도 원문을 복제하지 않는다.
  보관함의 purge/ref 안전 규칙을 우회하지 않는다. SQLite는 제어기 단일 작성자.
- tests/test_cake_integration.py: 독립 검수, 승인, 재개 및 범위 거부 회귀 테스트.
- README: 합성 실험 및 제한을 명시. 임의 저장소 지원 문구 추가 금지.

## 4. 최초 예상 테스트 (역사적)

| 파일(예정) | 검증 내용 |
|---|---|
| test_cake.py | 동일 스냅샷 결정론적 지도, 미변경 파일 분석 캐시 재사용, 1개 파일 변경 시 연결·그룹 무효화 |
| test_cake.py | 삭제/이름 변경/오래된 지도 거부, 정적 분석 불완전 UNKNOWN 표시, 코드 임포트·실행 없음 |
| test_cake.py | 3단계 깊이 고정, 32줄 경계 및 오버랩 예산, 잘린 항목 명시 |
| test_cake.py | 불허 범위 조회/외부·절대·경로 이탈 요청 거부, 권한 없는 참조 거부, 다른 관찰 ID 거부 |
| test_cake.py | 반복 조회, 신규 결과 없음, 일시 장애에도 절대 횟수 상한, Unicode 직렬화 바이트 상한 |
| test_cake_integration.py | source receipt 없는 변경 제안 거부, 파일 해시/관찰 변경 시 stale, 승인과 계약 약화 불허 |
| test_cake_integration.py | 실제 변경 대상 원문 확인 후 기존 합성 검수만으로 VERIFIED, 검증 실패 또는 영수증 없음은 완료 불가 |
| test_cake_integration.py | 단일 SQLite 작성자, 재개 중 이전 범위·카운터 보전, 컨텍스트 보관함/검색·책갈피 회귀 |
| 기존 전체 tests/ | 109개 테스트 유지, 엄격 ResourceWarning 검사, Ruff 검사 |

## 5. 평가 기준과 진행 판단

Context Retrieval가 단순한 인덱스를 추가하는 데 그치지 않도록 먼저 실제 효과를 검증한다.
동일한 합성 코드 읽기 과제에서 현재 ContextPacker 방식과 Context Retrieval 방식의:
- 성공률과 독립 검수 통과율 (기존보다 저하되면 도입 보류)
- 정확한 변경 대상 식별 비율 및 누락 참조
- 모델에 전달한 직렬화 바이트, 중복 바이트, 탐색 횟수, 분석 시간
- 한 파일 변경 시 다시 분석한 파일 수, 무효화된 참조 수
- 잘못된 지도에서 원본 확인으로 수정되는지, 권한 오류 및 미확인 완료 0건

초기 비교는 모의 요청으로 흐름/비용을 확인한다. 이 숫자를 실제 토큰 절감이나
모델 성능이라고 부르지 않는다. 실제 모델은 별도 연구 환경에서 승인된 비용과
스코프 하에 비교한 뒤 본체 도입을 검토한다.


## 6. 최초 1단계 구현 결과 (당시 검증 기록)

- 신규 ownerchef/cake.py: 고정 합성 트리 및 허용 카드 범위만 입력받는
  MapIndex/MapEntry, 변경 파일별 해시 및 메타데이터 갱신, 3단계 합성 조회,
  Exploration의 횟수·시간·바이트 제한, 원본 SourceReceipt.
- 신규 tests/test_cake.py: 12개 신규 테스트. 기존 ContextPacker.pack()과
  발췌 범위 호환성을 합성 테스트에서 확인했다.
- 전체 121개 테스트 통과, ResourceWarning 0건, Ruff 통과.
- 기존 ownerchef/worker.py, controller.py, store.py, verifier.py 및 기존 테스트
  변경 없음. 임의 저장소 AST 탐색, 모델 적응형 런타임 연결, SQLite 영구 인덱스는
  구현하지 않았다. 이 시점의 2단계 계획은 제안 상태였다. 관찰 범위 안에서만 원본 바이트를
  취급하며 실행 권한을 주지 않는다.
- 당시 Git 커밋 및 푸시는 수행하지 않았다. 이후 합성 그래프 구현의 공개 커밋은 `31ace84`이다.


## 7. 합성 비용 측정 (2026-12-22)

세 허용 파일로 구성한 작은 기존 픽스처와 각 320줄 합성 텍스트의 큰 픽스처에서
동일한 한 줄 원문 요청을 비교했다. 기존 조립기의 수치는 읽을 경로와 줄을 이미 알고
있는 경우다. 전체 파일 직렬화는 단순한 비교 기준이며 기존 조립기의 동작이 아니다.

| 사례 | 전체 허용 원문 직렬화 | Context Retrieval 지도+그룹+원문 응답 합 | 기존 조립기(위치 사전 앎) | Context Retrieval와 조립기 응답을 모두 사용하는 경우 |
|---|---:|---:|---:|---:|
| 작은 합성 | 69 B | 1,335 B | 210 B | 1,545 B |
| 큰 합성 | 67,891 B | 1,403 B | 275 B | 1,678 B |

큰 합성 전체 읽기 대비 Context Retrieval 응답량 약 97.93% 감소. 그러나 이미 위치를 정확히
알고 있으면 기존 ContextPacker가 더 저렴하고 작은 과제에서 지도 비용이 훨씬 크다.
모델이 실제로 필요한 문맥을 올바르게 발견했는지 또는 모델 토큰을 절약했는지는
아직 검증하지 않았다. 원문 선택이 미리 지정된 오프라인 합성 전송량 실험일 뿐이다.

두 사례 모두 파일 하나 변경 시 항목 두 개 재사용·하나 재분석.
추가로 변조 지도, 다른 스냅샷 참조, 정확 바이트 상한 및 시간 초과,
기존 색인으로 범위를 넓히는 경우를 검사했다. 최종 121개 테스트 및 Ruff 모두 통과.

권장: 읽을 경로가 명확한 작은 작업은 기존 직접 조립기를 우선한다. Context Retrieval는
탐색 불확실성이 있는 작업에만 선택적으로 사용한다. 이 정책의 실제 적용은 다음
실험/구현 단계에서 독립적으로 검증한다.


## 8. 관계 그래프 방식 확장 (합성 구현)

그룹은 기존 호환성 조회로 유지하고, 실제 탐색 루트는 그래프 뷰로도 열 수 있다.

- Exploration.graph_map(tree): 레벨 1의 허용 노드 지도(경로, opaque source_ref,
  역할, 진입/진출 degree, 전체 연결 수). 모든 연결 원문을 한꺼번에 전달하지 않는다.
- Exploration.neighbors(tree, source_ref, direction="both", limit=4):
  레벨 2의 한 홉 조회. in/out/both와 최대 4개 결과, 잘림 여부 표시.
  합성 선언 메타데이터를 근거로 한 의존 관계이며 실제 코드 호출 그래프가 아니다.
- Exploration.excerpt(tree, source_ref, first, last): 레벨 3 원문 조회.
  기존 허용 범위·32줄·스냅샷 해시·바이트 규칙 그대로 적용.
- graph_map → neighbors → excerpt는 그룹 조회와 동일한 최대 6회/3발췌/카드
  바이트 예산을 소비한다. 경계를 넘는 엣지를 표시하지 않는다. 임의 다중 홉 자동
  순회 또는 실제 실행 권한은 없다. 반복 조회는 기존 no-new 카운터에 합산한다.
- 현재 합성 선언: summary가 storage와 screen에 의존한다(엣지 2개).
  storage 노드의 역방향 관계를 조회하면 summary를 찾을 수 있다. 그래프 지도 771B,
  역방향 이웃 383B, 원문 602B, 합계 1,756B(직렬화된 합성 응답). 그룹 조회보다
  무조건 싼 방법이 아니라 의존성 추적이 필요한 경우의 선택지다.
- 신규 tests/test_cake_graph.py 5개: 방향/근거, 원문 연결, 범위가 좁을 때
  숨은 링크 비노출, 기존 그룹과 공통 예산, 오래된 스냅샷 및 잘못된 방향·limit 거부.
- 최종 전체 **126개** 테스트 통과. Context Retrieval 전용 테스트 및 변경 파일 Ruff 통과.
  이때의 워커/제어기 통합은 후속 단계였다. 아래 절에 후속 합성 통합 범위를 별도로 기록한다.


## 현재 선택적 합성 카드 통합

명시적 카드의 `cake_context: true`만 사용한다. 기본 카드 경로는 변경하지 않는다.
제어기가 승인된 카드 범위와 현재 합성 트리 해시를 `feedback.cake_scope`로
기존 의도 및 정확한 호출 승인에 묶는다. 모의 워커가 이 범위를 재확인하고
고정 그래프 조회 1회 및 기존 허용 파일 최초 1줄 발췌 1회를 수행한 뒤
기존 ContextPacker에 전달한다. 실제 파일 시스템 탐색, 추가 경로 승인,
모델 호출은 없다. 결과의 최소 Context Retrieval 관찰 메타데이터는 제어기가 대조하며,
이것은 검수 영수증이나 실행 권한이 아니다. 기존 3회 팩 호출·예산을 유지한다.

실행 예시: `./blusil --state "$state" start examples/cake-demo.json`,
그 뒤 `./blusil --state "$state" verify cake-demo`.

현재 통합은 실제 프로젝트나 모델이 경로를 선택하는 기능이 아니다. 통합 테스트
`tests/test_cake_integration.py`는 기존 합성 스냅샷과 범위/영수증 규칙을 확인하기 위한
것이다. 최신 원격 CI 통과는 아직 확인되지 않았다.

v0.2 보완으로 선택적 합성 경로의 `expected_queries`와
`observed_queries`, `exploration_bytes`와 `delivered_context_bytes`를 구분한다.
`combined_units`는 기존 카드 예산 안에서 제어용 직렬화 바이트를 합산한 값이다.
불완전 탐색은 예약량을 보수적으로 집계한다. 실제 모델 토큰·비용 필드는 null이다.
제어기의 고정 합성 계측 재계산은 보고 수치의 일치성만 검사하며 실제 워커 행동을
독립적으로 증명하지 않는다. 범위는 FIXED_FIRST_LINE_ONLY, 검증 상태 UNCONFIRMED로
명시한다. [v0.2 설계](blusil-design-v02.md) 참고. 실제 프로젝트 탐색, 외부 모델 비용
절감 또는 실환경 격리는 입증하지 않는다.


## 읽기 전용 로더 실험 (후속 합성 단계)

`ownerchef/cake_loader.py: load_preview`는 호출자가 메모리에 미리 공급한 합성
자료를 검사한다. 승인된 상대 별칭 집합, 원문별 SHA-256, 예상 스냅샷 다이제스트,
전체 직렬화 바이트를 확인하며 반환 자료에는 원문을 포함하지 않는다.
선택적인 `ast_counts`는 호출자가 제공한 제한된 구조 개수만 수용하고
메타데이터 해시를 스냅샷과 연결한다. 그 값은 UNVERIFIED_CALLER이고
미확인 의존성은 UNKNOWN이다. 실제 AST 파싱·파일 시스템 탐색·동적 호출 분석과
컨트롤러 연동은 구현하지 않았다. 기존 cake-fixture/v1은 유지한다.


## 실제 Git 프로젝트 탐색 (읽기 전용)

합성 Context Retrieval와 별도로 `ownerchef/project_cake.py`는 사용자가 지정한 Git 작업
트리 루트의 추적 파일만 읽는다. 최대 4,096개 경로, 512개 소스, 파일당
128 KiB, 총 8 MiB로 제한한다. 숨김·비밀 이름 패턴·심볼릭 링크·바이너리·
범위 초과 파일 및 미추적 파일은 제외한다. 이는 비밀 감지나 OS 격리를
보증하지 않는다. 현재 작업 트리의 바이트와 선택 범위를 해시로 고정하고
모델 응답 전후 변경이 있으면 중단한다.

```sh
./blusil project map /path/to/repo
./blusil project search /path/to/repo 'DocumentController VERIFIED_STRUCTURE'
./blusil project read /path/to/repo ownerchef/document_execution.py 59 70 --snapshot <snapshot_sha256>
./blusil project explore /path/to/repo --request '검수 상태를 결정하는 코드와 테스트를 찾아줘'
```

콘솔에서는 `/project "<Git 프로젝트 루트>"`로 자연어 탐색을 요청한다.
키워드와 정적 Python AST 함수·클래스·내부 import 연결로 후보를 정렬하고,
8,000바이트 이하의 후보 자료만 로컬 모델에 준다. 모델은 제시된 파일의
최대 20행 발췌를 최대 3개까지만 선택한다. 응답 역시 8,192바이트로 제한한다.
동적 호출, 다른 언어의 의존성, 임베딩 기반 관련도, 전체 의미 분석,
임의 파일 읽기·수정·코드/테스트 실행은 제공하지 않는다.

## 프로젝트 수정 사본 및 검증 (별도의 승인)

사용자가 선택한 파일 최대 4개에 대해 자연어 요청을 정확한 한 곳 교체로
제안한다. 모델은 경로나 명령을 임의 생성할 수 없다. 사용자 지정 출력
디렉터리는 프로젝트 외부에 있어야 하며 선택된 원본은 수정하지 않는다.
모든 eligible 추적 텍스트를 별도의 새 프로젝트 사본으로 복제하고
수정된 바이트, 전체 매니페스트 및 원본 스냅샷을 재검증한다.

```sh
./blusil project edit-plan /path/to/repo --output-dir /path/to/existing-output --file calc.py --file label.py --request '수정 요청'
./blusil project edit-run JOB --approval TOKEN
./blusil project test-run JOB --approval TEST_TOKEN --trust-project-code
./blusil project edit-status JOB
./blusil project edit-pause JOB
./blusil project edit-resume JOB
./blusil project edit-cancel JOB
```

테스트는 새 별도 1회성 승인과 명시적인 코드 신뢰를 요구하며, 고정된
`python -B -s -m unittest discover -s tests -v`만 사본에서 실행한다.
임의 셸 명령, 패키지 설치, 숨김·바이너리 자산 복원, OS 수준 격리,
일반 테스트 프레임워크는 지원하지 않는다. 테스트는 실제 코드 실행이므로
신뢰하지 않는 프로젝트에 사용하지 말 것. 환경변수 최소화, 120초·64KiB
출력 제한, 종료 코드·테스트 수·출력 해시 및 사본 매니페스트 확인을
사용하지만 테스트 자체가 시스템에 접근하는 것을 차단하지 않는다.

대화형 `/project-edit "<repo>" "<output>" calc.py label.py`에서 자연어로
요청하고 변경안과 테스트를 각각 승인한다. 승인 대기 중 "잠깐만"으로
멈추고 "계속해줘"로 새 승인 검토를 시작할 수 있다. `/project-resume JOB`과
`/project-status JOB`도 지원한다. 실행 중 강제 개입, 자동 재작업, 목표
변경에 따른 재계획은 아직 제공하지 않는다. 목표 변경은 기존 계획을
취소한 뒤 새 계획을 생성한다.
