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
