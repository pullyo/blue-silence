# Stage 7 · 검수 예산과 위임 관리

Python 3.11 이상에서 소스 디렉터리의 `python3 -B ./blusil`을 사용합니다. 예시의 `STATE`는 블루씰 상태 디렉터리, `JOB`과 `ID`는 각각 프로젝트 작업과 위임 작업의 ID입니다. 기존 Stage 6의 [검수 준비와 승인 절차](review-v2.ko.md)를 유지합니다.

## 검수 입력이 바뀐 이유

실제 단건 검수에서 모델이 서로 다른 두 해시를 보고 다른 후보의 시험 결과라고 잘못 해석했습니다. 안쪽 `trusted_test_evidence.candidate_sha256`은 목표, 스냅샷, 변경을 식별하고, 바깥 `candidate_sha256`은 검수 문맥과 시험 근거를 함께 묶습니다. 새 지침은 이 차이와 응답에 쓸 식별값을 명시합니다. 과거 기록은 원래 지침으로 읽습니다. 지침이 변경된 신규 요청은 기존 미리보기 승인을 재사용할 수 없습니다.

## 1. 검수 비용 한도 설정

`review-budget-set`은 해당 상태 DB에서 최초 v2 검수 호출 전에 한 번 설정합니다. 별도 설정이 없는 상태에서는 기존 검수 방식이 유지됩니다. 전체 한도의 범위는 같은 DB의 `review-trial` 단건과 묶음입니다. 기존 작업자 호출이나 다른 DB, 외부에서 실행한 OpenClaw까지 합산하지 않습니다.

아래 수치는 계산 방법을 보여 주는 예입니다. 실제 제공자 요금표와 별개입니다. 1 단위는 1,000,000 마이크로 단위입니다. 모든 금액은 같은 통화 기준의 정수로 입력합니다. 단가는 토큰 100만 개당 마이크로 단위입니다.

```sh
python3 -B ./blusil --state "$STATE" project review-budget-set \
  --max-calls 10 --total-micros 1000000 --job-micros 200000 --reserve-micros 100000 \
  --input-per-million 2000000 --cached-per-million 200000 --output-per-million 8000000
python3 -B ./blusil --state "$STATE" project review-budget
python3 -B ./blusil --state "$STATE" project review-preview "$JOB"
```

- 최종 승인 전과 DB 예약 트랜잭션 안에서 남은 호출 수, 전체 금액, 참여 작업별 금액을 검사합니다. 정책 해시를 승인 대상에 포함합니다. 설정 변경이나 자동 증액은 지원하지 않습니다.
- 묶음은 전체에서 한 번 차감하고, 각 작업이 호출 한 건의 비용을 감당하도록 작업별 한도에는 각각 전액을 반영합니다. 작업별 수치를 더하면 전체와 달라질 수 있습니다.
- 캐시 읽기를 뺀 입력, 캐시 읽기, 출력에 각각 단가를 곱해 합치고 최종 금액을 마이크로 단위로 올림합니다. 캐시 쓰기에는 일반 입력 단가를 적용합니다. 추론 토큰은 출력에 포함됩니다.
- `UNSETTLED`는 미확정 비용을 예약액으로 유지한 상태입니다. `OVERRUN`은 영수증 추정액이 예약액을 초과한 경우입니다. 두 경우 모두 추가 호출을 차단합니다. 이번 버전에는 미확정 기록의 자동 환불이나 수동 정산 명령이 없습니다.
- **이미 시작된 외부 호출의 실제 청구액까지 강제로 제한하지는 못합니다.** 제공자 과금 제한과 충분한 예약액을 함께 사용하세요. 예산이 설정된 상태에는 이 버전의 CLI를 사용하세요.

## 2. 회차별 위임 취소와 복구

기존 `project delegate-open`으로 생성한 위임을 사용합니다. `delegate-inspect`는 만료된 위임도 상태를 바꾸지 않고 조회합니다. 출력의 `attempt_sha256`을 해당 회차의 `ATTEMPT`로 사용합니다.

```sh
python3 -B ./blusil --state "$STATE" project delegate-inspect "$ID"
python3 -B ./blusil --state "$STATE" project delegate-renew "$ID=$ATTEMPT"
```

갱신하면 해당 단계에 새 제출 키가 발급되고 이전 응답은 거절됩니다. 이미 작업자 제안을 받은 상태라면 기존 제안을 검증한 뒤 검수자 키만 바꿉니다. 프로젝트가 바뀌었거나 이미 취소·완료한 회차는 갱신하지 않습니다. 새 전송은 자동으로 일어나지 않습니다.

```sh
python3 -B ./blusil --state "$STATE" project delegate-cancel "$A=$STAMP_A" "$B=$STAMP_B"
```

취소는 한 번에 1~32건이며 현재 회차와 하나라도 다르면 전체 취소를 되돌립니다. 로컬 제출 권한만 철회합니다. 외부 프로세스 종료는 확인하지 않으므로 `remote_termination_confirmed=false`입니다.

## 3. OpenClaw 작업자 제안 가져오기

```sh
python3 -B ./blusil --state "$STATE" project delegate-openclaw-export "$ID"
python3 -B ./blusil --state "$STATE" project delegate-openclaw-import "$ID" < reply.json
```

첫 명령은 현재 작업자 단계의 원본 함수와 요청, 응답 틀이 들어 있는 `message`를 표시합니다. 공유가 허용된 내용만 검토 후 독립된 OpenClaw 작업자에게 전달합니다. 도구와 재위임 권한은 외부 환경에서도 제한해야 합니다. 블루씰이 외부 프로그램을 실행하거나 셸 명령을 전달하지 않습니다.

`reply.json`은 OpenClaw Gateway의 `agent --json` 응답입니다. `status=ok`, `runId`, 단 하나의 `result.payloads[0].text`가 필요합니다. 텍스트 자체가 제출 키와 원본 해시를 포함한 JSON이어야 합니다. 오류·중단·다중 응답·다른 회차·검수자 응답은 받지 않습니다. 수락한 제안은 기존 독립 검수 단계로 넘어가며 파일 변경은 별도 승인이 필요합니다. 외부 작업자 신원이나 무도구 실행을 인증하는 기능은 없습니다.

## 4. 오프라인 회귀 시험

```sh
python3 -B -m unittest discover -s tests -p test_stage7.py -v
python3 -B -m unittest discover -s tests -p test_review_v2.py -v
```
