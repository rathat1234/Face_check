# D3-G 모바일 알림 설정

두 카메라의 판정 상태는 독립적이다. 각 카메라가 마비 의심으로 전환될 때 같은 Android 앱 설치 한 곳에 알림을 보낸다. 같은 상태가 유지되는 동안에는 보내지 않는다. 정상이나 확인 권장으로 내려갔다가 마비 의심으로 재진입하면 새 알림을 보낸다.

## 보드에서 활성화

1. Android 앱에서 알림 권한을 허용하고 등록 완료 후 **FID 복사**를 누른다.
2. 앱과 같은 Firebase 프로젝트에서 Cloud Messaging API를 활성화하고 발송 권한이 있는 서비스 계정을 준비한다. 서비스 계정 JSON은 저장소와 대시보드 경로 밖에 두고 허브 실행 계정만 읽을 수 있도록 한다. Android의 `google-services.json`은 서버 인증에 사용할 수 없다.
3. D3-G 폴더에서 아래 명령을 실행한다. 두 입력값은 셸 명령 이력에 직접 적지 않는다.

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-fcm.txt
read -r -p '서비스 계정 JSON 절대 경로 > ' GOOGLE_APPLICATION_CREDENTIALS
read -r -s -p 'Android 앱 FID > ' D3G_FCM_FID
echo
export GOOGLE_APPLICATION_CREDENTIALS D3G_FCM_FID
python3 main.py
```

기존 MQTT 브로커와 AI-G 연결 설정은 그대로 사용한다. systemd 서비스는 해당 서비스의 보호된 환경 파일에 두 환경변수를 설정한다. 서비스 계정 키, 실제 FID, 판정 이력을 커밋하지 않는다. `D3G_FCM_FID`를 비우고 재시작하면 Firebase SDK 없이도 기존 허브를 실행할 수 있다.

## 확인 방법

- `python3 -m unittest discover -s tests -v`로 모의 전송을 검사한다. SDK 요청 검사는 `requirements-fcm.txt` 설치 시 실행된다. 외부 단말에 테스트 메시지를 보내지 않는다.
- 전송은 [Firebase Admin Python SDK 7.5 이상](https://firebase.google.com/support/release-notes/admin/python)의 [FID 대상 메시지](https://firebase.google.com/docs/cloud-messaging/send/admin-sdk)를 사용한다. 기존 앱의 `risk_alert` 채널을 지정한다. 알림 본문에는 A/B 카메라와 상태 확인 요청만 포함한다.
- `data/events.jsonl`과 `data/notifications.jsonl`을 `device_id`, `event_id`로 연결한다. [로그 필드](EVENT_LOG.md)를 참고한다. 발송 성공은 FCM 요청이 수락됐다는 의미다. 실제 수신은 단말에서 확인해야 한다.

## 실패와 종료

발송 작업자는 최대 32건을 대기시킨다. 큐에서 60초 이상 지연된 요청은 폐기하며 Android 메시지의 FCM 보관 시간도 60초다. SDK HTTP 시간 제한은 8초다. 종료 시 최대 10초간 작업자를 기다린다. 허브는 전송 실패나 결과 미확인 건을 자동으로 재발송하지 않는다.

| `fcm_error` | 확인할 항목 |
|---|---|
| `sdk_unavailable` | 허브를 실행한 Python 환경의 SDK 설치 여부 |
| `send_failed` | 서비스 계정 권한과 경로, 프로젝트 일치 여부, 등록된 FID, 네트워크 |
| `queue_full`, `expired` | 대기열 누적과 네트워크 지연 |
| `queue_error`, `stopped` | 작업자 오류 또는 허브 종료 여부 |

중복 발송 방지를 위해 판정 이벤트를 새로 기록한 경우에만 큐에 넣는다. 판정 로그 저장이 실패하면 해당 알림이 등록되지 않으므로 저장 공간과 실행 계정의 쓰기 권한을 확인한다.
