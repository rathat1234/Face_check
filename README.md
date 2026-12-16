# Two_Face | 너의 얼굴은

Raspberry Pi 5와 TOPST D3-G, AI-G를 이용한 안면 마비 의심 징후 탐지 및 알림 시스템.

웹캠 영상에서 얼굴 특징점을 추출하고 안면 비대칭을 분석한다. Raspberry Pi 5에서 1차 추론을 수행하며, 이상 징후가 검출되면 AI-G의 NPU를 이용해 교차 검증한다. D3-G는 최종 상태 판정, 웹 대시보드, 상태 전환 로그 및 모바일 알림을 담당한다.

> 본 프로젝트는 이상 징후 탐지를 위한 교육용 프로토타입으로, 의료기기가 아니며 뇌졸중을 진단하거나 배제할 수 없다. 모델 점수는 뇌졸중 발생 확률을 의미하지 않는다. 갑작스러운 안면 마비 등 뇌졸중 의심 증상이 발생하면 시스템의 판정이나 알림을 기다리지 말고 119에 연락해야 한다.

## 1. 시스템 아키텍처

**① 영상 획득 · 1차 추론 · AI-G 교차 검증**

```mermaid
flowchart TD
    CAM[USB Webcam]
    subgraph PI["Raspberry Pi 5"]
        CAP[영상 획득]
        LM[YuNet / LBF 68점]
        PRE[안면 도식 및 비대칭 특징]
        INF[1차 추론 및 점수 융합]
        PUB[MQTT Publisher]
        CAP --> LM --> PRE --> INF --> PUB
    end
    subgraph D3["TOPST D3-G"]
        BROKER[MQTT Broker]
        SUB[MQTT Subscriber]
        VER[AI-G 검증 관리]
        DEC[최종 판정 / 상태 전환]
        BROKER --> SUB
        SUB --> DEC
        SUB -->|위험 상태| VER
        VER --> DEC
    end
    subgraph AI["TOPST AI-G"]
        NPU[YOLOv8s INT8 NPU 추론]
        OUT[검증 결과 JSON]
        NPU --> OUT
    end
    CAM --> CAP
    PUB -->|MQTT JSON / Binary| BROKER
    VER -->|SCP 이미지 / SSH 실행| NPU
    OUT -->|SSH stdout| VER
```

**② 최종 상태 관리 · 웹 대시보드 · 모바일 알림**

```mermaid
flowchart TD
    subgraph D3["TOPST D3-G"]
        DEC[최종 판정 / 상태 전환]
        STATUS[(status.json)]
        LOG[(JSONL 로그)]
        WEB[HTTP Web Server]
        NOTIFY[FCM 발송 모듈]
        DEC --> STATUS
        DEC --> LOG
        DEC --> NOTIFY
        STATUS --> WEB
        LOG --> WEB
        NOTIFY -->|발송 이력| LOG
    end
    WEB -->|HTTP| BROWSER[Web Dashboard]
    NOTIFY -->|HTTPS| FCM[Firebase Cloud Messaging]
    FCM --> APP[Android App]
```

첫 번째 구성도의 최종 판정 및 상태 전환 결과가 두 번째 구성도의 입력으로 사용된다.

### 1.1 장치별 역할

| 장치 | 역할 | 주요 기능 |
| --- | --- | --- |
| Raspberry Pi 5 | 영상 처리 및 1차 추론 | 웹캠 영상 획득, 얼굴 검출, 특징점 추출, 안면 도식 생성, 1차 추론, MQTT 배포 |
| TOPST D3-G | 시스템 관리 | MQTT Broker 및 Subscriber, AI-G 검증 요청, 최종 판정, 상태 및 로그 관리, 웹 대시보드, FCM 발송 |
| TOPST AI-G | NPU 교차 검증 | 검증용 도식 수신, NPU 추론, 결과 반환 |
| Ubuntu PC | 모델 개발 환경 | 모델 학습, 가지치기, 양자화, 성능 평가 및 보드 배포 준비 |
| Android | 알림 수신 | FCM 푸시 알림 수신 및 표시 |

D3-G의 MQTT Broker는 메시지 중계를 담당하며, 실제 메시지 처리와 최종 판정은 별도의 Subscriber/관리 프로그램에서 수행한다.

## 2. 얼굴 분석 및 추론

```text
웹캠 → YuNet 얼굴 검출 → LBF 68점 추출
                            ├─ v6 안면 도식(640×640) → YOLOv8s → CNN 점수
                            └─ 좌우 비대칭 특징 13개 → 랜드마크 점수
                                                        ↓
                                                  융합 점수(0~100)
```

| 항목 | 설명 |
| --- | --- |
| YuNet | 얼굴 위치 및 5개 기본 특징점 검출 |
| LBF | 눈, 코, 입, 눈썹, 턱선 등 68개 안면 특징점 추출 |
| v6 도식 | 640×640 이미지에 안면 특징과 좌우 반사선을 표현 |
| CNN | YOLOv8s 기반 안면 마비 의심 징후 분석 |
| 랜드마크 분석 | 좌우 비대칭 특징 13개를 이용한 점수 산출 |
| 점수 융합 | CNN 점수와 랜드마크 점수를 결합하여 0~100 범위의 점수 생성 |
| AI-G 모델 | YOLOv8s v6, 구조적 가지치기 25%, INT8 양자화(m30) |

모델의 융합 공식 및 파라미터는 [v6 모델 문서](Ubuntu/results/07_v6/README.md)와 [params_v6.json](Ubuntu/results/07_v6/params_v6.json)을 기준으로 한다. 두 보드의 점수를 비교할 때 동일한 융합 공식을 사용한다.

### 2.1 모델 시험 결과

| 항목 | PC 시험 | AI-G 보드 시험 |
| --- | ---: | ---: |
| 정확도 | 92.5% | 91.7% |
| 재현율 | 87.5% | 87.5% |
| 특이도 | 93.8% | 92.7% |
| 처리 속도 | - | 약 11 FPS |

시험 세트 120장 및 비교용 기준값 0.504에서의 결과이다. 약 11 FPS는 `tcnnapp` 전체 처리 기준으로, 카메라부터 FCM까지의 시스템 처리 속도나 NPU 단독 추론 속도가 아니다. 임상적 진단 성능은 검증되지 않았다. 상세 결과는 [모델 학습 및 평가 문서](Ubuntu/README.md)를 참고한다.

## 3. 통신 인터페이스

| 송신 | 수신 | 방식 | 전달 데이터 |
| --- | --- | --- | --- |
| Raspberry Pi 5 | D3-G | MQTT | 장치 상태, 추론 결과, 검증용 도식, Heartbeat |
| D3-G | AI-G | SCP | 640×640 PNG 안면 도식 |
| D3-G | AI-G | SSH | 추론 실행 명령 및 요청 ID |
| AI-G | D3-G | SSH stdout | 검증 결과 JSON |
| D3-G | Web Browser | HTTP | 대시보드 및 상태 조회 |
| D3-G | Firebase | HTTPS | FCM 알림 발송 요청 |
| Firebase | Android | FCM | 모바일 푸시 알림 |

### 3.1 MQTT 기본 설정

| 항목 | 설정 |
| --- | --- |
| Broker | Mosquitto (D3-G) |
| Client | Paho MQTT |
| Protocol | MQTT 3.1.1 |
| Port | 1883 (격리된 내부망 기준) |
| 데이터 형식 | JSON(UTF-8), Binary(PNG) |
| 요청 식별자 | UUID v4 |
| Heartbeat 주기 | 3초 |
| 연결 Timeout | Heartbeat 9초 이상 미수신 |

### 3.2 MQTT Topic

| Topic | Payload | QoS | Retain |
| --- | --- | :---: | :---: |
| `twoface/pi5/status` | JSON | 1 | True |
| `twoface/pi5/inference` | JSON | 1 | False |
| `twoface/pi5/image` | Binary | 1 | False |
| `twoface/pi5/heartbeat` | JSON | 0 | False |

- `status`: 초기화, 정상 동작, 오류, 연결 종료 등 장치 상태. MQTT LWT를 이용해 비정상 연결 종료를 알린다.
- `inference`: 1차 추론 완료 시 배포한다.
- `image`: AI-G 검증용 도식을 바이너리로 전달한다. 원본 얼굴 영상의 지속적인 전송은 범위에 포함하지 않는다.
- `heartbeat`: 주기적으로 장치의 연결 상태를 전달한다.

### 3.3 JSON Payload

**장치 상태 (`status`)**

```json
{
  "device_id": "pi5",
  "state": "running",
  "timestamp": "2026-12-14T20:30:00+09:00"
}
```

장치 상태 값: `starting`, `running`, `error`, `offline`.

**추론 결과 (`inference`)**

```json
{
  "version": "1.0",
  "request_id": "550e8400-e29b-41d4-a716-446655440000",
  "timestamp": "2026-12-14T20:30:01+09:00",
  "face_detected": true,
  "cnn_score": 0.70,
  "landmark_score": 0.50,
  "score": 80.9,
  "state": "risk",
  "blink_count": null,
  "dwell_sec": 25.4,
  "infer_ms": 120.5
}
```

| 필드 | 자료형 | 설명 |
| --- | --- | --- |
| `version` | string | 통신 프로토콜 버전 |
| `request_id` | string | 이미지 및 추론 결과 연결에 사용하는 UUID |
| `timestamp` | string | 데이터 생성 시각(ISO 8601) |
| `face_detected` | boolean | 얼굴 검출 여부 |
| `cnn_score` | number / null | CNN 점수(0~1) |
| `landmark_score` | number / null | 랜드마크 점수(0~1) |
| `score` | number / null | 융합 점수(0~100) |
| `state` | string | Pi 5의 1차 판정 상태 |
| `blink_count` | integer / null | 눈 깜빡임 횟수 |
| `dwell_sec` | number / null | 얼굴 검출 유지 시간(초) |
| `infer_ms` | number / null | 추론 소요 시간(ms) |

**Heartbeat (`heartbeat`)**

```json
{
  "device_id": "pi5",
  "timestamp": "2026-12-14T20:30:03+09:00"
}
```

미측정 값은 `null`로 전달한다. 얼굴 미검출이나 추론 실패 시 점수를 0으로 대체하지 않는다.

### 3.4 이미지 Binary Payload

Base64를 사용하지 않고 28바이트 헤더 뒤에 PNG 바이너리를 그대로 연결하여 전송한다.

```text
| Header (28 bytes) | PNG Data (N bytes) |
```

| Offset | 필드 | 자료형 | 크기 | 값 / 설명 |
| ---: | --- | --- | ---: | --- |
| 0 | magic | char[4] | 4 B | `TFIM` |
| 4 | version | uint8 | 1 B | 1 |
| 5 | format | uint8 | 1 B | 1 = PNG |
| 6 | request_id | uint8[16] | 16 B | JSON과 동일한 UUID의 바이너리 표현 |
| 22 | width | uint16 | 2 B | 640 |
| 24 | height | uint16 | 2 B | 640 |
| 26 | reserved | uint16 | 2 B | 0 |
| 28 | image_data | uint8[N] | 가변 | PNG 바이너리 |

- Byte Order: Big Endian(Network Byte Order), 패딩 없음.
- Python `struct` 포맷: `!4sBB16sHHH`.
- `cv2.imencode(".png", diagram)`으로 인코딩한 결과를 사용한다.
- D3-G는 Magic, Version, Format, UUID, 실제 PNG 형식 및 해상도를 검증한 후 처리한다.
- JSON과 이미지의 수신 순서가 달라도 `request_id`로 연결한다. QoS 1의 중복 수신은 동일 요청으로 처리하며, 짝이 맞지 않거나 오래된 데이터는 검증에 사용하지 않는다.

## 4. AI-G 교차 검증

### 4.1 검증 요청 조건

정상 상태에서는 AI-G 검증을 수행하지 않는다. Pi 5의 1차 판정이 확인 권장 또는 마비 의심인 경우에만 검증한다.

| Pi 5의 1차 상태 | 진입 시 | 상태 유지 시 |
| --- | --- | --- |
| 대기 (`idle`) | 미요청 | 미요청 |
| 정상 범위 (`normal`) | 미요청 | 미요청 |
| 확인 권장 (`warning`) | 즉시 요청 | 3초마다 요청 |
| 마비 의심 (`risk`) | 즉시 요청 | 3초마다 요청 |
| 오류 (`error`) | 미요청 | 미요청 |

검증 조건은 D3-G의 안정화된 상태가 아닌 Pi 5의 1차 판정에 적용한다. Pi 5는 검증 조건에 맞는 추론 결과와 같은 요청 ID의 도식을 배포한다. 동시 검증 작업은 1개, 대기 작업은 최대 1개로 제한하며 대기 작업은 최신 검증 대상으로 교체한다. 정상 복귀 시 추가 검증 요청을 중단한다.

### 4.2 검증 실행 및 결과 반환

```mermaid
sequenceDiagram
    participant P as Raspberry Pi 5
    participant D as D3-G
    participant A as AI-G
    participant F as Firebase
    P->>D: MQTT 1차 추론 JSON
    opt 확인 권장 / 마비 의심
        P->>D: MQTT 도식 Binary (동일 UUID)
        D->>D: 1차 판정 반영 (마비 의심 즉시)
        opt FCM 발송 조건 충족
            D->>F: 푸시 알림 요청 (검증 대기 없음)
        end
        D->>A: SCP 도식 전송
        D->>A: SSH 추론 실행
        A->>A: NPU 추론 및 결과 직렬화
        A-->>D: stdout JSON
        D->>D: 동일 요청 확인 및 높은 위험도 채택
        opt 검증 결과로 마비 의심 진입 및 발송 조건 충족
            D->>F: 푸시 알림 요청
        end
    end
    D->>D: 상태 갱신 및 전환 로그 기록
```

**AI-G 반환 JSON 예시**

```json
{
  "version": "1.0",
  "request_id": "550e8400-e29b-41d4-a716-446655440000",
  "success": true,
  "class_id": 2,
  "cnn_score": 0.812,
  "infer_ms": 91.2,
  "error": null
}
```

| 필드 | 자료형 | 설명 |
| --- | --- | --- |
| `version` | string | 통신 프로토콜 버전 |
| `request_id` | string | 원본 검증 요청 UUID |
| `success` | boolean | 추론 성공 여부 |
| `class_id` | integer / null | 보드 출력 클래스(1: no_stroke, 2: stroke) |
| `cnn_score` | number / null | CNN 점수(0~1) |
| `infer_ms` | number / null | 추론 시간(ms) |
| `error` | string / null | 오류 내용 |

stdout에는 UTF-8 JSON 객체 하나만 출력한다. 디버깅 메시지는 stderr로 분리하며, 추론 실패 시 `success: false`와 `null` 점수를 반환한다. D3-G는 SSH 종료 상태, 응답 시간, JSON 스키마 및 요청 ID를 확인한다.

AI-G는 CNN 점수만 반환한다. D3-G에서 해당 요청의 Pi 5 랜드마크 점수와 동일한 융합 공식을 적용하여 AI-G 기반 융합 점수를 계산한다.

## 5. 최종 판정 및 상태 관리

### 5.1 기본 판정 상태

| 상태 코드 | 표시 | 조건 |
| --- | --- | --- |
| `idle` | 대기 | 얼굴 미검출 |
| `normal` | 정상 범위 | 0 ≤ 점수 < 48 |
| `warning` | 확인 권장 | 48 ≤ 점수 < 73 |
| `risk` | 마비 의심 | 73 ≤ 점수 ≤ 100 |
| `error` | 오류 | 추론 또는 시스템 오류 |

위 표는 단일 점수의 기본 분류 기준이며, 대시보드에 표시하는 최종 상태는 아래의 상태 전환 조건을 적용한다.

### 5.2 추론 결과 불일치 처리

Pi 5와 AI-G의 **융합 점수 중 높은 점수**를 채택한다. AI-G 검증을 생략하거나 검증에 실패하면 Pi 5 점수를 유지한다.

```python
final_score = max(pi5_score, aig_score)  # 두 점수가 모두 유효한 동일 요청일 때
```

| Pi 5 | AI-G 기반 판정 | 최종 점수의 기본 분류 |
| --- | --- | --- |
| 정상 | 검증 생략 | 정상 |
| 확인 권장 | 정상 또는 확인 권장 | 확인 권장 |
| 확인 권장 | 마비 의심 | 마비 의심 |
| 마비 의심 | 정상 / 확인 권장 / 마비 의심 | 마비 의심 |
| 확인 권장 또는 마비 의심 | 검증 실패 | Pi 5 판정 유지 |

검증 실패 상태는 판정 상태와 구분하여 대시보드에 표시한다. 해당 방식은 높은 위험도를 우선하는 규칙으로, Pi 5의 오탐을 낮추거나 정상으로 잘못 판단한 사례를 보완하지 못할 수 있다.

### 5.3 상태 전환 확정 조건

Debounce(연속 판정)와 Hysteresis(진입·해제 기준 분리)를 함께 적용한다. **마비 의심 진입은 즉시, 확인 권장 진입은 연속 3회**로 확정한다.

| 이전 상태 | 전환 상태 | 최종 점수 조건 | 연속 횟수 |
| --- | --- | --- | ---: |
| 정상 | 확인 권장 | 48 이상, 73 미만 | 3회 |
| 정상 | 마비 의심 | 73 이상 | 1회(즉시) |
| 확인 권장 | 마비 의심 | 73 이상 | 1회(즉시) |
| 확인 권장 | 정상 | 43 미만 | 3회 |
| 마비 의심 | 확인 권장 | 43 이상, 68 미만 | 3회 |
| 마비 의심 | 정상 | 43 미만 | 3회 |

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> normal: 유효한 정상 판정
    idle --> warning: 확인 권장 3회
    idle --> risk: 73 이상 즉시
    normal --> warning: 48 이상 73 미만 3회
    normal --> risk: 73 이상 즉시
    warning --> risk: 73 이상 즉시
    warning --> normal: 43 미만 3회
    risk --> warning: 43 이상 68 미만 3회
    risk --> normal: 43 미만 3회
```

- 전환 조건이 충족되지 않으면 기존 상태를 유지한다. 연속 조건이 깨지면 카운터를 초기화한다.
- 동일 `request_id`의 Pi 5 결과와 AI-G 결과 또는 재전송 메시지는 연속 횟수에 중복 집계하지 않는다.
- 마비 의심 판정은 AI-G 검증 완료를 기다리지 않는다. 유효한 검증 결과가 위험 단계를 올리면 즉시 반영한다.
- 얼굴 미검출 및 오류는 정상 복귀로 처리하지 않는다. 미측정 상태는 별도로 표시하며 연속 판정 카운터를 초기화한다.
- 비동기 검증 결과가 새로운 관측을 덮어쓰지 않도록 요청 ID 및 생성 시각을 검사한다. 구체적인 결과 유효 시간과 순서 제어는 통합 구현 시 정의한다.

## 6. 데이터 및 로그 관리

별도의 SQL 데이터베이스를 사용하지 않는다. D3-G에서 현재 상태는 JSON, 위험 상태 전환 이력은 JSONL로 관리한다.

| 데이터 | 저장 위치(설계) | 방식 |
| --- | --- | --- |
| 현재 상태 | `D3-G/status.json` | 최신 상태로 덮어쓰기(원자적 교체) |
| 상태 전환 | `D3-G/logs/events/YYYY-MM-DD.jsonl` | 이벤트 단위 추가 |
| 시스템 오류 | `D3-G/logs/system/YYYY-MM-DD.jsonl` | 오류 발생 시 추가 |
| FCM 발송 이력 | `D3-G/logs/notification/YYYY-MM-DD.jsonl` | 발송 요청 결과 추가 |
| 검증용 도식 | 임시 작업 경로 | 검증 종료 후 삭제 |

### 6.1 상태 전환 로그

확인 권장 또는 마비 의심 상태에 진입할 때 기록하며, 위험 상태 간 이동과 정상 복귀도 기록한다. 같은 상태가 유지되는 동안에는 상태 전환 로그를 추가하지 않는다. FCM의 반복 발송 이력은 별도 로그에 남긴다.

JSONL 예시(파일에는 한 줄당 JSON 객체 하나를 저장):

```jsonl
{"timestamp":"2026-12-14T20:30:00+09:00","event_id":"evt-001","request_id":"550e8400-e29b-41d4-a716-446655440000","event":"state_changed","prev_state":"normal","state":"risk","pi5_score":80.9,"aig_score":null,"score":80.9,"verify_status":"pending"}
```

검증 결과가 나중에 도착하더라도 기존 전환 기록을 덮어쓰지 않는다. 검증 이력 또는 추가 상태 전환 기록으로 관리한다. 로그 보존 기간은 초기 제안값 30일로 설정한다.

## 7. Web Dashboard

D3-G에 구현된 Python HTTP 서버와 웹 대시보드를 기반으로 확장한다. 브라우저는 HTTP Polling을 이용하여 상태를 주기적으로 조회한다.

| 항목 | 설명 |
| --- | --- |
| 현재 상태 | 대기, 정상 범위, 확인 권장, 마비 의심, 오류 |
| 추론 정보 | Pi 5 점수, AI-G 기반 점수, 최종 점수 |
| 검증 상태 | 미요청, 대기, 검증 중, 완료, 실패 |
| 장치 상태 | Raspberry Pi 5, D3-G, AI-G 연결 상태 |
| 이벤트 이력 | 위험 상태 전환 로그 |
| 알림 상태 | FCM 요청 성공 / 실패 |

| API | 역할 | 구분 |
| --- | --- | --- |
| `GET /` | 대시보드 | 기존 |
| `GET /api/status` | 현재 상태 JSON 조회 | 기존 |
| `GET /api/logs` | 상태 전환 이력 조회 | 추가 설계 |

기존 대시보드의 조회 주기는 2초이며, 기존 서버는 `status.json`이 15초 이상 갱신되지 않으면 오프라인 상태를 반환한다. 최종 관리 프로그램에서는 이 동작과 MQTT 연결 상태를 일관되게 처리해야 한다.

## 8. FCM 모바일 알림

D3-G에서 Firebase Admin SDK를 이용해 Android 앱으로 알림을 발송한다. **Cooldown 기반으로 동작하며 마비 의심 상태가 지속될 때 반복 발송한다.**

| 현재 상태 | 조건 | 알림 |
| --- | --- | --- |
| 대기 / 정상 / 확인 권장 / 오류 | 전체 | 미발송 |
| 마비 의심 | 이전 성공 발송 이력 없음 | 즉시 발송 |
| 마비 의심 | 마지막 성공 발송 이후 60초 미만 | 발송 제한 |
| 마비 의심 | 마지막 성공 발송 이후 60초 이상 | 발송 |

- 최초 마비 의심은 AI-G 검증 완료를 기다리지 않는다.
- Cooldown은 마지막 FCM 서버 요청 성공 시각부터 계산한다. 상태가 다시 마비 의심으로 전환되어도 Cooldown은 유지한다.
- 발송 실패 시 제한된 재시도(최대 3회)를 수행하고 결과를 기록한다. 동시 발송과 무한 재시도는 방지한다.
- 프로그램 재시작 시 마지막 성공 발송 이력을 복원한다.
- FCM 요청 성공은 모바일 단말의 실제 수신 성공을 보장하지 않는다.

Cooldown 때문에 새로운 이상 징후의 알림도 제한될 수 있다. 이는 선택한 방식의 한계이며, 화면의 마비 의심 상태 표시는 Cooldown과 무관하게 즉시 반영한다.

## 9. 주요 설정값

아래는 설정 파일 분리를 위한 초기 구성 예시다. 파일 경로 및 수치의 실제 적용은 통합 구현 시 진행한다.

```json
{
  "mqtt": {
    "port": 1883,
    "heartbeat_sec": 3,
    "timeout_sec": 9
  },
  "verification": {
    "mode": "risk_only",
    "interval_sec": 3,
    "max_concurrent": 1,
    "queue_size": 1,
    "decision": "max_score"
  },
  "threshold": {
    "warning_enter": 48,
    "warning_exit": 43,
    "risk_enter": 73,
    "risk_exit": 68,
    "warning_enter_count": 3,
    "risk_enter_count": 1,
    "exit_count": 3
  },
  "notification": {
    "mode": "cooldown",
    "cooldown_sec": 60,
    "max_retry": 3
  },
  "logging": {
    "format": "jsonl",
    "retention_days": 30
  }
}
```

## 10. 장애 처리 및 보안

| 상황 | 처리 방향 |
| --- | --- |
| Pi 5 연결 끊김 | 장치 오프라인 표시, 오래된 추론 결과 사용 금지 |
| 얼굴 미검출 | 대기 상태 표시, 정상 판정으로 처리하지 않음 |
| MQTT 중복 메시지 | UUID 기준 중복 제거 |
| 이미지 불일치 / 손상 | 해당 검증 요청 폐기 |
| SSH/SCP 실패 또는 NPU Timeout | Pi 5 판정 유지, 검증 실패 기록 |
| FCM 요청 실패 | 제한된 재시도, 발송 결과 기록 |
| 파일 기록 실패 | 오류 표시 및 별도 오류 기록 시도 |

MQTT는 인증 및 Topic 접근 권한을 설정하고, 평문 1883 포트와 웹 서버는 신뢰할 수 있는 격리망에 한정한다. 외부 접근이 필요한 경우 TLS, 인증 및 접근 제어를 적용한다. SSH 인증 키, Firebase 서비스 계정 키, 단말 식별 정보, 실제 얼굴 이미지 및 개인 판정 로그는 GitHub에 커밋하지 않는다. 영상 및 판정 데이터는 사용자 동의와 최소 수집 원칙에 따라 관리한다.

## 11. 저장소 구조 및 구현 범위

```text
Face_check/
├── AI-G/       # AI-G NPU 검증 프로그램 배치 영역
├── D3-G/       # HTTP 서버 및 대시보드, 시스템 관리 기능 배치 영역
├── FCM/
│   └── android/ # Android FCM 수신 앱
├── PI5/        # 카메라 및 1차 추론 프로그램 배치 영역
├── Ubuntu/     # 모델 학습 스크립트, 시험 결과 및 최적화 문서
└── README.md
```

| 기능 | 확인된 상태 |
| --- | --- |
| 모델 학습 및 AI-G 성능 시험 | 저장소에 결과 문서 존재 |
| D3-G HTTP 서버 및 대시보드 | 프로토타입 코드 존재 |
| Android FCM 앱 | 저장소에 코드 존재, 개별 푸시 수신 시험 성공 |
| Pi 5 실시간 분석 및 MQTT 연동 | 목표 설계, 저장소 기준 통합 확인 필요 |
| D3-G ↔ AI-G 자동 교차 검증 | 목표 설계, 통합 확인 필요 |
| 최종 상태 안정화 및 JSONL 로그 | 목표 설계, 구현 확인 필요 |
| 위험 상태 기반 FCM 자동 발송 | 목표 설계, 통합 확인 필요 |

본 README는 2026-12-14에 논의한 목표 아키텍처를 정리한 문서이다. Binary 이미지 전송, 위험 상태에서만 교차 검증, JSON stdout 반환, 높은 위험도 우선, 상태 안정화 복합 방식, FCM Cooldown 방식은 결정된 설계 방향이다. 상세 헤더, 통신 및 시간 설정값, 로그 보존 기간 등은 초기 설계값으로 통합 시험 후 조정한다. 현재 저장소의 코드만으로 전체 시스템 동작을 보장하지 않는다.
