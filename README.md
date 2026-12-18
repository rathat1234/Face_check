<div align="center">

# Two_Face | 너의 얼굴은

**Edge AI 기반 실시간 안면 비대칭 모니터링 및 모바일 알림 시스템**

Raspberry Pi 5의 얼굴 특징 분석과 TOPST AI-G의 NPU 추론을 결합하여<br>
안면 마비 의심 징후를 분석하고, 웹 대시보드와 모바일 앱으로 상태를 전달합니다.

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![OpenCV](https://img.shields.io/badge/OpenCV-5C3EE8?style=for-the-badge&logo=opencv&logoColor=white)
![YOLOv8s](https://img.shields.io/badge/YOLOv8s-111827?style=for-the-badge)
![MQTT](https://img.shields.io/badge/MQTT-660066?style=for-the-badge&logo=mqtt&logoColor=white)
![Firebase](https://img.shields.io/badge/Firebase-FFCA28?style=for-the-badge&logo=firebase&logoColor=black)
![Android](https://img.shields.io/badge/Android-3DDC84?style=for-the-badge&logo=android&logoColor=white)

[프로젝트 소개](#프로젝트-소개) · [시스템 아키텍처](#시스템-아키텍처) · [AI 모델](#ai-모델) · [통신 설계](#통신-인터페이스) · [실행 방법](#실행-방법) · [기술 문서](#기술-문서)

</div>

> [!IMPORTANT]
> Two_Face는 교육용 이상 징후 탐지 프로토타입입니다. 의료기기가 아니며 뇌졸중을 진단하거나 배제할 수 없습니다. 모델 점수는 뇌졸중 발생 확률이 아닙니다. 갑작스러운 안면 마비 등 뇌졸중 의심 증상이 나타나면 시스템 판정이나 알림을 기다리지 말고 119에 연락해야 합니다.

---

## 프로젝트 소개

카메라를 이용하여 얼굴의 좌우 비대칭 특징을 분석하고, 임베디드 보드에서 AI 모델을 실행하는 분산형 모니터링 시스템입니다. 얼굴 분석, 모델 추론, 상태 관리, 사용자 알림을 장치별로 분리하여 구현합니다.

| 주요 기능 | 설명 |
| :--- | :--- |
| **실시간 얼굴 분석** | YuNet 얼굴 검출 및 LBF 68점 랜드마크 추출, 좌우 비대칭 특징 분석 |
| **Edge AI 추론** | TOPST AI-G의 NPU에서 YOLOv8s INT8 모델 실행 |
| **분산 장치 통신** | MQTT를 통한 카메라 영상·상태·분석 데이터 전송, SSH/SCP를 통한 NPU 연동 |
| **상태 안정화** | 연속 판정과 히스테리시스를 이용한 불필요한 상태 변경 감소 |
| **웹 모니터링** | 카메라 A/B 영상, 분석 점수, 검증용 도식, 장치 상태 및 이벤트 이력 조회 |
| **모바일 알림** | 마비 의심 등급 진입 시 Firebase Cloud Messaging을 통한 Android 앱 알림 |

## 시스템 아키텍처

```mermaid
flowchart TD
    CAM["USB Webcam"] --> PI

    subgraph PI["Raspberry Pi 5 · 영상 및 특징 분석"]
        DET["YuNet<br/>+ LBF 68점"] --> FEAT["비대칭 특징 13개 + v6 도식"]
        FEAT --> PUB["MQTT Publisher"]
    end

    subgraph D3["TOPST D3-G · 통합 관리"]
        BROKER["MQTT Broker"] --> RX["MQTT Subscriber"]
        RX --> WORKER["AI-G 추론 요청"]
        WORKER --> JUDGE["CNN + Landmark 점수 융합"]
        JUDGE --> STATE["최종 등급 및 상태 관리"]
        STATE --> WEB["HTTP Dashboard"]
        STATE --> LOG["JSON / JSONL 로그"]
        STATE --> NOTIFY["FCM Sender"]
        RX --> WEB
    end

    subgraph AI["TOPST AI-G · NPU"]
        NPU["YOLOv8s INT8 · m30"]
    end

    PUB -->|"MQTT · JPEG / JSON / PNG"| BROKER
    WORKER -->|"SCP 도식 / SSH 실행"| NPU
    NPU -->|"추론 출력"| WORKER
    WEB --> BROWSER["Web Browser"]
    NOTIFY --> FCM["Firebase Cloud Messaging"]
    FCM --> APP["Android App"]
```

### 장치별 역할

| 장치 | 담당 기능 | 관련 코드 |
| :--- | :--- | :--- |
| Raspberry Pi 5 | 카메라 획득, 랜드마크, 비대칭 점수, 도식 생성, MQTT 송신 | [PI5/](PI5/) |
| TOPST D3-G | MQTT 수신, AI-G 요청, 최종 판정, HTTP 서버, 이벤트 로그, FCM 발송 | [D3-G/](D3-G/) |
| TOPST AI-G | NPU에서 최적화된 CNN 모델 실행 | [모델 배포 문서](Ubuntu/results/07_v6/README.md) |
| Ubuntu PC | 모델 학습, 가지치기, 양자화 및 성능 평가 | [Ubuntu/](Ubuntu/) |
| Android | FCM 푸시 알림 수신 | [FCM/android/](FCM/android/) |

현재 MQTT 연결 경로에서는 Pi 5가 영상과 랜드마크 특징을 처리하고 AI-G가 CNN 추론을 수행합니다. D3-G는 두 점수를 결합합니다. Pi 5의 CNN 1차 추론 후 위험 상태에서만 AI-G로 교차 검증하던 초기 설계와는 다릅니다.

## 기술 스택

| 분야 | 사용 기술 |
| :--- | :--- |
| Hardware | Raspberry Pi 5, TOPST D3-G, TOPST AI-G, USB Webcam |
| Embedded & Development | Linux, Python, Kotlin, Android |
| Computer Vision | OpenCV, YuNet, LBF 68-point Landmark |
| AI / Optimization | YOLOv8s, ONNX, 25% Structured Pruning, INT8 Quantization, TOPST NPU |
| Communication | MQTT 3.1.1, Paho MQTT, Mosquitto, SSH, SCP, HTTP |
| Web & Data | HTML, CSS, JavaScript, Python HTTP Server, JSON, JSONL |
| Notification | Firebase Cloud Messaging, Firebase Admin SDK |

## AI 모델

### 얼굴 분석 및 점수 융합

```mermaid
flowchart TD
    A["카메라 영상"] --> B["YuNet 얼굴 검출"]
    B --> C["LBF 68점 추출"]
    C --> D["640 × 640 v6 도식"]
    C --> E["좌우 비대칭 특징 13개"]
    D --> F["YOLOv8s INT8"]
    F --> G["CNN 점수"]
    E --> H["랜드마크 점수"]
    G --> I["융합 점수"]
    H --> I
    I --> J["0~100 표시 점수 / 등급"]
```

- **YuNet / LBF**: YuNet으로 얼굴 위치와 기본 5점 특징을 검출하고 LBF로 눈·코·입·눈썹·턱선 등 68점 특징점을 추출
- **v6 도식**: 얼굴 랜드마크와 좌우 반사선을 640 × 640 이미지로 표현
- **YOLOv8s**: 안면 도식에서 CNN 점수 산출
- **점수 융합**: 검증 세트로 학습한 로지스틱 결합으로 CNN 점수와 랜드마크 점수 통합
- **모델 경량화**: 구조적 가지치기 25% 및 INT8 양자화를 적용해 약 6.5 MiB 모델로 최적화

### 모델 성능

| 평가 지표 | PC (ONNX Runtime) | TOPST AI-G (INT8 m30) |
| :--- | ---: | ---: |
| 정확도 (Accuracy) | 92.5% | **91.7%** |
| 재현율 (Recall) | 87.5% | 87.5% |
| 특이도 (Specificity) | 93.8% | 92.7% |
| 처리 속도 | — | 약 11 FPS |

<div align="center">
  <img src="Ubuntu/results/07_v6/board/1_pc_vs_board.png" alt="PC와 AI-G 보드 추론 성능 비교" width="740">
</div>

시험 데이터 120장과 모델 비교 기준값 0.504에서 얻은 결과입니다. AI-G의 정확도는 PC보다 0.8%p 낮고 재현율은 동일합니다. 약 11 FPS는 `tcnnapp` 전체 처리 기준이며 NPU 단독 또는 카메라부터 알림까지의 시스템 처리 속도가 아닙니다.

| 추가 평가 | 결과 |
| :--- | :--- |
| 5겹 교차검증 (250명, 사진 750장) | 정확도 86.0% ±1.6% |
| 사람 단위 5겹 교차검증 | 정확도 88.8% |
| 외부 PalsyNet (학습 미사용 33명) | 마비 10/11명, 정상 13/22명 분류 |

외부 데이터와 촬영 조건에 따라 오탐이 증가하는 한계가 있으며 임상적 진단 성능은 검증되지 않았습니다.

**상세 실험:** [학습 및 최적화 결과](Ubuntu/README.md) · [v6 모델 상세](Ubuntu/results/07_v6/README.md) · [융합 파라미터](Ubuntu/results/07_v6/params_v6.json)

## 통신 인터페이스

시스템의 데이터 흐름은 MQTT 기반 카메라 분석 데이터 전달, SSH/SCP 기반 NPU 연동, HTTP 기반 웹 모니터링 및 FCM 기반 모바일 알림으로 구성됩니다.

| 송신 | 수신 | 방식 | 전달 데이터 |
| :--- | :--- | :--- | :--- |
| Raspberry Pi 5 | TOPST D3-G | MQTT | 원본·랜드마크 영상(JPEG), 장치 상태, 입퇴장 이벤트, 랜드마크 분석 결과(JSON), 안면 도식(PNG) |
| TOPST D3-G | TOPST AI-G | SCP | 640×640 PNG 안면 도식 |
| TOPST D3-G | TOPST AI-G | SSH | 요청별 도식 경로 및 NPU 추론 실행 명령 |
| TOPST AI-G | TOPST D3-G | SSH 출력 | `tcnnapp` 클래스 및 신뢰도 출력 |
| TOPST D3-G | Web Browser | HTTP / MJPEG | 대시보드, 상태 조회, 이벤트 이력, 실시간 영상 |
| TOPST D3-G | Firebase | HTTPS | FCM 알림 발송 요청 |
| Firebase | Android | FCM | 모바일 푸시 알림 |

MQTT Broker는 메시지 중계를 담당하고, 실제 데이터 조립·추론 요청·판정 및 로그 처리는 D3-G의 Subscriber/허브 프로그램에서 수행합니다.

### MQTT 기본 설정

| 항목 | 설정 |
| :--- | :--- |
| Broker | Mosquitto (D3-G 시스템 구성 기준) |
| Client | Paho MQTT (Pi 5는 2.x API, D3-G는 1.x/2.x 호환) |
| Protocol | MQTT 3.1.1 |
| Port | 1883 (신뢰할 수 있는 격리망 기준) |
| Topic Prefix | `two_face/{camera}/` |
| Payload | UTF-8 JSON, JPEG Binary, UUID + PNG Binary |
| 요청 식별자 | UUID v4 |
| 분석 주기 | 기본 3초 |
| 영상 송신 설정 | 기본 10 FPS (실제 처리율은 환경에 따라 달라짐) |
| Heartbeat 주기 | 기본 5초 (`status` 재발행) |
| 관측 Timeout | D3-G 기준 9초 |
| Keepalive | Pi 5: 15초 / D3-G: 20초 |

MQTT의 Keepalive는 브로커 연결을 유지하는 프로토콜 설정이며, 애플리케이션의 Heartbeat 및 관측 Timeout과는 별개입니다.

### MQTT Topic

기본 토픽 구조는 `{team}/{name}/{kind}`입니다. 기본 팀 이름은 `two_face`, 카메라 이름은 `cam1` 또는 `cam2`입니다.

| Topic (cam1 기준) | Payload | 발행 QoS | Retain |
| :--- | :--- | :---: | :---: |
| `two_face/cam1/frame` | JPEG Binary (원본 영상) | 0 | False |
| `two_face/cam1/frame_landmarks` | JPEG Binary (랜드마크 영상) | 0 | False |
| `two_face/cam1/status` | JSON (장치·얼굴 상태) | 1 | True |
| `two_face/cam1/event` | JSON (입장·퇴장) | 1 | False |
| `two_face/cam1/result` | JSON (분석 결과) | 1 | False |
| `two_face/cam1/diagram` | UUID 16 bytes + PNG Binary | 1 | False |

- **영상 (`frame`, `frame_landmarks`)**: 480×360 JPEG(품질 설정 60)를 QoS 0으로 전송해 최신 영상 전달을 우선합니다. `--no-show` 사용 시에도 MQTT 영상 송신은 유지합니다.
- **상태 (`status`)**: Retain으로 최신 상태를 유지하고 LWT(Last Will and Testament)로 비정상 연결 종료를 알립니다. 별도 heartbeat 토픽 대신 주기적으로 상태를 발행합니다.
- **이벤트 (`event`)**: 얼굴 검출 구간의 입장·퇴장을 구분합니다.
- **분석 (`result`, `diagram`)**: 같은 UUID를 가진 JSON과 PNG를 QoS 1로 발행합니다. 수신 순서가 달라도 매칭하며 중복 메시지를 처리합니다.

카메라 B는 같은 구조의 `two_face/cam2/...` 토픽을 사용합니다. 허브는 종료 상태 및 LWT를 `two_face/hub/status`에 QoS 1, Retain=True로 발행합니다. 표의 QoS는 송신 설정이며 D3-G는 카메라 토픽들을 QoS 1로 구독합니다.

**관련 코드:** [Pi 5 MQTT 송신](PI5/TwoFace_Pi5_test/pi5_mqtt.py) · [D3-G MQTT 수신](D3-G/modules/mqtt_client.py)

## 웹 대시보드 및 모바일 알림

| Web Dashboard | Android App |
| :--- | :--- |
| 카메라 A/B의 실시간 영상 및 랜드마크 영상 | 마비 의심 상태 진입 시 FCM 푸시 수신 |
| 최종 분석 등급, CNN·랜드마크 점수 및 안면 도식 | 알림 권한 및 앱 설치 식별자(FID) 관리 |
| 얼굴 검출 여부, 깜빡임 횟수, 얼굴 검출 유지 시간 | 카메라별 상태 확인 요청 표시 |
| 장치 연결 상태, 판정 이력, 알림 발송 결과 | 동일한 마비 의심 상태 유지 중에는 반복 발송하지 않음 |

얼굴 검출 유지 시간(`dwell_sec`)은 D3-G에서 관측 구간을 기반으로 계산합니다. 깜빡임 값은 송신 장치에서 해당 필드를 전달하는 경우 표시할 수 있으며 미측정 값은 null로 관리합니다.

[대시보드 소스](D3-G/index.html) · [HTTP 서버](D3-G/modules/dashboard.py) · [FCM 설정 문서](D3-G/docs/FCM.md)

## 저장소 구조

```text
Face_check/
├── AI-G/                    # AI-G 프로그램 배치 영역
├── D3-G/
│   ├── main.py              # 통합 허브 실행 진입점
│   ├── config.json          # 장치·네트워크 설정
│   ├── params_v6.json       # 모델 및 상태 전환 파라미터
│   ├── index.html           # 웹 대시보드
│   ├── modules/
│   │   ├── mqtt_client.py   # MQTT 통신 및 UUID 매칭
│   │   ├── inference.py     # 추론 작업 관리
│   │   ├── aig_link.py      # AI-G SSH/SCP 연결
│   │   ├── judge_link.py    # 점수 융합 및 분류
│   │   ├── state_manager.py # 카메라별 상태 관리
│   │   ├── dashboard.py     # HTTP API 및 영상 스트리밍
│   │   ├── event_logger.py  # 이벤트 및 알림 이력
│   │   ├── fcm_sender.py    # 모바일 알림
│   │   ├── logger.py        # 상태 파일 저장
│   │   └── config_loader.py # 설정 로딩
│   ├── docs/                # 모듈화, 로그 및 FCM 문서
│   └── tests/               # 단위·통합 테스트
├── PI5/
│   ├── TwoFace_Pi5_test/
│   │   ├── pi5_mqtt.py      # 얼굴 분석 및 MQTT 송신
│   │   └── twoface/final_v6/ # 얼굴 분석 모듈
│   └── pi5_live.py          # 별도 실시간 분석 시험 코드
├── Ubuntu/
│   ├── results/             # 학습 / 최적화 실험 결과
│   └── README.md            # 모델 개발 문서
├── FCM/android/             # Android 알림 앱
└── README.md
```

---

## 기술 문서

세부 통신 형식과 판정·로그 정책은 아래에서 펼쳐 볼 수 있습니다.

<details>
<summary><b>MQTT 통신 및 메시지 형식</b></summary>

### JSON Payload

아래 JSON은 실제 코드의 메시지 구조에 맞춘 **가상 예시**입니다. `ts`는 Unix timestamp(초)이며 실제 얼굴 정보나 운영 기록을 포함하지 않습니다.

**장치 상태 (`status`)**

```json
{
  "cam": "cam1",
  "online": true,
  "camera": true,
  "face_detected": true,
  "presence_id": "63b53b43f2c04b0693673e611849b83a",
  "state": "active",
  "error": null,
  "ts": 1797553800.0
}
```

| 필드 | 자료형 | 설명 |
| :--- | :--- | :--- |
| `cam` | string | 카메라 장치 이름 |
| `online` | boolean | MQTT 연결 상태 |
| `camera` | boolean / null | 카메라 사용 가능 여부 |
| `face_detected` | boolean / null | 얼굴 검출 여부 |
| `presence_id` | string / null | 현재 얼굴 검출 구간 ID |
| `state` | string | active, idle, error, offline |
| `error` | string / null | 오류 내용 (없을 때 null) |
| `ts` | number | 상태 생성 시각 (초) |

정상 종료 또는 LWT에서는 일부 필드가 생략되거나 null로 전달될 수 있습니다. 별도 `heartbeat` 메시지 없이 `status`가 주기적으로 갱신됩니다.

**분석 결과 (`result`)**

```json
{
  "id": "550e8400e29b41d4a716446655440000",
  "seq": 12,
  "cam": "cam1",
  "presence_id": "63b53b43f2c04b0693673e611849b83a",
  "ts": 1797553803.0,
  "face_detected": true,
  "landmark_score": 0.5,
  "level": null,
  "infer_ms": 120.5,
  "diagram_format": "uuid16+png"
}
```

| 필드 | 자료형 | 설명 |
| :--- | :--- | :--- |
| `id` | string | 도식과 분석 결과를 연결하는 UUID v4의 32자리 hex 표현 |
| `seq` | integer | 분석 샘플 순번 |
| `cam` | string | 카메라 이름 |
| `presence_id` | string | 얼굴 검출 구간 ID |
| `ts` | number | 데이터 생성 시각 (초) |
| `face_detected` | boolean | 얼굴 검출 여부 |
| `landmark_score` | number | 랜드마크 비대칭 점수 |
| `level` | string / null | 선택적인 Pi 5 랜드마크 등급, 기본 null |
| `infer_ms` | number | 얼굴 분석·도식 생성 소요 시간(ms), NPU 추론 시간과 다름 |
| `diagram_format` | string | UUID 16바이트 + PNG 형식 |

Pi 5는 기본 설정에서 CNN 추론이나 최종 판정을 하지 않습니다. 별도 랜드마크 전용 기준값을 설정하지 않으면 `level`은 null이며, 최종 융합 점수와 등급은 D3-G에서 산출합니다. 얼굴 미검출이나 분석 실패는 정상 점수 0을 의미하지 않습니다.

**검출 구간 이벤트 (`event`)**

```json
{
  "id": "d942888812d34c62b24ee36f14ca3c71",
  "cam": "cam1",
  "kind": "enter",
  "presence_id": "63b53b43f2c04b0693673e611849b83a",
  "ts": 1797553800.0
}
```

`kind`는 `enter` 또는 `leave`입니다. 존재 구간을 구별해 이전 관측의 분석 결과가 새로운 관측에 반영되는 것을 방지하는 데 사용합니다.

### 이미지 Binary Payload

Base64 문자열 대신 PNG를 직접 바이너리로 전송합니다.

```text
| UUID (16 bytes) | PNG Data (N bytes) |
```

| Offset | 필드 | 자료형 | 크기 |
| ---: | :--- | :--- | ---: |
| 0 | request UUID | uint8[16] | 16 B |
| 16 | image_data | uint8[N] | 가변 |

- Pi 5는 `uuid.uuid4().bytes`와 `cv2.imencode(".png", ...)`의 결과를 이어 붙입니다.
- JSON의 `result.id`와 바이너리 UUID는 동일한 요청을 가리킵니다.
- 도식은 Pi 5에서 640×640으로 생성되고 D3-G에서는 PNG 시그니처와 데이터 크기를 검사합니다. 원본/랜드마크 JPEG 스트림은 별도의 토픽으로 수신합니다.
- D3-G는 카메라별로 미완성 샘플 최대 16개, 최근 중복 식별자 최대 1,024개를 메모리에 보관하고, 기록된 UUID도 검사합니다.
- 최대 도식 크기는 현재 `max_image_bytes = 8000000`입니다. 초과한 이미지는 보관하지 않고 실패 경로로 처리합니다.
- 초기 설계에 있었던 28바이트 TFIM 헤더는 현재 MQTT 구현에서 사용하지 않습니다.

### 분석 데이터 매칭

```mermaid
sequenceDiagram
    participant P as Raspberry Pi 5
    participant D as D3-G
    participant A as AI-G
    participant F as Firebase

    P->>D: result JSON (UUID)
    P->>D: diagram Binary (동일 UUID + PNG)
    D->>D: 카메라별 UUID 매칭
    D->>A: SCP 도식 / SSH 실행
    A-->>D: NPU 출력
    D->>D: 점수 융합 및 등급 확정
    D->>D: 상태 및 이벤트 로그 갱신
    opt 마비 의심 등급 신규 진입
        D->>F: FCM 발송 요청
    end
```

D3-G는 JSON과 바이너리를 UUID로 연결하며, 재전송 메시지를 처리하고 오래되거나 유효하지 않은 관측을 배제합니다. AI-G 추론은 한 번에 하나씩 수행하고 대기열에는 카메라별 최신 요청을 유지합니다. 완료 후에도 현재 검출 구간과 일치하는 유효한 요청인지를 다시 확인합니다.

### AI-G 추론 연동 및 출력

| 단계 | 처리 방식 |
| :--- | :--- |
| 입력 준비 | D3-G에서 UUID 기반 임시 PNG 파일 생성 |
| 도식 전송 | SCP로 AI-G에 640×640 도식 전송 |
| 추론 실행 | SSH로 m30 모델을 사용한 `tcnnapp` 파일 모드 실행 |
| 결과 파싱 | D3-G가 SSH 출력의 `class: ... score: ...` 형식을 분석 |
| 점수 계산 | 클래스별 최대 신뢰도를 이용해 CNN 점수 산출 |
| 종료 및 정리 | 명령 종료 상태 확인, 로컬 및 원격 임시 파일 정리 |
| 실패 | 추론 실패를 별도 상태로 기록하고 정상 판정으로 간주하지 않음 |

AI-G의 클래스 1은 no_stroke, 클래스 2는 stroke 모델 클래스입니다. 이는 의료적 진단 확정 결과가 아닙니다. 초기 설계의 AI-G 반환 JSON 형식이 아니라 기존 `tcnnapp`의 로그 출력을 해석합니다.

기본 CNN 최소 신뢰도는 0.25이며 정상·마비 클래스 출력이 유효하면 D3-G에서 CNN 점수를 구하고 Pi 5 랜드마크 점수와 융합합니다. 상세 계산은 [aig_link.py](D3-G/modules/aig_link.py), [judge_link.py](D3-G/modules/judge_link.py)를 참고합니다.

참고: [Pi 5 MQTT 코드](PI5/TwoFace_Pi5_test/pi5_mqtt.py) · [D3-G MQTT 수신 코드](D3-G/modules/mqtt_client.py)

</details>

<details>
<summary><b>판정 등급과 상태 안정화</b></summary>

D3-G는 AI-G의 CNN 점수와 Pi 5의 랜드마크 점수를 융합하여 모델 등급을 산출합니다.

| 등급 | 화면 표시 | 진입 기준 (표시용 근사값) |
| :--- | :--- | :--- |
| `normal` | 정상 범위 | 약 48점 미만 |
| `check` | 확인 권장 | 약 48~72점 |
| `suspect` | 마비 의심 | 약 73점 이상 |

실제 판정에는 반올림 전 융합 점수와 [params_v6.json](D3-G/params_v6.json)의 정확한 기준값(약 0.479843, 0.726601)을 사용합니다. 표의 점수는 의료적 진단 기준이 아닙니다.

- 마비 의심 진입은 즉시 확정합니다.
- 초기 정상 판정은 즉시 확정되며 확인 권장 및 하향 전환은 연속 3회 조건을 적용합니다.
- 하향 전환 기준은 `check_exit = 0.43`, `suspect_exit = 0.68`로 진입 기준과 분리합니다.
- 카메라 A/B의 상태는 독립적으로 관리합니다.
- 얼굴 미검출, 연결 끊김, 추론 실패는 정상 판정과 구분합니다.
- 후보 등급이 변경되거나 연속 조건이 깨지면 카운터를 초기화합니다. 동일 카메라·UUID의 분석 결과는 중복 집계하지 않습니다.

### 상태 전환 기준

아래 표의 기준값은 반올림 전 융합 점수(0~1)입니다.

| 이전 등급 | 전환 등급 | 조건 | 연속 횟수 |
| :--- | :--- | :--- | :---: |
| 분석 대기 | normal | low 미만 | 1회 |
| 분석 대기 / normal | check | low 이상, high 미만 | 3회 |
| 분석 대기 / normal / check | suspect | high 이상 | 1회(즉시) |
| check | normal | 0.43 미만 | 3회 |
| suspect | check | 0.43 이상, 0.68 미만 | 3회 |
| suspect | normal | 0.43 미만 | 3회 |

`low ≈ 0.479843`, `high ≈ 0.726601`이며 전환 조건이 충족되지 않으면 현재 확정 등급을 유지합니다.

```mermaid
stateDiagram-v2
    [*] --> active
    active --> normal: 최초 정상
    active --> check: 연속 3회
    active --> suspect: 즉시
    normal --> check: 연속 3회
    normal --> suspect: 즉시
    check --> suspect: 즉시
    check --> normal: 해제 기준 3회
    suspect --> check: 해제 기준 3회
    suspect --> normal: 해제 기준 3회
```

위 구성도는 같은 얼굴 검출 구간의 유효 분석에서 등급이 바뀌는 과정만 표시합니다. 얼굴 미검출이나 관측 만료 등은 별도로 관리합니다.

대시보드 호환용 `state`는 확인 권장 및 마비 의심을 모두 `risk`로 전달할 수 있으며, 실제 등급은 `level`(check 또는 suspect)로 구별합니다. 로그의 `prev_state`, `new_state`는 warning과 risk를 구분합니다.

참고: [상태 관리 코드](D3-G/modules/state_manager.py) · [융합 및 등급 계산](D3-G/modules/judge_link.py)

</details>

<details>
<summary><b>HTTP API, 로그 및 알림</b></summary>

| HTTP API | 역할 |
| :--- | :--- |
| `GET /` | 웹 대시보드 |
| `GET /api/status` | 현재 상태 JSON |
| `GET /api/events` | 최근 이벤트 이력 |
| `GET /api/camera.mjpg` | 카메라 A 영상 |
| `GET /api/camera-b.mjpg` | 카메라 B 영상 (활성화된 경우) |

카메라 스트림 URL에 `?view=frame_landmarks`를 지정하면 랜드마크 표시 영상으로 조회할 수 있습니다. 대시보드는 상태와 최근 이벤트를 2초마다 조회하는 구조입니다.

D3-G는 SQL DB 대신 JSON 상태 파일과 JSONL 이벤트 파일을 사용합니다.

| 파일 | 역할 |
| :--- | :--- |
| `status.json`, `status_b.json` | 카메라별 최신 상태 |
| `events.jsonl` | 입장, 퇴장, 판정, 추론 오류 전체 이력 |
| `state_log.jsonl` | 확정 등급이 실제로 변경된 판정 이력 |
| `notifications.jsonl` | FCM 발송 결과 이력 |

데이터 경로는 `config.json`의 `data_dir` 설정을 따릅니다. 일반 heartbeat만으로는 이벤트를 추가하지 않으며 서로 다른 UUID로 완료한 판정은 같은 상태라도 기록합니다.

### 이벤트 기록과 상태 전환 이력

상태 파일은 최신 스냅샷을 원자적으로 교체하고 이벤트 이력은 한 줄당 JSON 객체 하나로 누적합니다. 원본 판정 로그는 FCM의 비동기 결과로 덮어쓰지 않습니다.

| 주요 필드 | 의미 |
| :--- | :--- |
| `device_id`, `event_id`, `seq`, `presence_id` | 장치·요청·순번·얼굴 검출 구간 식별 |
| `timestamp`, `received_at` | 판정 및 기록 시각 |
| `event_type` | enter, leave, judgment, inference_error |
| `landmark_score`, `cnn_score`, `fused_score`, `score` | 분석 입력, 융합 점수, 화면 표시 점수 |
| `raw_level`, `prev_level`, `level` | 단일 판정, 이전 및 현재 확정 등급 |
| `prev_state`, `new_state`, `state_changed` | 전환 전후 상태와 전환 여부 |
| `reason`, `candidate_level`, `consecutive_count` | 전환 사유와 연속 판정 집계 |
| `fcm_eligible`, `fcm_status`, `fcm_sent` | 알림 대상 및 발송 결과 |

가상 상태 전환 로그(JSONL, 실제 저장 필드 중 일부):

```jsonl
{"timestamp":"2026-12-18T10:00:00+09:00","device_id":"cam1","event_id":"550e8400e29b41d4a716446655440000","prev_state":"normal","new_state":"risk","prev_level":"normal","level":"suspect","raw_level":"suspect","state_changed":true,"reason":"immediate","consecutive_count":1,"fused_score":0.81,"score":81,"fcm_eligible":true}
```

상태 전환만 확인하려면 `state_log.jsonl`을 읽거나 `events.jsonl`에서 `event_type == "judgment"` 및 `state_changed == true`를 필터링합니다. D3-G는 재시작 시 저장된 UUID를 복구하고 FCM 결과는 장치 이름과 이벤트 UUID로 연결합니다. 최근 이벤트 API는 최근 100행을 조회하며 손상된 행을 제외합니다.

### FCM 모바일 알림 정책

| 상황 | 발송 동작 |
| :--- | :--- |
| 대기, 정상, 확인 권장, 오류 | 미발송 |
| 마비 의심 등급에 신규 진입 | 발송 대상으로 등록 |
| 같은 마비 의심 등급 유지 | 재발송하지 않음 |
| 정상/확인 권장으로 하향 확정된 후 재진입 | 새 알림 대상 |
| Firebase 미설정 | not_configured 기록 |
| 실패 또는 결과 미확인 | 결과 기록, 자동 재발송하지 않음 |

FCM은 카메라별 상태 전환을 기준으로 동작하며 현재는 초기 설계의 60초 Cooldown 반복 발송 방식을 사용하지 않습니다.

발송은 비동기 작업자가 맡고 최대 32건의 대기열, 60초 대기 만료 시간, Android FCM 메시지 TTL 60초, SDK HTTP 제한 8초를 적용합니다. FCM 요청 성공은 단말의 실제 수신 성공을 보장하지 않습니다.

FCM 발송을 활성화하려면 서비스 계정 인증 파일과 Android 앱의 FID를 준비하고 `GOOGLE_APPLICATION_CREDENTIALS`, `D3G_FCM_FID`를 설정합니다. 인증키와 실제 FID를 저장소에 포함하지 않습니다.

참고: [이벤트 로그 문서](D3-G/docs/EVENT_LOG.md) · [모바일 알림 설정](D3-G/docs/FCM.md)

</details>

<details>
<summary><b>장애 대응 및 보안</b></summary>

| 상황 | 처리 방향 |
| :--- | :--- |
| 카메라 연결 끊김 | 오프라인 또는 오류 표시 |
| 얼굴 미검출 | 대기 상태 표시 |
| 중복 또는 손상된 패킷 | UUID 관리 및 형식 검증 |
| AI-G 추론 실패 | 실패 상태 및 이벤트 기록 |
| FCM 발송 실패 | 발송 결과 기록, 자동 재발송하지 않음 |

- 인증 없는 HTTP와 평문 MQTT는 신뢰할 수 있는 격리망에서만 사용합니다. 외부 공개 시 TLS 및 인증·접근 제어를 적용해야 합니다.
- 원본 카메라 JPEG가 네트워크로 전송됩니다. 현재 D3-G는 카메라 A 프레임을 5초 간격으로 저장하고 완료된 추론의 도식을 저장하므로, 사용자 동의·접근 제한·최소 수집 원칙을 적용합니다.
- 실제 얼굴 이미지, 개인 판정 로그, SSH 인증 키, Firebase 서비스 계정 키 및 단말 식별 정보는 GitHub에 커밋하지 않습니다. 운영 데이터 경로는 Git 작업 폴더 밖으로 분리하는 것을 권장합니다.

</details>

<details>
<summary><b>주요 설정값 및 초기 설계와 구현 차이</b></summary>

### 주요 설정값

| 설정 위치 | 항목 | 현재 설정 / 기본값 |
| :--- | :--- | :--- |
| D3-G config.json | team | two_face |
| D3-G config.json | pi_name / pi_b_name | cam1 / cam2 |
| D3-G config.json | mqtt_port / http_port | 1883 / 8080 |
| D3-G config.json | heartbeat_timeout_sec | 9초 |
| D3-G config.json | aig_timeout_sec | 35초 (원격 명령별 제한) |
| D3-G config.json | min_cnn_conf | 0.25 |
| D3-G config.json | max_image_bytes | 8,000,000 bytes |
| D3-G config.json | data_dir | data |
| Pi 5 CLI | --interval / --heartbeat | 1초 / 5초 |
| Pi 5 CLI | --stream-fps | 10 FPS |
| D3-G params_v6.json | two_level.low / high | 약 0.479843 / 0.726601 |
| D3-G params_v6.json | check_exit / suspect_exit | 0.43 / 0.68 |
| D3-G params_v6.json | required_count | 3회 |

실제 네트워크 주소, 모델 저장 위치, HTTP 바인딩 등은 배포 환경에 맞게 설정합니다. 모델 파라미터 및 상태 전환 기준 변경 시 프로그램을 재시작해야 합니다.

### 초기 설계와 현재 구현 비교

| 항목 | 초기 설계 (2026-12-14) | 현재 MQTT 구현 |
| :--- | :--- | :--- |
| 추론 구조 | Pi 5 CNN 1차 추론, 위험 상태에서 AI-G 교차 검증 | Pi 5 랜드마크 분석, AI-G CNN 추론, D3-G 융합 |
| MQTT Topic | twoface/pi5/status, inference, image, heartbeat | two_face/cam1 또는 cam2의 frame, frame_landmarks, status, event, result, diagram |
| 도식 패킷 | TFIM 28바이트 헤더 + PNG | UUID 16바이트 + PNG |
| Heartbeat | 별도 토픽, 3초 | status 주기 발행, 기본 5초 |
| AI-G 반환 | 검증 JSON | SSH의 tcnnapp 클래스·점수 출력 |
| 판정 방식 | Pi 5와 AI-G 중 높은 융합 점수 | 랜드마크와 AI-G CNN 점수 융합 |
| 검증 실패 | Pi 5 판정 유지 | 별도의 추론 실패 상태 |
| 로그 | 날짜별 JSONL, 30일 보존 제안 | data_dir의 상태·이벤트·전환·알림 파일, 30일 자동 삭제는 확인되지 않음 |
| 웹 API | /api/logs 추가 설계 | /api/events 및 카메라 스트림 구현 |
| 알림 | Cooldown 60초 및 반복 발송, 제한 재시도 | 마비 의심 신규 진입 시 발송, 자동 재발송 없음 |

초기 설계 문서는 개발 방향을 기록한 자료이며, 이전 정책과 패킷 형식 전체가 현재 적용되는 것은 아닙니다.

</details>

### 관련 문서

| 문서 | 내용 |
| :--- | :--- |
| [모델 학습 및 최적화](Ubuntu/README.md) | 데이터셋, 모델 실험, 성능 및 한계 |
| [v6 모델 상세](Ubuntu/results/07_v6/README.md) | 점수 융합, 양자화, 보드 배포 및 실측 |
| [D3-G 리팩토링](D3-G/docs/REFACTORING.md) | 모듈화 및 당시 회귀 검증 보고서 |
| [이벤트 로그](D3-G/docs/EVENT_LOG.md) | JSONL 이벤트 스키마 및 이력 관리 |
| [FCM 설정](D3-G/docs/FCM.md) | Android 앱 및 Firebase 연동 |


## 한계 및 개선 방향

- 카메라·얼굴 촬영 조건과 외부 데이터셋에 따라 오탐 및 미탐이 발생할 수 있습니다. 임상적 진단 성능은 검증되지 않았습니다.
- 보드별 모델 처리 속도와 전체 통신·판정·알림 지연은 구분해서 평가해야 합니다.
- 실제 A/B 카메라와 AI-G, Android 앱을 연결한 종단 간 연동, 네트워크 장애 및 재연결, 중복 요청 처리를 실장비에서 추가 검증할 필요가 있습니다.
- 운영 데이터의 보존 정책, 민감한 영상의 접근 제어 및 인증, TLS 적용 등은 배포 환경에서 보완해야 합니다.

---

<div align="center">

**Two_Face | 너의 얼굴은**

Edge AI · Embedded Systems · Computer Vision

</div>
