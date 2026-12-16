"""D3-G hub: MQTT Pi receiver, AI-G m30 link, state/event storage and dashboard server."""
import base64
from collections import deque
import json
import queue
import re
import threading
import time
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from uuid import UUID

from aig_link import AIGLink
from common import CONFIG, ROOT, TEAM, connect, topic, unpack
from judge_link import judge
from state_manager import StateManager

DATA = (ROOT / CONFIG.get("data_dir", "data")).resolve()
CAPTURES = DATA / "captures"
STATUS_PATH = DATA / "status.json"
EVENTS_PATH = DATA / "events.jsonl"
CAPTURES.mkdir(parents=True, exist_ok=True)
DATA.mkdir(parents=True, exist_ok=True)
LOCK = threading.RLock()
EVENT_QUEUE = queue.Queue(maxsize=int(CONFIG.get("queue_size", 16)))
PI_NAME = CONFIG.get("pi_name", "cam1")
PI_NAMES = CONFIG.get("pi_names") or [PI_NAME]
STATES = StateManager()
ONLINE = {}
GENERATION = {}  # 연결 또는 분석 오류 전에 대기하던 결과를 무효화한다.
LAST_CONTROL_TS = {}
LATEST = {}
IN_FLIGHT = set()
PENDING_SAMPLES = {}
LAST_FRAME = {}
FRAME_SAVE_INTERVAL = 5.0
AIG = AIGLink(CONFIG["aig"], CONFIG["aig_model"], DATA / "incoming",
              timeout=int(CONFIG.get("aig_timeout_sec", 35)),
              min_conf=float(CONFIG.get("min_cnn_conf", 0.25)))

# 기존 로그의 최근 2,000건을 복원한다. 손상된 한 줄은 건너뛴다.
if EVENTS_PATH.is_file():
    with EVENTS_PATH.open(encoding="utf-8") as stream:
        for line in deque(stream, maxlen=2000):
            try:
                saved = json.loads(line)
            except ValueError:
                continue
            if isinstance(saved, dict) and saved.get("event_id"):
                STATES.remember(saved.get("device_id", PI_NAME), str(saved["event_id"]))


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
            if time.time() - STATUS_PATH.stat().st_mtime > float(CONFIG.get("heartbeat_timeout_sec", 12)):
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


def receive_sample(device_id, kind, payload):
    if kind == "result":
        result = unpack(payload)
        if not isinstance(result, dict) or result.get("cam", device_id) != device_id:
            return
        try:
            sample_id = UUID(str(result.get("id"))).hex
        except ValueError:
            return
        if not isinstance(result.get("presence_id"), str) or not isinstance(result.get("seq"), int):
            return
        value = result
    elif kind == "diagram":
        if payload[16:24] != b"\x89PNG\r\n\x1a\n":
            return
        sample_id = payload[:16].hex()
        value = payload[16:]
    else:
        return

    key = (device_id, sample_id)
    with LOCK:
        if key in IN_FLIGHT or STATES.seen(*key):
            return
        if kind == "result":
            presence = result["presence_id"]
            if not STATES.start(device_id, presence) or not STATES.is_current(device_id, presence, result["seq"]):
                PENDING_SAMPLES.pop(key, None)
                return
        # 한쪽 메시지만 도착한 항목이 무한히 쌓이지 않도록 제한한다.
        if key not in PENDING_SAMPLES and len(PENDING_SAMPLES) >= 128:
            del PENDING_SAMPLES[next(iter(PENDING_SAMPLES))]
        sample = PENDING_SAMPLES.setdefault(key, {})
        sample[kind] = value
        if "result" not in sample or "diagram" not in sample:
            return
        del PENDING_SAMPLES[key]
        result = sample["result"]
        event = {
            "generation": GENERATION.get(device_id, 0),
            "kind": "analysis", "event_id": sample_id, "device_id": device_id,
            "presence_id": result["presence_id"], "seq": result["seq"],
            "landmark_score": result.get("landmark_score"),
            "diagram_png": base64.b64encode(sample["diagram"]).decode("ascii"),
        }
        try:
            EVENT_QUEUE.put_nowait(event)
            IN_FLIGHT.add(key)
        except queue.Full:
            print(f"[MQTT] event queue full: {sample_id}")


def publish_status(device_id, status, log_event=False):
    # 대시보드 API는 기존 단일 상태 형식, 내부에는 장치별 최신 값을 보관한다.
    status["device_id"] = device_id
    status["timestamp"] = now_iso()
    LATEST[device_id] = status
    write_status(status, log_event=log_event)


def handle_presence(device_id, kind, message):
    """추론 큐를 기다리지 않고 감지 종료를 먼저 반영한다."""
    presence = message.get("presence_id")
    event_id = message.get("id")
    if event_id is not None and not isinstance(event_id, str):
        return
    if presence is not None and not isinstance(presence, str):
        return
    if kind == "event" and message.get("kind") not in ("enter", "leave"):
        return
    with LOCK:
        if event_id and STATES.seen(device_id, event_id):
            return
        ts = message.get("ts")
        if isinstance(ts, (int, float)):
            if ts < LAST_CONTROL_TS.get(device_id, 0):
                return
            LAST_CONTROL_TS[device_id] = ts
        if kind == "status":
            ONLINE[device_id] = bool(message.get("online"))
        elif message.get("kind") == "enter":
            ONLINE[device_id] = True
        online = ONLINE.get(device_id, True)
        leaving = message.get("kind") == "leave"
        error = message.get("state") == "error"
        absent = leaving or message.get("face_detected") is False
        if not online or absent or error:
            if leaving and not STATES.end(device_id, presence):
                return
            if not leaving:
                if absent:
                    STATES.end(device_id)
                else:
                    STATES.interrupt(device_id)
            GENERATION[device_id] = GENERATION.get(device_id, 0) + 1
            for key in list(PENDING_SAMPLES):
                if key[0] == device_id:
                    del PENDING_SAMPLES[key]
            if not online:
                status = initial_status("offline", "Pi 5 연결 종료")
            elif error:
                status = initial_status("fail", "카메라 또는 분석 오류")
            else:
                status = initial_status("idle", "얼굴 없음 · 대기 중")
        else:
            if not STATES.start(device_id, presence):
                return
            last = LATEST.get(device_id)
            if last and last.get("presence_id") == presence and last.get("face_detected"):
                status = {**last, "devices": dict(last["devices"])}
            else:
                status = initial_status("idle", "얼굴 감지 · 분석 대기 중")
                status.update(face_detected=True, presence_id=presence)
        status["devices"]["camera"] = "연결" if online and message.get("camera", True) else "연결 끊김"
        if kind == "event":
            status["event_id"] = event_id
            status["presence_id"] = presence
            if event_id:
                STATES.remember(device_id, event_id)
        publish_status(device_id, status, log_event=kind == "event")


def on_mqtt(topic_name, payload):
    parts = topic_name.split("/")
    if len(parts) != 3 or parts[0] != TEAM or parts[1] not in PI_NAMES:
        return
    _, device_id, kind = parts
    if kind == "frame":
        now = time.monotonic()
        if now - LAST_FRAME.get(device_id, 0.0) < FRAME_SAVE_INTERVAL:
            return
        LAST_FRAME[device_id] = now
        frame_dir = CAPTURES / "frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        (frame_dir / f"frame_{time.time_ns()}.jpg").write_bytes(payload)
    elif kind in ("result", "diagram"):
        receive_sample(device_id, kind, payload)
    elif kind in ("status", "event"):
        message = unpack(payload)
        if isinstance(message, dict) and message.get("cam", device_id) == device_id:
            handle_presence(device_id, kind, message)


def current_sample(event):
    device = event["device_id"]
    return (ONLINE.get(device, True)
            and event["generation"] == GENERATION.get(device, 0)
            and STATES.is_current(device, event["presence_id"], event["seq"])
            and not STATES.seen(device, event["event_id"]))


def handle_event(event):
    device_id = event.get("device_id", PI_NAME)
    event_id = event["event_id"]
    kind = event["kind"]
    if kind == "final":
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
        status["devices"]["camera"] = "연결" if ONLINE.get(device_id) else "연결 끊김"
        write_status(status, log_event=True)
        return

    with LOCK:
        if not current_sample(event):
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
    with LOCK:
        # AI-G 응답을 기다리는 동안 leave 또는 새 enter가 도착할 수 있다.
        if not current_sample(event):
            return
        transition = STATES.update(
            device_id, event_id, event["presence_id"], event["seq"],
            result["level"], result["fused_score"],
        )
        if transition is None:
            return
        message = {
            "idle": "얼굴 감지 · 분석 대기 중",
            "normal": "AI 출력은 의료 진단을 대체하지 않습니다.",
            "warning": "비대칭 약간 의심 · 다시 촬영해 주세요 (의료 진단 아님)",
            "risk": "얼굴 비대칭 의심 · 확인 필요 (의료 진단 아님)",
        }[transition["state"]]
        if transition["candidate_state"]:
            message += f" · 상태 전환 확인 중 ({transition['consecutive_count']}/3)"
        status = {
            **transition,
            "event_id": event_id, "seq": event["seq"], "presence_id": event["presence_id"],
            "face_detected": True, "score": result["score"],
            "cnn_score": round(cnn_score, 4), "landmark_score": round(float(landmark), 4),
            "blink_count": None, "dwell_sec": None,
            "latency_sec": round(time.time() - started, 2),
            "image_url": f"/captures/diagrams/{image_name}",
            "alert_status": "발송 대상(미연동)" if transition["state"] == "risk" else "미발송",
            "message": message,
            "devices": {"d3g": "연결", "aig": "m30 NPU", "camera": "연결", "sms": "미연동"},
            "class_scores": class_scores,
        }
        publish_status(device_id, status, log_event=True)
        print(f"[판정] {event_id}: {status['raw_level']} → {status['state']} {status['score']}")


def process_event(event):
    try:
        handle_event(event)
    except Exception as error:
        print(f"[추론 오류] {event.get('event_id')}: {error}")
        with LOCK:
            if event.get("kind") != "analysis" or not current_sample(event):
                return
            device_id = event["device_id"]
            STATES.interrupt(device_id)
            STATES.remember(device_id, event["event_id"])
            status = initial_status("fail", f"AI-G 추론 실패: {str(error)[:120]}")
            status.update(event_id=event["event_id"], presence_id=event["presence_id"], seq=event["seq"])
            status["devices"].update({"camera": "연결", "aig": "오류"})
            publish_status(device_id, status, log_event=True)
    finally:
        with LOCK:
            IN_FLIGHT.discard((event.get("device_id"), event.get("event_id")))


def inference_worker():
    while True:
        event = EVENT_QUEUE.get()
        try:
            process_event(event)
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

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/status":
            return self.send_json(read_status())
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
        topic(device, kind)
        for device in PI_NAMES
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
