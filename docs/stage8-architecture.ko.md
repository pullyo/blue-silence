# 블루씰 Stage 8 작업 구조

이 문서는 Stage 8의 제한된 실제 프로젝트 Codex 수정 제안 경로를 표시합니다. 기존 Adaptive Recovery 및 Cake 설계는 별도 통합 목표로 유지합니다. 기본 경로와 선택적 검증 우선 기능을 구분하며 실제 프로젝트의 일반적 정확도나 성능 향상을 보장하지 않습니다.

## 구현된 기본 경로와 선택 기능

기본 Codex 경로에서는 수정안 독립 검수 후 복사와 테스트를 승인합니다. 검증 우선 경로는 조건을 만족한 제한적 선택 기능이며, 테스트 후 별도 검수가 필요합니다. 영수증 기반 복구 전후 감사는 모든 시험을 통과해도 독립 검수 대기 상태입니다. 합성 모의 작업자 경로는 별도입니다.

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

- `ownerchef/project_guide.py`, `project_cake.py`: 읽기 전용 작업 범위와 위험·의존성 안내.
- `ownerchef/project_pilot.py`, `project_work.py`: 범위 제한 수정안·별도 승인·복사본 검증·테스트·영수증.
- `ownerchef/project_sol.py`, `project_review_*`: 원본과 결합된 별도 검수 절차 및 독립 검수 후보.
- `ownerchef/project_bounded_repair.py`: 기존 실패 영수증을 재확인한 제한적 수정 계획.
- `ownerchef/project_pilot.py`의 `audit --before-job`: 운영자가 독립적으로 정했다고 명시한 정확한 테스트 ID 목록과 실제 부모·자식 영수증을 비교하는 선택 기능. 모든 시험이 통과해도 독립 검수 대기다. 신뢰하지 않는 프로젝트의 실행이나 OS 격리를 보장하지 않는다.
- `ownerchef/benchmark.py`: 합성 정수 과제의 모델 점수와 유한한 테스트 반례를 분리해 기록하는 오프라인 평가. 실제 프로젝트의 정답 계약이나 실행 권한으로 사용하지 않는다.
