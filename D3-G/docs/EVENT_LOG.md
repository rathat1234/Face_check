# D3-G 이벤트 로그

저장 위치는 `config.json`의 `data_dir`이며 기본값은 `D3-G/data`다. 한 허브 프로세스가 UTF-8 JSONL 파일에 한 줄씩 추가한다. 저장소가 기존 `data/events.jsonl`을 추적하므로 운영 환경에서는 Git 작업 폴더 밖의 데이터 경로를 권장한다.

## 판정 이력

`events.jsonl`의 `event_type`은 `enter`(입장), `leave`(퇴장), `judgment`(판정 완료), `inference_error`(추론 실패) 중 하나다. 서로 다른 UUID로 완료한 판정은 상태가 같아도 기록한다. 상태 전환만 조회하려면 `event_type == "judgment"`와 `state_changed == true`를 함께 적용한다. 일반 heartbeat는 이력을 추가하지 않는다.

| 판정 필드 | 의미 |
|---|---|
| `timestamp`, `received_at` | 허브 판정 시각과 기록 시각. 시간대가 포함된 ISO 8601 형식 |
| `device_id`, `event_id` | MQTT 장치명과 Pi 5가 생성한 UUID. 두 값의 조합으로 중복 검사 |
| `seq`, `presence_id` | Pi 5의 순번과 재실 ID. 전송되지 않은 값은 null |
| `landmark_score`, `cnn_score`, `fused_score` | 융합 입력과 반올림 전 최종 점수 |
| `score` | 대시보드용 0~100 반올림 점수 |
| `raw_level`, `prev_level`, `level` | 이번 단일 판정, 직전 확정 등급, 현재 확정 등급 |
| `prev_state`, `new_state` | 분석 대기 `active`, 정상 `normal`, 확인 권장 `warning`, 마비 의심 `risk` |
| `reason` | 즉시 전환 `immediate`, 3회 연속 전환 `three_consecutive`, 다른 횟수의 연속 전환 `consecutive`, 누적 중 `pending`, 유지 `hold` |
| `candidate_level`, `consecutive_count` | 대기 중인 후보 등급과 해당 판정에서 집계한 횟수 |

화면 호환용 `state`는 확인 권장과 마비 의심을 모두 `risk`로 표시한다. 분석할 때는 `new_state` 또는 `level`을 사용한다. 재시작할 때 저장된 전체 UUID를 메모리에 복원하므로 이력 크기에 따라 초기화 시간과 메모리 사용량이 늘어난다. 장치명이 없는 과거 기록은 A/B 라벨을 사용한다.

## 상태 전환 이력

`state_log.jsonl`은 첫 확정 판정이 발생할 때 생성된다. 전체 이력은 `events.jsonl`에 유지하며, 이 중 `event_type == "judgment"`이고 `state_changed == true`인 판정만 별도 파일에 한 줄씩 추가한다.

- 분석 대기에서 첫 등급이 확정되는 경우와 정상, 확인 권장, 마비 의심 사이의 전환을 기록한다.
- 연속 판정 누적 중인 `pending`, 등급 유지 `hold`, 입퇴장, 추론 오류는 제외한다.
- 전환 전후 상태는 `prev_state`와 `new_state`로 확인한다. 점수, 전환 사유, 연속 횟수, 장치와 재실 식별자도 함께 기록한다.
- `fcm_eligible`은 전환 시점의 발송 대상 여부다. 최종 결과는 `device_id`와 `event_id`로 `notifications.jsonl`에서 찾는다.

새로 수신한 판정부터 기록하며 과거 로그는 소급 변환하지 않는다. 별도 파일에 쓰지 못한 전환도 원본 `events.jsonl`에서 위 조건으로 조회할 수 있다.
`params_v6.json`의 `state_transition`에서 확인 권장 해제 기준(`check_exit`), 마비 의심 해제 기준(`suspect_exit`), 전환에 필요한 연속 판정 횟수(`required_count`)를 설정한다. 해제 기준은 반올림 전 0~1 점수 단위이며, 진입 기준은 기존 `two_level`을 사용한다. 설정은 프로그램을 다시 시작할 때 적용된다.

## FCM 결과

마비 의심으로 진입한 판정만 `fcm_eligible=true`다. [FCM 설정](FCM.md)을 적용하면 발송 대상의 최초 상태는 `pending`이다. 수신 FID가 없으면 `not_configured`, 발송 대상이 아니면 `not_required`로 기록한다.

발송 작업자가 요청의 최종 성공 또는 실패를 다음 함수로 기록한다.

```python
store.event_logger.record_fcm_result(device_id, event_id, success=success, error=error)
```

처음 받은 대상 건의 결과만 `notifications.jsonl`에 추가하고 true를 반환한다. 중복 결과와 발송 대상이 아닌 건은 false를 반환한다. 발송 시도 후에는 `fcm_attempted=true`이며 `fcm_status`는 `success` 또는 `failed`다. `fcm_sent`는 FCM 요청 성공 여부를 의미하며 단말 수신을 확인하는 값은 아니다.

`GET /api/events`는 최근 100줄에서 손상된 행을 제외하고 장치명과 UUID가 일치하는 발송 결과를 합쳐 반환한다. 원본 판정 행은 수정하지 않는다. `GET /api/status`도 동일한 방법으로 현재 판정에 해당하는 결과만 반영한다. 재시작 전 결과가 남지 않은 요청은 `unknown`으로 표시하며 자동 재발송하지 않는다.
