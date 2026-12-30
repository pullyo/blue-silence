# Component names / 구성요소 명칭

Public terminology uses descriptive technical names. These are names of responsibilities, not claims of new functionality.

| Public name | 한국어 | Legacy development name / compatibility |
| --- | --- | --- |
| Context Retrieval | 문맥 탐색 | Cake / Harvest; `ownerchef/cake.py`, `project_cake.py` |
| Task Planner | 작업 계획 | Doma; `chef.py`, `planning.py`, `project_doma.py` |
| Orchestrator | 실행 통제 | Owner-Chef / Controller; `controller.py` |
| Execution Engine | 실행 엔진 | Workers / Tools; worker and workspace adapters |
| Independent Verifier | 독립 검증 | Verifier; `verifier.py`, workflow-specific checks |
| Verified Memory | 검증 기반 기억 | Kimchi Master; `kimchi.py`, `kimchi_runtime.py`, `kimchi_skill.py` |
| Adaptive Recovery | 선택적 복구 | Selective feedback loop; integrated synthetic repair and restricted real-project repair paths, broader loop remains an implementation goal |

The interface and shared state are cross-cutting responsibilities. Adaptive Recovery coordinates existing layers; it is not an additional execution authority. Existing CLI commands (`blusil`, `kimjang`, `project plan`, etc.), model adapters, internal package names, state paths, versioned schemas such as `cake-fixture/v1` and `project-doma-preview/v1`, approval tokens, and persisted evidence remain compatible. Historical documents and tests may retain original code names as compatibility references.

Verified Memory is integrated only in the synthetic controller and restricted independently verified text-tool workflows; it does not grant general autonomous memory or access. The scope and OS isolation limitations described in the README are unchanged.

한국어: 공개 명칭은 역할을 설명하기 위한 표기 변경이며 구현·권한·증거 규격·실행 경계를 확장하지 않습니다. 레거시 코드명과 저장 형식은 기존 상태와 도구 호환을 위해 유지합니다.
