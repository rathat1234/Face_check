# D3-G 허브 모듈화·리팩토링 및 회귀 검증 보고서

2026-12-16 · 작업 기준 Git `f0b8e34` · 대상은 `D3-G/`이다. 작업 전 Git 변경 사항은 없었다. 커밋과 푸시는 수행하지 않았다.

## 작업 요약

`hub.py`에 모여 있던 기능을 분리하고 `main.py`에서 초기화와 종료를 관리하도록 변경했다. 이후 기능 모듈 8개를 `D3-G/modules/` 패키지로 옮겼다. 실행 명령은 `D3-G`에서 `python3 main.py`다.

| 항목 | 작업 결과 |
|---|---|
| 패키지 구성 | 진입점과 테스트에서 `modules.*`로 가져오고, 패키지 내부에서는 상대 import를 사용한다. 테스트의 모의 객체 경로도 함께 변경했다. |
| 기존 파일 위치 | `config.json`, `params_v6.json`, `index.html`, `data/`는 루트에 유지했다. 작업 디렉터리를 바꿔도 설정·모델·화면 파일을 찾는지 확인했다. |
| 주요 오류 수정 | 판정 결과의 `state` 누락, 빈 AI-G 로그의 0점 처리, MQTT 중복 기록과 종료 시 자원 정리 문제를 수정했다. |
| 판정 결과 비교 | CNN과 랜드마크 점수 조합 10,201개에서 기존 융합 점수·등급·메시지와 복구한 상태 매핑이 기준값과 일치했다. |
| 이동 후 재검증 | Paho MQTT 1.6.1 및 2.2.0에서 각각 15개 테스트가 통과했다. 모의 브로커로 `main.py`와 `hub.py`를 각각 실행해 HTTP 200 응답을 확인했다. |
| 남은 검증 | TOPST·Pi 5·AI-G 실장비, 실제 브라우저 영상 재생과 Linux 서비스 재시작은 확인하지 못했다. 기존에 없던 FCM 발송 및 누적 횟수 기반 상태 전환은 추가하지 않았다. |

## 설치와 실행 방법

D3-G에서 설정한 MQTT 브로커를 먼저 실행한다. Pi 5가 발행할 팀과 장치명, 브로커 주소, HTTP 바인딩, AI-G 접속 대상과 모델 경로, 데이터 디렉터리 쓰기 권한을 확인한다. 운영 환경에는 Python 3, OpenSSH의 `ssh`와 `scp`, 비대화식 SSH 인증, AI-G의 `tcnnapp` 및 m30 모델이 필요하다. 대시보드는 인증 없이 동작하므로 신뢰하는 격리 LAN에서 사용한다.

```sh
# D3-G에서 최초 설치
python3 -m pip install -r requirements.txt

# 실행
python3 main.py
```

- Python 외부 의존성은 기존 `paho-mqtt>=1.6,<3` 하나다. 별도 HTTP 패키지, Firebase SDK 또는 모델 라이브러리를 추가하지 않았다.
- 대시보드는 `http://<D3-G-IP>:8080/`에서 연다. 설정한 `http_port`가 다르면 해당 포트를 사용한다. Ctrl+C 또는 SIGTERM으로 종료한다.
- `python3 hub.py`는 같은 `main()`을 호출한다. 저장소에서 이를 호출하는 별도 서비스나 실행 스크립트는 발견되지 않았다. 보드에만 설치된 서비스는 확인하지 못했다.
- `python3 server.py`는 이전 Pi 5 SCP 및 POST 전용 모드로 같은 진입점에 위임한다. 기존 HOST 기본값 127.0.0.1과 8080 포트를 유지했다. 두 모드는 같은 포트에서 동시에 실행하지 않는다. MQTT 허브를 사용할 때 별도 서버 실행은 필요 없다.
- 자동 검사 명령은 D3-G에서 `python3 -m unittest discover -s tests -v`와 `python3 -m compileall -q .`이다. 테스트는 임시 디렉터리와 루프백을 사용한다. 실제 사용자 알림, 보드 접속, 운영 데이터 쓰기는 없다.

## 변경 전 구조와 분석

```text
D3-G/
├── .gitignore
├── README.txt
├── config.json
├── params_v6.json
├── requirements.txt
├── common.py
├── hub.py
├── aig_link.py
├── judge_link.py
├── server.py
├── index.html
└── data/
    ├── events.jsonl
    └── status.json
```

| 원본 | 주요 함수와 역할 |
|---|---|
| common.py | import 시 설정을 읽고 TEAM을 결정했다. topic, pack, unpack은 경로와 JSON 변환을, connect는 Paho 초기화·재연결·구독을 맡았다. |
| hub.py | main이 MQTT 루프, 데몬 추론 작업자, 스레드형 HTTP 서버를 시작했다. on_mqtt와 receive_sample이 메시지를 분기하고 두 패킷을 결합했다. inference_worker와 analyze_sample이 AI-G를 호출하고 결과를 파일에 저장했다. |
| hub.py의 상태 및 HTTP | initial_status, now_iso, camera_label, camera_status_path, read_status, write_status가 파일을 관리했다. update_observation, observation_metrics, camera_connection, analysis_is_current는 재실과 유효 시간을 관리했다. Handler의 do_GET, send_json, send_camera_stream과 recent_frame이 화면을 갱신했다. |
| aig_link.py | AIGLink.check는 선택적 모델 확인, infer는 파일 전송과 원격 실행·정리, cnn_from_log는 클래스별 신뢰도 해석을 맡았다. check는 기존 시작 경로에서도 자동 실행되지 않았다. |
| judge_link.py | _logit, calculate_score, classify_score, judge가 v6 융합 점수와 등급을 산출했다. |
| server.py | 별도 프로토타입 서버였다. encode_json, Handler의 GET·HEAD·POST, 파일 허용 범위 검사, 임시 파일 교체로 루트 status.json을 처리했다. 허브와 HTTP 구현 일부가 중복됐다. |
| index.html | renderAnalysis, renderCameraB, renderCameraMetrics, render와 tick이 상태·영상·추세를 표시한다. loadEvents와 renderEvents, simulate, 모드 전환 및 CSV 다운로드도 포함한다. |
| 설정·데이터·문서 | config.json은 연결과 시간·크기 설정, params_v6.json은 모델 파라미터다. data는 기존 운영 형식의 상태와 이벤트 예시다. requirements.txt는 Paho 범위, .gitignore는 생성물 제외 규칙이며 기존 README.txt는 프로토타입 중심이었다. |

기존 전역 객체에는 CONFIG, AIG, 경로, 카메라 이름, 관측·연결·최신 프레임 사전, 미완성 샘플·대기 분석 사전, 이벤트 큐, 두 RLock, 프레임 Condition, 프레임 저장 시각이 있었다. Paho 네트워크 스레드가 파일도 쓰고, 한 작업자가 SSH를 기다리며, HTTP 요청별 스레드가 같은 상태를 읽었다. asyncio나 AI-G 비동기 응답 채널은 없었다. 실행에 쓰이지 않던 내부 analysis 종류 필드와 중복된 큐·사전 관리, 전역 초기화를 정리했다. 별도 진단용 check와 기존 SCP/POST 기능은 보존했다.

## 변경 후 구조와 파일별 책임

```text
D3-G/
├── .gitignore
├── README.txt
├── REFACTORING.md
├── config.json
├── params_v6.json
├── requirements.txt
├── main.py
├── hub.py
├── server.py
├── modules/
│   ├── __init__.py
│   ├── config_loader.py
│   ├── mqtt_client.py
│   ├── inference.py
│   ├── aig_link.py
│   ├── judge_link.py
│   ├── state_manager.py
│   ├── logger.py
│   └── dashboard.py
├── index.html
├── data/
│   ├── events.jsonl
│   └── status.json
└── tests/
    ├── test_core.py
    └── test_integration.py
```

| 파일 | 구분 | 역할과 주요 함수 |
|---|---|---|
| main.py | 신규 | main, run이 초기화, 의존성 주입, 신호 처리, ExitStack을 통한 역순 종료를 담당한다. |
| hub.py, server.py | 수정 | 기존 명령 호환용으로 main에 위임한다. |
| common.py | 제거 | 설정은 config_loader.py로, MQTT 코드는 mqtt_client.py로 옮겼다. 저장소 내부에 남은 import는 없다. |
| `modules/__init__.py` | 신규 | 기능 모듈 패키지의 공통 ROOT를 D3-G로 정의한다. 설정·모델·웹 파일은 기존 위치에서 읽는다. |
| modules/config_loader.py | 신규 | load_config, _validate_names, _number가 설정을 검증하고 경로와 수치를 정규화한다. |
| modules/mqtt_client.py | 신규 | connect, _start_loop, disconnect, Receiver.receive, _event, _pair가 연결, 토픽 분기, 재전송과 UUID 조립을 관리한다. |
| modules/inference.py | 신규 | InferenceWorker.submit, _run, _analyze, _failed, close가 직렬 처리와 결과·오류 반영을 담당한다. |
| modules/aig_link.py | 이동·수정 | AIGLink.check, infer, cnn_from_log, _run, close가 SSH/SCP 실행과 시간 제한, 정리를 맡는다. |
| modules/judge_link.py | 이동·수정 | load_params로 검증 후 캐시한다. 기존 calculate_score, classify_score, judge와 누락됐던 state를 제공한다. |
| modules/state_manager.py | 신규 | StateManager.receive, _update_observation, is_current, snapshot, receive_frame, wait_frame이 관측과 상태·영상 동기화를 맡는다. |
| modules/logger.py | 신규 | StatusStore.read, write, recent_events와 initial_status, now_iso가 상태 파일과 JSONL을 관리한다. |
| modules/dashboard.py | 신규 | Dashboard.serve와 FileHandler, Handler, LegacyHandler가 공통 파일·JSON 응답 및 각 모드의 HTTP 계약을 구현한다. |
| tests/test_core.py, tests/test_integration.py | 신규 | 판정 기준값과 오류·동시성 회귀, 로컬 MQTT/HTTP 통합 및 종료 검사다. |
| README.txt, REFACTORING.md | 수정, 신규 | 실행 안내와 본 검증 보고서다. |
| index.html, config.json, params_v6.json, requirements.txt, .gitignore, data/* | 유지 | Git 변경 없음. 기존 디자인, 설정, 파라미터, 운영 기록을 유지했다. |

## 의존 관계와 실행 흐름

```text
hub.py / server.py → main.py
main.py → config_loader, logger, state_manager, mqtt_client, inference,
          aig_link, judge_link, dashboard
mqtt_client → state_manager → logger
inference → state_manager, logger, aig_link, judge_link
config_loader, judge_link, dashboard → modules.ROOT
```

1. main이 설정·v6 계수를 검사하고 저장소, 상태 관리자, AI-G 링크, 작업자와 수신기를 구성한다. HTTP 포트를 확보하고 작업자와 Paho 루프를 시작한다. Receiver에 submit 콜백을, Dashboard에 상태 관리자를 전달한다.
2. `{team}/{pi_name 또는 pi_b_name}/{frame,status,event,result,diagram}`을 연결할 때마다 QoS 1로 구독한다. 기존 클라이언트 ID, keepalive 20초, 초기 5회 시도, 재연결 1~10초, `{team}/hub/status`의 retained QoS 1 유언과 종료 발행을 유지한다. A와 B 이름이 같으면 B를 비활성화한다.
3. frame은 JPEG 시작·끝 표식을 확인하고 카메라별 대기자를 깨운다. 기존처럼 A만 5초 간격으로 captures/frames에 저장한다. status는 연결·얼굴 여부에 따라 offline, fail, idle, active를 기록하고 같은 재실의 normal, risk, fail은 유지한다. enter와 leave는 active와 idle을 기록한다. 이전 재실의 leave는 무시한다. 관측이 만료되면 지표와 영상은 대기 상태가 되며 상태 파일의 수정 시각이 만료되면 offline을 반환한다.
4. result의 소문자 UUID 32자리와 diagram의 첫 16바이트를 카메라별로 매칭한다. 이후 PNG 서명을 확인한다. 두 패킷의 순서는 자유다. 이미지 디코딩은 원래처럼 AI-G가 맡는다. 대기 중인 같은 카메라의 요청은 최신 완성본으로 교체한다. 작업자는 통신 중 상태 잠금을 풀고 요청 전후에 재실과 heartbeat를 확인한다.
5. 요청 파일명은 A/B 접두어와 UUID로 구분한다. 기존 SCP, SSH, 640×640 tcnnapp 및 class/score 형식을 사용한다. 1번과 2번 클래스의 최대 신뢰도를 사용하고 기준 미만이면 CNN 0을 반환한다. 그 외에는 기존 비율과 logit 융합식을 사용한다. 등급은 반올림 전 low/high와 비교하고 화면 점수는 100배 후 반올림한다. normal은 normal, check와 suspect는 risk다. suspect만 ‘발송 대상(미연동)’으로 표시한다.
6. 상태와 로그 쓰기를 RLock으로 직렬화한다. 상태는 임시 파일 교체로 저장한다. status.json과 status_b.json, 공통 events.jsonl의 camera A/B, captures/diagrams의 기존 파일명과 URL을 유지한다. 기존처럼 입장·퇴장과 각각의 완료·실패 판정을 기록한다. 같은 등급이어도 다른 UUID의 판정은 기록한다. 일반 heartbeat만으로 로그를 추가하지 않는다.
7. GET /api/status, /api/events, /api/camera.mjpg, /api/camera-b.mjpg, /captures/ 이하 파일과 /, /index.html을 제공한다. 화면은 2초마다 상태와 최근 로그를 읽는다. 종료 시 MQTT 오프라인 발행을 확인하고 네트워크 루프를 중단한다. 대기 요청을 비우고 실행 중인 로컬 프로세스를 중단한 뒤 작업자를 join한다. 프레임 대기자를 깨우고 HTTP 소켓과 요청 스레드를 닫는다. 원격 파일 정리는 최대 6초 대기하며 네트워크 단절 시 실패할 수 있다.

## 발견한 문제와 수정 근거

| 문제 | 원인과 조치 |
|---|---|
| 정상 추론도 fail로 처리 | 수정 전 모의 추론에서 `KeyError('state')`를 재현했다. judge에서 state가 빠진 뒤 hub가 계속 참조했다. 변경 전 이력, Pi 5 참조 구현, 저장된 137행 중 normal/normal 55건, risk/check 9건, risk/suspect 17건을 대조해 원래 매핑을 복구했다. 나머지는 active 26건, idle 27건, fail 3건이었다. |
| 빈 AI-G 로그가 정상적인 저신뢰 점수처럼 처리 | 빈 로그에서도 (0.0, 양쪽 클래스 0)이 나와 실패 검사가 작동하지 않았다. 대상 클래스가 없으면 fail로 보낸다. cat이 가리던 tcnnapp 종료 코드를 SSH에 전달하고 전송·실행 실패와 비유한 입력을 구분한다. 정상 로그의 점수식은 유지했다. |
| 중복 및 미완성 패킷 누적 | 같은 enter ID를 두 번 보내면 두 줄이 생성됐다. 카메라별 최근 이벤트·분석 ID 합계 1,024개를 메모리에 보관한다. 한쪽만 도착한 샘플은 카메라별 16개까지 보관하고 넘치면 가장 오래된 항목을 경고와 함께 제거한다. 초과 이미지는 바이트를 보관하지 않고 쌍이 완성되면 fail 처리한다. 두 한도는 이번에 정한 내부 자원 제한이다. 재시작, 보관 한도 초과 또는 ID 없는 이벤트의 영구 중복 제거는 보장하지 않는다. |
| 설정을 읽기만 해도 파일과 작업 폴더 생성 | 설정·모델 로딩 및 폴더 생성을 실행 시점으로 옮겼다. 기존 절대 경로만 사용하던 문제를 수정해 data_dir가 있으면 설정 파일 기준으로 해석하고 누락 시 종전 절대 경로를 사용한다. 현 설정의 data는 D3-G/data다. 종전 배포 위치가 /root/two_face/Face_check/D3-G와 다른 경우 기존 절대 경로와 달라질 수 있으므로 운영 전 확인한다. 파일을 이동하지 않았다. |
| 데몬 작업자와 소켓이 남을 가능성 | 기존 무한 대기 큐와 종료 순서를 개선했다. 초기화 실패도 역순 정리하며 Ctrl+C와 SIGTERM을 처리한다. Paho 1.6의 loop_start 성공 반환 None 및 2.x의 성공 코드 모두 허용한다. |
| HTTP 오류와 데이터 경합 | 쓰기 중 읽기, 손상된 JSONL 한 줄로 인한 전체 조회 실패, HEAD와 캡처 경로 허용 범위 문제를 수정했다. 잠금 안에서 스냅샷을 만들고 최근 100행 중 손상된 행은 경고 후 건너뛴다. 허용한 정적 파일만 제공한다. |
| 설정·수신 오류 진단 및 중복 구현 | 숫자 범위, 토픽 구성, JSON 객체, 카메라 이름과 UUID를 검증한다. MQTT 콜백과 추론 작업자에서 예외 원인을 기록한다. 공통 파일 응답 로직과 상태 쓰기를 통합했다. |

## 검증 결과

Windows의 CPython 3.12.14에서 Paho 1.6.1과 2.2.0으로 각각 15개 자동 테스트가 모두 통과했다. 외부 장치 대신 사용한 구성요소가 있는 행은 MOCK PASS로 구분했다. 아래에는 자동 테스트 외에 작업 중 별도로 실행한 검사도 포함했다.

| 기능 | 검증 방법 | 기대 결과 | 실제 결과 | 검증 상태 | 비고 |
|------|-----------|-----------|-----------|-----------|------|
| 문법·의존 관계 | compileall, AST 그래프 순회, Ruff E4/E7/E9/F/I/B/C90 | 문법·미정의 참조·순환 오류 없음 | 14개 Python 파일 검사 통과 | PASS | Ruff는 개발 검사에만 사용 |
| import와 경로 | 설정과 모델 파일 없는 임시 복사본에서 진입점과 modules 패키지 import | import 시 파일 생성이나 스레드 시작 없음 | data 미생성, 주 스레드만 존재 | PASS | 실제 설정과 모델 로딩 별도 확인 |
| 설정 오류 | 누락·잘못된 JSON·포트·시간·신뢰도·토픽 및 상대 경로 | 잘못된 설정 거절, 경로 정상화 | 예외와 경로 일치, 동일 카메라 B 비활성화 | PASS | 임시 파일 |
| 판정식 회귀 | 수정 전후 CNN과 landmark 각각 0~1의 0.01 간격 전수 대조 | 융합값·점수·등급·메시지와 과거 state 일치 | 10,201개 조합의 전체 해시 동일 | PASS | 아래 기준값 참고 |
| 등급 경계 | low/high와 0.5, 0.2 입력 검사 | 등호에서 상위 등급, 반올림 전 분기 | check, suspect 및 표시 48점인 normal 확인 | PASS | 테스트 기대값 수정 후 재실행 |
| 클래스 로그 | 24%, 25%, 반복 클래스, 빈 로그 | 기존 저신뢰 처리, 최댓값 사용, 빈 로그 구분 | CNN 0, 1, 0.8, 결과 없음 확인 | PASS | 문자열 파서 직접 실행 |
| 실행 명령 호환 | 임시 복사본에서 main.py 및 hub.py를 별도 프로세스로 실행 | 연결·구독 후 상태 응답 | 두 실행 모두 HTTP 200, offline | MOCK PASS | Python 실행 파일 사용, 루프백 브로커 |
| 초기 연결 실패 | Paho 연결 예외 주입 | 5회 후 정리 | 5회 연결, 4회 대기, disconnect 및 loop_stop | MOCK PASS | 실제 대기 생략 |
| MQTT 재접속과 종료 | 실제 Paho와 로컬 테스트 브로커 간 TCP 단절·재연결 | 두 연결에서 10개 토픽 구독, 종료 발행 | 유언, QoS 1 재구독, retained offline, PUBACK, DISCONNECT 확인 | MOCK PASS | 1.6.1과 2.2.0 |
| 이진 메시지·순서·누락 | 같은 UUID로 A/B 역순 조립, 불량 JPEG·PNG·JSON, 미완성 샘플 입력 | 카메라별 한 번만 결합, 불량 제외 | 요청 ID·이미지 일치, 미완성 16개 이내 | MOCK PASS | 더미 바이트, 실제 디코딩 제외 |
| 상태 전환·복구 | heartbeat, 입퇴장, 재실, 시각 경과와 복귀 | 기존 offline, fail, idle, active 순서 유지 | 수정 전 순서와 일치, 지표·영상 만료와 복귀 확인 | MOCK PASS | 가상 시각 포함 |
| 지연 응답과 최신 대기 | 추론 중 leave 후 응답, B 대기 2개 교체 | 퇴장 상태 유지, B 최신 요청만 실행 | 이전 결과 무시, 마지막 UUID 반영 | MOCK PASS | 실제로는 AI-G 직렬 호출 |
| AI-G 전송과 오류 | SSH/SCP 응답 대체, 전송·실행 오류, 빈 로그, 지연·통신 실패 | 요청 경로 일치, fail과 이후 복구 | 파일명·정리 호출, 실패 5회 후 risk 복구 확인 | MOCK PASS | NPU 미사용 |
| 프로세스 중단 | 로컬 Python 자식 프로세스에 시간 초과·종료 요청 | 대기 프로세스 회수 | TimeoutError와 InterruptedError 후 회수 | PASS | SSH 자체는 미실행 |
| JSONL·손상 복구 | 임시 파일 101건, 손상 행과 잘못된 상태 파일 | 최근 100행 제한, 유효 기록 유지 | 정상 100행 및 손상 추가 후 99행, offline 대체 확인 | PASS | 임시 파일 잔류 없음 |
| 동시 접근·이벤트 중복 | 6스레드로 A/B 중복 포함 240회 수신, 동시 조회 240회 | 120개 고유 행 | 120행, 카메라와 ID 조합 모두 고유 | MOCK PASS | 추가 부하 검사 |
| 상태 유지 중 새 분석 | 서로 다른 UUID로 check 2건 전송 | 두 결과 모두 기록 | risk/check 2건, 미발송 표시 | MOCK PASS | 기존 분석별 기록 유지 |
| 웹과 전체 흐름 | MQTT 패킷부터 SSH 실행 대체, 실제 HTTP GET 및 MJPEG 수신 | A/B 상태·이벤트·도식·영상 일치 | 두 카메라의 경로·바이트 일치, A 프레임만 저장 | MOCK PASS | 실제 클라이언트와 소켓 사용 |
| UI 스크립트 | 기존 HTML을 Node 모의 DOM과 fetch로 실행 | 두 점수, 체류·깜박임, 로그·CSV·시연 모드 | 표시 값, 영상 URL, 2초 주기 및 CSV 내용 확인 | MOCK PASS | 별도 검사, 브라우저 렌더링 제외 |
| 이전 SCP/POST 서버 | 임시 루트로 HTTP POST 및 GET | 잘못된 상태 거절, 정상 저장·조회 | 400, 200, warning 재조회 성공 | PASS | SCP 자체는 제외 |
| 종료와 자원 | 통합 실행 중 SIGINT 처리 유도 | 종료 발행, 소켓·스레드 종료 | 반환 0, 기존 신호 처리 복원, 잔여 스레드와 열린 HTTP 포트 없음 | MOCK PASS | 모의 브로커, 실제 종료 코드 실행 |
| 알림 대상 표시 | normal, check, suspect 입력 | suspect만 대상 표시 | 미발송 및 발송 대상(미연동) 일치 | MOCK PASS | 실제 알림 0건 |
| Firebase 초기화·FCM 발송 및 재시도 | D3-G 구현 여부 확인 | 발송 모듈이 있어야 검증 가능 | 구현 없음 | NOT TESTED | 발송 Mock을 임의로 추가하지 않음 |
| TOPST, Pi 5, Mosquitto, AI-G NPU | 실보드 종단 간 시험 | 카메라·추론·로그 일치 | 이 환경에서 장비 연동 시험 불가 | BLOCKED | 실장비 검증 필요 |
| 실제 브라우저·Linux 서비스 | 장시간 영상 재생, 서비스 SIGTERM·재시작 | 실제 배포 환경에서 정상 복구 | 수행하지 않음 | NOT TESTED | Ctrl+C 처리 경로만 통합 검사 |

수정 전에는 현행 judge의 점수·등급·메시지와 state가 있던 이전 구현을 결합해 비교 기준을 기록했다. 같은 환경에서 반올림 전 전체 결과의 SHA-256은 전후 모두 `3c616ac0a2b6aa8d69df4528164906c5877c42f063bdd9d75cc5109a289a94bc`였다. 저장된 자동 검사는 플랫폼 수학 라이브러리의 미세한 차이를 고려하여 융합값을 소수점 10자리로 비교하며 state는 별도로 검사한다. check 테스트의 첫 입력은 실제로 0.479411로 low 0.479843보다 작았다. 해당 입력의 normal을 독립 검증하고 check에는 0.547086 입력 결과를 사용했다.

## 미구현 범위와 운영 전 권장 사항

- 저장소 최상위 README의 누적 횟수·히스테리시스, 위험도별 요청 주기, 전환 전용 일자별 로그, FCM 자동 발송·쿨다운·재시도는 D3-G 기존 구현에 없다. 별도 Android 수신 앱은 D3-G 발송 기능을 제공하지 않는다. 정책을 추가하지 않았다.
- Pi 5는 seq를 보내지만 기존 허브는 순서 제어나 결측 복구에 사용하지 않는다. UUID가 매칭 기준이다. 병렬 AI-G 응답 재정렬·응답 ID 프로토콜도 없다. 항목 순서가 뒤바뀐 MQTT 조립과 재실이 끝난 뒤의 지연 응답을 검증했다.
- 실제 보드에서 배포 경로, 쓰기 권한, SSH 인증, 모델 경로와 tcnnapp의 종료 코드·실제 출력, 네트워크 단절 후 원격 파일 정리를 확인한다. 특히 빈 출력과 정상적인 저신뢰 출력이 구별되는지 확인한다.
- 두 카메라 실영상 재생과 heartbeat 시간, 상태 및 도식의 대응, 브로커 재시작, Linux SIGTERM, 디스크 부족과 장시간 부하를 점검한다. 기존 파일 구조상 상태 교체와 JSONL 추가는 각각 별도 쓰기여서 전원 차단 시 두 파일의 동시 반영을 보장하지 않는다. 로그 보존 기간과 메모리 한도는 실측 후 결정하는 것이 좋다.
