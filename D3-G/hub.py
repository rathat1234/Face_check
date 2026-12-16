"""D3-G hub: MQTT Pi receiver, AI-G m30 link, state/event storage and dashboard server."""
import json
import math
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
EVENT_QUEUE = queue.Queue()
PI_NAME = CONFIG.get("pi_name", "cam1")
PI_B_NAME = CONFIG.get("pi_b_name", "cam2")
if PI_B_NAME == PI_NAME:
    PI_B_NAME = None
CAMERA_CONNECTED = {}
OBSERVATIONS = {}
PENDING_SAMPLES = {}
SAMPLE_LOCK = threading.RLock()
PENDING_ANALYSES = {}
AIG = AIGLink(CONFIG["aig"], CONFIG["aig_model"], DATA / "incoming",
              timeout=int(CONFIG.get("aig_timeout_sec", 35)),
              min_conf=float(CONFIG.get("min_cnn_conf", 0.25)))

# 파일 전역 변수
last_frame_save = 0.0
FRAME_SAVE_INTERVAL = 5.0  # 초
HEARTBEAT_TIMEOUT = float(CONFIG.get("heartbeat_timeout_sec", 12))
FRAME_READY = threading.Condition()
LATEST_FRAMES = {}

def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def initial_status(state="offline", message="Pi 5 데이터 대기 중"):
    return {"state": state, "face_detected": False, "score": None,
            "blink_count": None, "dwell_sec": None, "latency_sec": None,
            "image_url": None, "alert_status": "미연동", "message": message,
            "timestamp": now_iso(),
            "devices": {"d3g": "연결", "aig": "미확인", "camera": "미확인", "sms": "미연동"}}


def camera_status_path(pi_name):
    return STATUS_PATH if pi_name == PI_NAME else STATUS_PATH.with_name("status_b.json")


def camera_label(pi_name):
    return "A" if pi_name == PI_NAME else "B"


def read_status(pi_name):
    if pi_name is None:
        return initial_status()
    path = camera_status_path(pi_name)
    with LOCK:
        try:
            if time.time() - path.stat().st_mtime > HEARTBEAT_TIMEOUT:
                return initial_status("offline", "Pi 5 MQTT heartbeat 시간 초과")
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("status must be an object")
            return value
        except (OSError, ValueError, json.JSONDecodeError):
            return initial_status()


def write_status(pi_name, value, log_event=False):
    path = camera_status_path(pi_name)
    with LOCK:
        value["timestamp"] = value.get("timestamp") or now_iso()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        if log_event:
            with EVENTS_PATH.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(
                    {"received_at": now_iso(), **value, "camera": camera_label(pi_name)},
                    ensure_ascii=False,
                ) + "\n")

def update_observation(pi_name, message, face_detected, *, event=False):
    presence_id = message.get("presence_id")
    now = time.monotonic()
    with LOCK:
        previous = OBSERVATIONS.get(pi_name, {})
        previous_id = previous.get("presence_id")
        new_presence = (
            previous_id is not None and presence_id is not None and previous_id != presence_id
        )
        if event and face_detected is False and new_presence:
            return False

        fresh = bool(previous) and now - previous["last_seen"] < HEARTBEAT_TIMEOUT
        same_presence = fresh and previous["face_detected"] is True and not new_presence
        started_at = None
        if face_detected is True:
            started_at = previous["started_at"] if same_presence else now
        blink_count = message.get("blink_count")
        if type(blink_count) is not int or blink_count < 0:
            blink_count = previous["blink_count"] if same_presence else None
        processing_ms = previous.get("processing_ms") if fresh else None
        if not event:
            value = message.get("processing_ms")
            processing_ms = value if type(value) in (int, float) and 0 <= value < math.inf else None
        if face_detected and same_presence and presence_id is None:
            presence_id = previous_id
        OBSERVATIONS[pi_name] = {
            "face_detected": face_detected,
            "presence_id": presence_id if face_detected else None,
            "started_at": started_at,
            "blink_count": blink_count if face_detected else None,
            "processing_ms": processing_ms if face_detected is not None else None,
            "last_seen": now,
        }
        return True


def observation_metrics(pi_name, now):
    observation = OBSERVATIONS.get(pi_name)
    if not observation or now - observation["last_seen"] >= HEARTBEAT_TIMEOUT:
        return {"face_detected": None, "blink_count": None, "dwell_sec": None, "processing_ms": None}
    started_at = observation["started_at"]
    return {
        "face_detected": observation["face_detected"],
        "blink_count": observation["blink_count"],
        "dwell_sec": int(now - started_at) if started_at is not None else None,
        "processing_ms": observation["processing_ms"],
    }

def receive_sample(pi_name, kind, payload):
    if kind == "result":
        result = unpack(payload)

        if not isinstance(result, dict):
            raise ValueError("Invalid result JSON")

        sample_id = str(result.get("id") or "")

        if not sample_id:
            raise ValueError("Result ID missing")

        with SAMPLE_LOCK:
            sample = PENDING_SAMPLES.setdefault((pi_name, sample_id), {})
            sample["result"] = result

    elif kind == "diagram":
        if len(payload) < 17:
            raise ValueError("Invalid diagram payload")

        sample_id = payload[:16].hex()
        png_data = payload[16:]

        if not png_data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Invalid PNG payload")

        with SAMPLE_LOCK:
            sample = PENDING_SAMPLES.setdefault((pi_name, sample_id), {})
            sample["diagram"] = png_data

    else:
        return

    with SAMPLE_LOCK:
        sample = PENDING_SAMPLES.get((pi_name, sample_id))

        if not sample or "result" not in sample or "diagram" not in sample:
            return

        result = sample["result"]
        diagram = sample["diagram"]
        del PENDING_SAMPLES[(pi_name, sample_id)]

    event = {
        "kind": "analysis",
        "event_id": sample_id,
        "landmark_score": result.get("landmark_score"),
        "diagram_png": diagram,
        "presence_id": result.get("presence_id"),
    }

    with LOCK:
        if not analysis_is_current(pi_name, event):
            return
        # Keep only the latest waiting sample per camera while AI-G handles one at a time.
        if pi_name not in PENDING_ANALYSES:
            EVENT_QUEUE.put_nowait(pi_name)
        PENDING_ANALYSES[pi_name] = event

def on_mqtt(topic_name, payload):
    global last_frame_save

    parts = topic_name.split("/")

    if len(parts) != 3 or parts[0] != TEAM:
        return

    _, pi_name, kind = parts
    if pi_name not in (PI_NAME, PI_B_NAME):
        return

    # FRAME: JPEG 바이너리
    if kind == "frame":
        if not payload.startswith(b"\xff\xd8") or not payload.endswith(b"\xff\xd9"):
            return
        now = time.monotonic()
        with FRAME_READY:
            LATEST_FRAMES[pi_name] = (now, payload)
            FRAME_READY.notify_all()

        if pi_name != PI_NAME or now - last_frame_save < FRAME_SAVE_INTERVAL:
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

    if kind in ("diagram", "result"):
        try:
            receive_sample(pi_name, kind, payload)
        except ValueError as error:
            print(f"[MQTT] {topic_name}: {error}")
        return

    # STATUS / EVENT: JSON
    message = unpack(payload)

    if not isinstance(message, dict):
        print(f"[MQTT] invalid JSON on {topic_name}")
        return

    if kind == "status":
        face = message.get("face_detected")
        if not message.get("online") or message.get("camera") is False or type(face) is not bool:
            face = None
        with LOCK:
            update_observation(pi_name, message, face)
            online = bool(message.get("online"))
            CAMERA_CONNECTED[pi_name] = online and bool(message.get("camera"))
            presence_id = OBSERVATIONS[pi_name]["presence_id"]
            current = read_status(pi_name)
            if not online:
                current = initial_status("offline", "Pi 5 연결 종료")
            elif face is None:
                current = initial_status("fail", "Pi 5 영상 또는 얼굴 탐지 상태를 확인하세요")
            elif not face:
                current = initial_status("idle", "카메라 연결 · 얼굴 대기 중")
            elif current.get("presence_id") != presence_id or current.get("state") not in ("normal", "risk", "fail"):
                current = initial_status("active", "얼굴 감지 중")
            current["timestamp"] = now_iso()
            current["face_detected"] = face is True
            current["presence_id"] = presence_id
            current.setdefault("devices", {})["camera"] = camera_connection(pi_name)
            write_status(pi_name, current)

    elif kind == "event":
        event_kind = message.get("kind")
        if event_kind in ("enter", "leave"):
            with LOCK:
                entered = event_kind == "enter"
                if not update_observation(pi_name, message, entered, event=True):
                    return
                current = initial_status(
                    "active" if entered else "idle",
                    "얼굴 감지" if entered else "얼굴 없음 · 대기 중",
                )
                current.update({
                    "event_id": message.get("id") or message.get("event_id"),
                    "face_detected": entered,
                    "presence_id": message.get("presence_id") if entered else None,
                })
                current["devices"]["camera"] = camera_connection(pi_name)
                write_status(pi_name, current, log_event=True)

def camera_connection(pi_name):
    return "연결" if CAMERA_CONNECTED.get(pi_name) else "연결 끊김"


def analysis_is_current(pi_name, event):
    observation = OBSERVATIONS.get(pi_name)
    if observation is None:
        return True
    return (
        time.monotonic() - observation["last_seen"] < HEARTBEAT_TIMEOUT
        and observation["face_detected"] is True
        and (event["presence_id"] is None or observation["presence_id"] == event["presence_id"])
    )


def analyze_sample(pi_name, event):
    event_id = event["event_id"]
    landmark = float(event["landmark_score"])
    image_bytes = event["diagram_png"]
    if len(image_bytes) > int(CONFIG.get("max_image_bytes", 2_000_000)):
        raise ValueError("diagram image exceeds max_image_bytes")
    started = time.monotonic()
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", event_id)[:62] or "event"
    request_id = f"{camera_label(pi_name).lower()}-{safe_id}"
    cnn_score, class_scores = AIG.infer(image_bytes, request_id)
    result = judge(cnn_score, landmark)
    image_name = f"{safe_id if pi_name == PI_NAME else request_id}.png"
    diagram_dir = CAPTURES / "diagrams"
    with LOCK:
        if not analysis_is_current(pi_name, event):
            return
        diagram_dir.mkdir(parents=True, exist_ok=True)
        (diagram_dir / image_name).write_bytes(image_bytes)
        status = {
            "state": result["state"],
            "face_detected": True,
            "presence_id": event["presence_id"],
            "score": result["score"],
            "cnn_score": round(cnn_score, 4),
            "landmark_score": round(landmark, 4),
            "level": result["level"],
            "latency_sec": round(time.monotonic() - started, 2),
            "image_url": f"/captures/diagrams/{image_name}",
            "alert_status": "발송 대상(미연동)" if result["level"] == "suspect" else "미발송",
            "message": result["message"],
            "event_id": event_id,
            "devices": {"d3g": "연결", "aig": "m30 NPU", "camera": camera_connection(pi_name), "sms": "미연동"},
            "class_scores": class_scores,
        }
        write_status(pi_name, status, log_event=True)
    print(f"[판정] 카메라 {camera_label(pi_name)} {event_id}: {result['level']} {result['score']} ({status['latency_sec']}s)")


def inference_worker():
    while True:
        pi_name = EVENT_QUEUE.get()
        with LOCK:
            event = PENDING_ANALYSES.pop(pi_name)
            current = analysis_is_current(pi_name, event)
        try:
            if current:
                analyze_sample(pi_name, event)
        except Exception as error:
            print(f"[추론 오류] 카메라 {camera_label(pi_name)} {event['event_id']}: {error}")
            with LOCK:
                if analysis_is_current(pi_name, event):
                    status = initial_status("fail", f"AI-G 추론 실패: {str(error)[:120]}")
                    status.update({
                        "event_id": event["event_id"],
                        "presence_id": event["presence_id"],
                        "face_detected": True,
                    })
                    status["devices"].update({"camera": camera_connection(pi_name), "aig": "오류"})
                    write_status(pi_name, status, log_event=True)
        finally:
            EVENT_QUEUE.task_done()


def recent_frame(pi_name):
    frame = LATEST_FRAMES.get(pi_name)
    if frame is not None and time.monotonic() - frame[0] < HEARTBEAT_TIMEOUT:
        return frame
    return None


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

    def send_camera_stream(self, pi_name):
        self.close_connection = True
        self.connection.settimeout(HEARTBEAT_TIMEOUT)
        previous_frame = None

        def next_frame():
            frame = recent_frame(pi_name)
            return frame if frame is not previous_frame else None

        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            while True:
                with FRAME_READY:
                    frame = FRAME_READY.wait_for(next_frame, timeout=HEARTBEAT_TIMEOUT)
                    if frame is None:
                        return
                    previous_frame = frame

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
                status = read_status(PI_NAME)
                status["camera_b_analysis"] = read_status(PI_B_NAME)
                now = time.monotonic()
                camera_a = observation_metrics(PI_NAME, now)
                status["camera_metrics"] = {"a": camera_a, "b": observation_metrics(PI_B_NAME, now)}
                for key in ("dwell_sec", "blink_count"):
                    if camera_a[key] is not None:
                        status[key] = camera_a[key]
            with FRAME_READY:
                status["camera_stream_available"] = recent_frame(PI_NAME) is not None
                status["camera_b_stream_available"] = recent_frame(PI_B_NAME) is not None
            return self.send_json(status)
        if path == "/api/camera.mjpg":
            return self.send_camera_stream(PI_NAME)
        if path == "/api/camera-b.mjpg" and PI_B_NAME:
            return self.send_camera_stream(PI_B_NAME)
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
        topic(pi_name, kind)
        for pi_name in (PI_NAME, PI_B_NAME) if pi_name
        for kind in ("frame", "status", "event", "result", "diagram")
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
