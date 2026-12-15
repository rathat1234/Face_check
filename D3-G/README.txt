Two_Face D3-G 대시보드 프로토타입

D3-G의 D3-G/ 디렉터리에서 서버를 실행합니다.

    HOST=0.0.0.0 python3 server.py

서버는 인증 없이 동작하므로 신뢰할 수 있는 격리된 LAN에서 사용합니다.
HOST를 생략하면 127.0.0.1에서만 접속할 수 있습니다.

브라우저에서 http://D3-G-IP:8080 을 엽니다. D3-G-IP는 보드의 LAN IP 주소로 바꿉니다.
웹페이지는 실시간 모드에서 2초마다 GET /api/status를 호출합니다.

Pi 5에서 pi5_live.py를 실행할 때 기존 --aig 또는 --onnx 인수에 다음 옵션을 추가합니다.

    --d3g user@D3-G-IP:/absolute/path/to/Face_check/D3-G

경로는 D3-G 보드에서 실행 중인 server.py가 들어 있는 디렉터리입니다. Pi 5는 SSH 키로 접속해서
해당 디렉터리에 쓸 수 있어야 합니다. pi5_live.py는 상태 JSON과 추론 도식 JPG를 SCP로 복사합니다.
웹서버는 같은 위치의 status.json과 captures/live_0.jpg~live_9.jpg를 읽어 화면에 표시합니다.

다음 명령을 서버와 통신할 수 있는 PC의 Face_check 디렉터리에서 실행하면 예시 데이터를 보낼 수 있습니다.

    curl --fail-with-body -H 'Content-Type: application/json' --data-binary @D3-G/status.example.json http://D3-G-IP:8080/api/status

POST /api/status는 status.example.json 형식의 UTF-8 JSON 객체를 받습니다(최대 64 KiB).
state는 normal/warning/risk/idle/fail/offline 중 하나이며, score는 0~100이고 미측정 값은 null을 사용합니다.
판정 검증 결과는 verify_status, pi5_score, aig_score와 최종 점수인 score를 표시합니다.
verify_status 값은 not_requested(미요청), pending(대기), running(검증 중), completed(완료), failed(실패)입니다.
검출기 신뢰도를 뇌졸중 확률로 해석하지 마세요. 추론 이미지를 표시하려면 D3-G의 captures/에
고유한 파일명으로 저장한 뒤 image_url에 /captures/파일명 경로를 보냅니다.

서버는 최신 데이터를 status.json에 원자적으로 저장합니다. 기존 로컬 프로그램에서도
임시 파일을 쓴 뒤 os.replace를 사용해 status.json을 갱신할 수 있습니다.
15초 동안 상태가 갱신되지 않으면 웹페이지에서 연결 끊김으로 표시합니다.
index.html을 브라우저에서 파일로 직접 열면 시연 모드로 시작합니다.
CSV에는 현재 브라우저 세션에서 표시한 상태 전환이 들어갑니다.
