"""D3-G hub: MQTT Pi receiver, AI-G m30 link, state/event storage and dashboard server."""
import base64
import json
import queue
import re
import threading
import time
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from aig_link import AIGLink
from common import CONFIG, ROOT, TEAM, connect, topic, unpack
from judge_link import judge

DATA = Path("/root/two_face/Face_check/D3-G/data").resolve()
CAPTURES = DATA / "captures"
STATUS_PATH = DATA / "status.json"
EVENTS_PATH = DATA / "events.jsonl"
CAPTURES.mkdir(parents=True, exist_ok=True)
DATA.mkdir(parents=True, exist_ok=True)
LOCK = threading.RLock()
EVENT_QUEUE = queue.Queue(maxsize=int(CONFIG.get("queue_size", 16)))
PI_NAME = CONFIG.get("pi_name", "cam1")
LAST_PI_MESSAGE = 0.0
PI_ONLINE = False
CAMERA_INFO = {}
OBSERVATION = None
SEEN_IDS = set()
PENDING_SAMPLES = {}
SAMPLE_LOCK = threading.RLock()
AIG = AIGLink(CONFIG["aig"], CONFIG["aig_model"], DATA / "incoming",
              timeout=int(CONFIG.get("aig_timeout_sec", 35)),
              min_conf=float(CONFIG.get("min_cnn_conf", 0.25)))

# 파일 전역 변수
last_frame_save = 0.0
FRAME_SAVE_INTERVAL = 5.0  # 초
HEARTBEAT_TIMEOUT = float(CONFIG.get("heartbeat_timeout_sec", 12))
FRAME_READY = threading.Condition()
LATEST_FRAME = None

try:
    for line in EVENTS_PATH.read_text(encoding="utf-8").splitlines()[-2000:]:
        saved_event = json.loads(line)
        if saved_event.get("event_id"):
            SEEN_IDS.add(str(saved_event["event_id"]))
except (OSError, ValueError):
    pass


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def initial_status(state="offline", message="Pi 5 데이터 대기 중"):
    return {"state": state, "face_detected": False, "score": None,
            "blink_count": None, "dwell_sec": None, "latency_sec": None,
            "image_url": None, "alert_status": "미연동", "message": message,
            "timestamp": now_iso(),
            "devices": {"d3g": "연결", "aig": "미확인", "camera": "미확인", "sms": "미연동"}}


def read_status():
    with LOCK:
        try:
            if time.time() - STATUS_PATH.stat().st_mtime > HEARTBEAT_TIMEOUT:
                return initial_status("offline", "Pi 5 MQTT heartbeat 시간 초과")
            value = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("status must be an object")
            return value
        except (OSError, ValueError, json.JSONDecodeError):
            return initial_status()


def write_status(value, log_event=False):
    with LOCK:
        value["timestamp"] = value.get("timestamp") or now_iso()
        tmp = STATUS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        tmp.replace(STATUS_PATH)
        if log_event:
            with EVENTS_PATH.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"received_at": now_iso(), **value}, ensure_ascii=False) + "\n")

def update_observation(message, face_detected, *, leave_event=False):
    global OBSERVATION

    presence_id = message.get("presence_id")
    now = time.monotonic()
    with LOCK:
        previous_id = OBSERVATION["presence_id"] if OBSERVATION else None
        new_presence = (
            previous_id is not None and presence_id is not None and previous_id != presence_id
        )
        if not face_detected:
            if not (leave_event and new_presence):
                OBSERVATION = None
            return

        if (
            OBSERVATION is None
            or new_presence
            or now - OBSERVATION["last_seen"] >= HEARTBEAT_TIMEOUT
        ):
            OBSERVATION = {"started_at": now, "presence_id": None, "blink_count": None}
        OBSERVATION["last_seen"] = now
        if presence_id is not None:
            OBSERVATION["presence_id"] = presence_id
        blink_count = message.get("blink_count")
        if type(blink_count) is int and blink_count >= 0:
            OBSERVATION["blink_count"] = blink_count

def receive_sample(kind, payload):
    if kind == "result":
        result = unpack(payload)

        if not isinstance(result, dict):
            raise ValueError("Invalid result JSON")

        sample_id = str(result.get("id") or "")

        if not sample_id:
            raise ValueError("Result ID missing")

        with SAMPLE_LOCK:
            sample = PENDING_SAMPLES.setdefault(sample_id, {})
            sample["result"] = result

    elif kind == "diagram":
        if len(payload) < 17:
            raise ValueError("Invalid diagram payload")

        sample_id = payload[:16].hex()
        png_data = payload[16:]

        if not png_data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Invalid PNG payload")

        with SAMPLE_LOCK:
            sample = PENDING_SAMPLES.setdefault(sample_id, {})
            sample["diagram"] = png_data

    else:
        return

    with SAMPLE_LOCK:
        sample = PENDING_SAMPLES.get(sample_id)

        if not sample or "result" not in sample or "diagram" not in sample:
            return

        result = sample["result"]
        diagram = sample["diagram"]
        del PENDING_SAMPLES[sample_id]

    event = {
        "kind": "analysis",
        "event_id": sample_id,
        "landmark_score": result.get("landmark_score"),
        "diagram_png": base64.b64encode(diagram).decode("ascii"),
        "result": result,
    }

    try:
        EVENT_QUEUE.put_nowait(event)
        print(f"[MQTT] Result + Diagram paired: {sample_id}")
    except queue.Full:
        print(f"[MQTT] event queue full: {sample_id}")

def on_mqtt(topic_name, payload):
    global LAST_PI_MESSAGE, PI_ONLINE, CAMERA_INFO, last_frame_save, LATEST_FRAME

    parts = topic_name.split("/")

    if len(parts) != 3 or parts[0] != TEAM or parts[1] != PI_NAME:
        return

    kind = parts[2]
    LAST_PI_MESSAGE = time.time()

    # FRAME: JPEG 바이너리
    if kind == "frame":
        if not payload.startswith(b"\xff\xd8") or not payload.endswith(b"\xff\xd9"):
            return
        now = time.monotonic()
        with FRAME_READY:
            LATEST_FRAME = (now, payload)
            FRAME_READY.notify_all()

        if now - last_frame_save < FRAME_SAVE_INTERVAL:
            return

        last_frame_save = now

        frame_dir = CAPTURES / "frames"
        try:
            frame_dir.mkdir(parents=True, exist_ok=True)
            frame_path = frame_dir / f"frame_{time.time_ns()}.jpg"
            frame_path.write_bytes(payload)
        except OSError as error:
            print(f"[MQTT] 카메라 프레임 저장 실패: {error}")
        return

    # DIAGRAM: UUID 16 bytes + PNG
    if kind == "diagram":
        receive_sample("diagram", payload)
        return

    # RESULT: JSON
    if kind == "result":
        receive_sample("result", payload)
        return

    # STATUS / EVENT: JSON
    message = unpack(payload)

    if not isinstance(message, dict):
        print(f"[MQTT] invalid JSON on {topic_name}")
        return

    if kind == "status":
        PI_ONLINE = bool(message.get("online"))
        CAMERA_INFO = message

        with LOCK:
            current = read_status()

            current["timestamp"] = now_iso()
            current["face_detected"] = bool(
                message.get("face_detected", False)
            )
            update_observation(message, PI_ONLINE and current["face_detected"])
            current["presence_id"] = message.get("presence_id")
            current["state"] = message.get("state", "idle")

            current.setdefault("devices", {})
            current["devices"]["camera"] = (
                "연결" if message.get("camera") else "연결 끊김"
            )
            current["devices"]["d3g"] = "연결"

            current["message"] = (
                "얼굴 감지 중"
                if current["face_detected"]
                else "카메라 연결 · 얼굴 대기 중"
            )

            if not PI_ONLINE:
                current = initial_status("offline", "Pi 5 연결 종료")
                current["devices"]["camera"] = "연결 끊김"

            write_status(current)

    elif kind == "event":
        event_kind = message.get("kind")

        print(f"[MQTT] event: {event_kind}")

        if event_kind in ("enter", "leave"):
            update_observation(message, event_kind == "enter", leave_event=event_kind == "leave")
            try:
                EVENT_QUEUE.put_nowait(message)
            except queue.Full:
                print("[MQTT] event queue full")

def handle_event(event):
    global PI_ONLINE
    kind = event.get("kind")
    event_id = str(event.get("event_id") or f"pi5-{int(time.time() * 1000)}")
    if kind == "leave":
        status = initial_status("idle", "얼굴 없음 · 대기 중")
        status["devices"].update({"camera": "연결" if PI_ONLINE else "연결 끊김", "aig": "대기"})
        status["event_id"] = event_id
        write_status(status, log_event=True)
        return

    if kind == "enter":
        status = read_status()
        status["state"] = "active"
        status["face_detected"] = True
        status["message"] = "얼굴 감지"
        status["event_id"] = event_id
        status["presence_id"] = event.get("presence_id")
        write_status(status, log_event=True)
        return
    
    if kind == "final":
        print("[DEBUG] FINAL branch entered")
        print("[DEBUG] CAPTURES:", CAPTURES)
        final = event.get("status")
        encoded = event.get("diagram_png")
        if not isinstance(final, dict) or not encoded:
            raise ValueError("final event requires status and diagram_png")
        image_bytes = base64.b64decode(encoded, validate=True)
        if len(image_bytes) > int(CONFIG.get("max_image_bytes", 8_000_000)):
            raise ValueError("diagram image exceeds max_image_bytes")
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", event_id)[:96] or "event"
        image_name = f"{safe_id}.png"
        diagram_dir = CAPTURES / "diagrams"
        diagram_dir.mkdir(parents=True, exist_ok=True)
        (diagram_dir / image_name).write_bytes(image_bytes)
        status = dict(final)
        status.update({"event_id": event_id, "image_url": f"/captures/diagrams/{image_name}", "timestamp": now_iso()})
        status.setdefault("devices", {})["d3g"] = "연결"
        status["devices"]["camera"] = "연결" if PI_ONLINE else "연결 끊김"
        write_status(status, log_event=True)
        return

    encoded = event.get("diagram_png") or event.get("diagram_jpg")
    landmark = event.get("landmark_score")
    if not encoded or landmark is None:
        raise ValueError("MQTT event requires diagram_png and landmark_score")
    image_bytes = base64.b64decode(encoded, validate=True)
    if len(image_bytes) > int(CONFIG.get("max_image_bytes", 2_000_000)):
        raise ValueError("diagram image exceeds max_image_bytes")
    started = time.time()
    cnn_score, class_scores = AIG.infer(image_bytes, event_id)
    result = judge(cnn_score, float(landmark))
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", event_id)[:96] or "event"
    image_name = f"{safe_id}.png" if event.get("diagram_png") else f"{safe_id}.jpg"
    diagram_dir = CAPTURES / "diagrams"
    diagram_dir.mkdir(parents=True, exist_ok=True)
    (diagram_dir / image_name).write_bytes(image_bytes)
    status = {
        status = {
        "state": "normal" if result["level"] == "normal" else "risk",
        "face_detected": True,
        "score": result["score"],
        "cnn_score": round(cnn_score, 4), "landmark_score": round(float(landmark), 4),
        "level": result["level"], "blink_count": event.get("blink_count"), "dwell_sec": event.get("dwell_sec"),
        "latency_sec": round(time.time() - started, 2), "image_url": f"/captures/diagrams/{image_name}",
        "alert_status": "발송 대상(미연동)" if result["level"] == "suspect" else "미발송",
        "message": result["message"], "timestamp": now_iso(), "event_id": event_id,
        "devices": {"d3g": "연결", "aig": "m30 NPU", "camera": "연결" if PI_ONLINE else "연결 끊김", "sms": "미연동"},
        "class_scores": class_scores,
    }
    write_status(status, log_event=True)
    print(f"[판정] {event_id}: {result['level']} {result['score']} ({status['latency_sec']}s)")


def inference_worker():
    while True:
        event = EVENT_QUEUE.get()
        try:
            handle_event(event)
        except Exception as error:
            print(f"[추론 오류] {event.get('event_id')}: {error}")
            status = initial_status("fail", f"AI-G 추론 실패: {str(error)[:120]}")
            status["event_id"] = event.get("event_id")
            status["devices"].update({"camera": "연결" if PI_ONLINE else "연결 끊김", "aig": "오류"})
            write_status(status, log_event=True)
        finally:
            EVENT_QUEUE.task_done()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, *_args):
        pass

    def send_json(self, value):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_camera_stream(self):
        self.close_connection = True
        self.connection.settimeout(HEARTBEAT_TIMEOUT)
        previous_frame = None
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            while True:
                with FRAME_READY:
                    ready = FRAME_READY.wait_for(
                        lambda: LATEST_FRAME is not None
                        and LATEST_FRAME is not previous_frame
                        and time.monotonic() - LATEST_FRAME[0] < HEARTBEAT_TIMEOUT,
                        timeout=HEARTBEAT_TIMEOUT,
                    )
                    if not ready:
                        return
                    previous_frame = LATEST_FRAME

                _, jpeg = previous_frame
                header = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
                self.wfile.write(header.encode("ascii"))
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
        except OSError:
            # Clients can disconnect while waiting for or reading a frame.
            return

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/status":
            with LOCK:
                status = read_status()
                now = time.monotonic()
                if OBSERVATION and now - OBSERVATION["last_seen"] < HEARTBEAT_TIMEOUT:
                    status["dwell_sec"] = int(now - OBSERVATION["started_at"])
                    if OBSERVATION["blink_count"] is not None:
                        status["blink_count"] = OBSERVATION["blink_count"]
            with FRAME_READY:
                status["camera_stream_available"] = (
                    LATEST_FRAME is not None and time.monotonic() - LATEST_FRAME[0] < HEARTBEAT_TIMEOUT
                )
            return self.send_json(status)
        if path == "/api/camera.mjpg":
            return self.send_camera_stream()
        if path == "/api/events":
            try:
                rows = [json.loads(line) for line in EVENTS_PATH.read_text(encoding="utf-8").splitlines()[-100:]]
            except OSError:
                rows = []
            return self.send_json(rows)
        if path in ("/", "/index.html"):
            return super().do_GET()
        if path.startswith("/captures/"):
            self.directory = str(DATA)
            return super().do_GET()
        self.send_error(404)

    def list_directory(self, _path):
        self.send_error(403)


def main():
    subscriptions = [
    topic(PI_NAME, "frame"),
    topic(PI_NAME, "status"),
    topic(PI_NAME, "event"),
    topic(PI_NAME, "result"),
    topic(PI_NAME, "diagram"),
    ]

    client = connect("hub", on_mqtt, subscriptions,
                     will=(topic("hub", "status"), {"online": False, "device_id": "hub"}))
    threading.Thread(target=inference_worker, daemon=True).start()
    address = (CONFIG.get("host", "0.0.0.0"), int(CONFIG.get("http_port", 8080)))
    server = ThreadingHTTPServer(address, Handler)
    server.daemon_threads = True
    print(f"[Hub] dashboard http://<D3-G-IP>:{address[1]}")
    print(f"[Hub] MQTT {CONFIG['broker']}:{CONFIG.get('mqtt_port', 1883)} subscribe {', '.join(subscriptions)}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        client.publish(topic("hub", "status"), json.dumps({"online": False}), qos=1, retain=True)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
