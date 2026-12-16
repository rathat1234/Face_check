Two_Face D3-G MQTT hub

FILES TO RUN ON D3-G
- hub.py: subscribes to Pi 5 MQTT status/events, calls AI-G, stores results, serves the dashboard.
- common.py: MQTT connection, topic, and JSON helpers.
- aig_link.py: SSH/SCP link to AI-G tcnnapp and the m30 model.
- judge_link.py + params_v6.json: existing v6 score fusion and thresholds.
- config.json: broker, topic prefix, ports, AI-G address/model, and local data directory.
- index.html: existing dashboard.

SETUP ON D3-G
1. Install Mosquitto and start its broker service. Keep the broker reachable on port 1883.
2. Install Python package: `python3 -m pip install -r requirements.txt`. Pi 5 also needs `paho-mqtt` for `pi_prepare.py`.
3. Edit config.json. If Mosquitto runs on this D3-G, broker can stay 127.0.0.1. Set `aig` to the AI-G SSH address and confirm `aig_model` points to the m30 model directory.
4. Copy this D3-G directory to the board with its files intact. Keep `params_v6.json` beside `judge_link.py`.
5. Start the service: `python3 hub.py` (or `python3 server.py`). The dashboard is at `http://D3-G-IP:8080`.

START ON PI 5
Run the existing final_v6/pi_prepare.py with the D3-G broker address:
`python3 pi_prepare.py --camera 0 --broker <D3-G-IP> --prefix twoface --cam pi5`

MESSAGE AND FILE FLOW
Pi 5 publishes `twoface/pi5/status` and `twoface/pi5/event`. The event JSON contains the 640×640 `diagram_png` as Base64 plus `landmark_score`; MQTT does not carry a PC/D3 filesystem path. D3-G hub decodes the diagram, temporarily stages it under `data/incoming/` for SCP to AI-G, then stores the displayed diagram at `data/captures/<event_id>.png`. Latest dashboard state is `data/status.json`; inference history is appended to `data/events.jsonl`.

AI-G must be reachable from D3-G by SSH, with key-based login configured, `tcnnapp` installed, and the m30 model at the configured path. The dashboard shows current results; this prototype does not send SMS and is not a medical diagnostic device.
