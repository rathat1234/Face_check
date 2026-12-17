#!/usr/bin/env python3
"""two_face Pi 5: local face analysis -> MQTT -> D3-G.

Run from the project root; existing modules and models stay in twoface/final_v6.
No direct SSH/SCP,
CNN or final risk decision on the Pi. No face images are saved locally.

Topics: {team}/{name}/{frame,frame_landmarks,status,event,result,diagram} (default team: two_face)
frame: raw camera JPEG. frame_landmarks: Pi preview JPEG, also sent with --no-show.
result/status/event: UTF-8 JSON.
diagram: 16 raw UUID bytes + 640x640 PNG bytes (result.id = UUID hex).
This is a proposed protocol for result/diagram; the hub must implement it.
"""

import argparse
import json
import math
import os
import sys
import threading
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
import paho.mqtt.client as mqtt

HERE = Path(__file__).resolve().parent
MODULE_DIR = HERE / "twoface" / "final_v6"
if not MODULE_DIR.is_dir():
    raise FileNotFoundError(f"Face analysis module directory not found: {MODULE_DIR}")
sys.path.insert(0, str(MODULE_DIR))

import diagram_gen as dg
import diagram_gen_yunet as dgy
import diagram_v6
from pi_prepare import Presence, landmark_score


COLORS = {
    "normal": (0, 180, 0),
    "check": (0, 200, 255),
    "suspect": (0, 0, 255),
    None: (200, 200, 200),
}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=HERE / "config.json")
    parser.add_argument("--broker")
    parser.add_argument("--port", type=int)
    parser.add_argument("--team")
    parser.add_argument("--name", default="cam1")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--width", type=int, help="Camera capture width in pixels (use with --height)")
    parser.add_argument("--height", type=int, help="Camera capture height in pixels (use with --width)")
    parser.add_argument("--lbf", default=str(MODULE_DIR.parent / "lbfmodel.yaml"))
    parser.add_argument("--interval", type=float, default=3.0)
    parser.add_argument("--stream-fps", type=float, default=10.0)
    parser.add_argument("--heartbeat", type=float, default=5.0)
    parser.add_argument("--check-threshold", type=float)
    parser.add_argument("--suspect-threshold", type=float)
    parser.add_argument("--no-show", action="store_true", help="Hide local window, keep both MQTT streams")
    args = parser.parse_args()

    if (args.width is None) != (args.height is None):
        parser.error("Specify --width and --height together")
    if args.width is not None and (args.width <= 0 or args.height <= 0):
        parser.error("--width and --height must be positive")


    config = {}
    if args.config.is_file():
        try:
            config = json.loads(args.config.read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                raise ValueError("expected a JSON object")
        except (OSError, ValueError) as exc:
            parser.error(f"Invalid config: {exc}")
    args.broker = args.broker or config.get("broker")
    args.team = args.team or config.get("team", "two_face")
    args.port = args.port if args.port is not None else config.get("port", 1883)
    if not isinstance(args.broker, str) or not args.broker.strip():
        parser.error("Set --broker or broker in config.json")
    if not isinstance(args.port, int) or not 1 <= args.port <= 65535:
        parser.error("Invalid MQTT port")
    for name, value in (("team", args.team), ("name", args.name)):
        if not isinstance(value, str) or not value.strip() or any(c in value for c in "/+#\x00"):
            parser.error(f"Invalid MQTT {name}")
    for value in (args.interval, args.stream_fps, args.heartbeat):
        if not math.isfinite(value) or value <= 0:
            parser.error("interval, stream-fps and heartbeat must be positive")
    lo, hi = args.check_threshold, args.suspect_threshold
    if (lo is None) != (hi is None) or (
        lo is not None and (not math.isfinite(lo) or not math.isfinite(hi) or lo >= hi)
    ):
        parser.error("Specify both calibrated thresholds, with check < suspect")
    return args


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class MqttPublisher:
    """One MQTT client; Paho handles network I/O and reconnects in its own thread."""

    def __init__(self, args):
        self.args = args
        self.connected = threading.Event()
        self.connection_epoch = 0
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"{args.team}-{args.name}",
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.max_queued_messages_set(16)
        username = os.getenv("MQTT_USERNAME")
        if username:
            self.client.username_pw_set(username, os.getenv("MQTT_PASSWORD"))
        self.client.will_set(
            self.topic("status"),
            json_bytes({"cam": args.name, "online": False, "camera": None, "face_detected": None, "state": "offline"}),
            qos=1,
            retain=True,
        )

    def topic(self, kind):
        return f"{self.args.team}/{self.args.name}/{kind}"

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"[MQTT] connection rejected: {reason_code}", flush=True)
            return
        self.connection_epoch += 1
        self.connected.set()
        print(f"[MQTT] connected: {self.args.broker}:{self.args.port}", flush=True)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected.clear()
        print(f"[MQTT] disconnected: {reason_code}", flush=True)

    def start(self):
        self.client.connect_async(self.args.broker, self.args.port, keepalive=15)
        self.client.loop_start()

    def publish(self, kind, payload, qos=1, retain=False):
        # No new offline backlog. In-flight QoS 1 may still be replayed by Paho.
        if not self.connected.is_set():
            return False
        info = self.client.publish(self.topic(kind), payload, qos=qos, retain=retain)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def publish_json(self, kind, data, retain=False):
        return self.publish(kind, json_bytes(data), qos=1, retain=retain)

    def close(self):
        if self.connected.is_set():
            info = self.client.publish(
                self.topic("status"),
                json_bytes({"cam": self.args.name, "online": False, "camera": None,
                            "face_detected": None, "state": "offline", "ts": time.time()}),
                qos=1,
                retain=True,
            )
            if info.rc == mqtt.MQTT_ERR_SUCCESS:
                try:
                    info.wait_for_publish(timeout=1.0)
                except (RuntimeError, ValueError):
                    pass
        self.client.disconnect()
        self.client.loop_stop()


def classify(score, args):
    # Existing 48/73 thresholds belong to the fused score, NOT the landmark score.
    if args.check_threshold is None:
        return None
    if score >= args.suspect_threshold:
        return "suspect"
    if score >= args.check_threshold:
        return "check"
    return "normal"


def as_board_input(diag_rgb):
    """Preserve the original training-compatible RGB -> JPEG q95 -> BGR path."""
    if diag_rgb.shape != (640, 640, 3):
        raise ValueError(f"Unexpected diagram shape: {diag_rgb.shape}")
    ok, encoded = cv2.imencode(
        ".jpg", cv2.cvtColor(diag_rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95]
    )
    if not ok:
        raise ValueError("Diagram JPEG encoding failed")
    bgr = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if bgr is None or bgr.shape != (640, 640, 3):
        raise ValueError("Diagram JPEG decoding failed")
    return bgr


def make_sample(pts, args, presence_id, captured_at, detection_ms, seq):
    started = time.perf_counter()
    score = float(landmark_score(pts))
    if not math.isfinite(score):
        raise ValueError("Invalid landmark score")
    diag, _ = diagram_v6.render_v6(pts)
    ok, png = cv2.imencode(".png", as_board_input(diag))
    if not ok:
        raise ValueError("Diagram PNG encoding failed")
    sample_id = uuid.uuid4()
    result = {
        "id": sample_id.hex,
        "seq": seq,
        "cam": args.name,
        "presence_id": presence_id,
        "ts": captured_at,
        "face_detected": True,
        "landmark_score": score,
        "level": classify(score, args),
        "infer_ms": round(detection_ms + (time.perf_counter() - started) * 1000, 1),
        "diagram_format": "uuid16+png",
    }
    return result, sample_id.bytes + png.tobytes()


def publish_frame(pub, bgr, kind="frame"):
    ok, jpeg = cv2.imencode(
        ".jpg", cv2.resize(bgr, (480, 360)), [cv2.IMWRITE_JPEG_QUALITY, 60]
    )
    if ok:
        pub.publish(kind, jpeg.tobytes(), qos=0)


def publish_status(pub, args, camera_ok, face, presence_id, error=None):
    state = "error" if error or not camera_ok else ("active" if face else "idle")
    return pub.publish_json("status", {
        "cam": args.name,
        "online": True,
        "camera": camera_ok,
        "face_detected": face,
        "presence_id": presence_id,
        "state": state,
        "error": error,
        "ts": time.time(),
    }, retain=True)


def publish_event(pub, args, kind, presence_id, captured_at):
    return pub.publish_json("event", {
        "id": uuid.uuid4().hex,
        "cam": args.name,
        "kind": kind,
        "presence_id": presence_id,
        "ts": captured_at,
    })


def output_preview(pub, bgr, pts, box, text, level, *, stream, show):
    if not stream and not show:
        return False
    view = bgr.copy()
    color = COLORS[level]
    if box is not None:
        x, y, w, h = map(int, box)
        cv2.rectangle(view, (x, y), (x + w, y + h), color, 2)
    if pts is not None:
        for point in pts.astype(int):
            cv2.circle(view, tuple(point), 5, (255, 255, 0), -1)
    cv2.putText(view, text, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
    if stream:
        publish_frame(pub, view, "frame_landmarks")
    if not show:
        return False
    cv2.imshow("two_face Pi5 (not saved)", view)
    return cv2.waitKey(1) & 0xFF == ord("q")


def main():
    args = parse_args()
    if args.check_threshold is None:
        print("[INFO] Landmark thresholds unset: level=null; no local risk grade.", flush=True)
    lm = dgy.Landmarker(args.lbf)
    presence = Presence(2, 5)
    cap = cv2.VideoCapture(args.camera)
    pub = MqttPublisher(args)
    pub.start()
    last_frame = last_sample = last_status = float("-inf")
    seen_epoch = -1
    sample_seq = 0
    presence_id = None
    text, level = "Waiting for face", None
    previous_error = None

    try:
        if not cap.isOpened():
            raise RuntimeError(f"Camera {args.camera} not opened")
        if args.width is not None:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
        first_frame = True
        while True:
            ok, bgr = cap.read()
            captured_at = time.time()
            now = time.monotonic()
            epoch = pub.connection_epoch
            reconnected = epoch != seen_epoch
            if reconnected:
                seen_epoch = epoch
                last_status = last_sample = float("-inf")

            if not ok:
                if previous_error != "camera_read_failed":
                    presence = Presence(2, 5)
                    presence_id = None
                    text, level = "Camera error", None
                    last_status = float("-inf")
                previous_error = "camera_read_failed"
                if now - last_status >= args.heartbeat:
                    if publish_status(pub, args, False, None, None, previous_error):
                        last_status = now
                time.sleep(0.05)
                continue
            
            if first_frame:
                first_frame = False
                height, width = bgr.shape[:2]
                if args.width is not None and (width, height) != (args.width, args.height):
                    print(f"[WARN] Camera requested {args.width}x{args.height}, got {width}x{height}", flush=True)
                else:
                    print(f"[INFO] Camera capture: {width}x{height}", flush=True)

            stream = pub.connected.is_set() and now - last_frame >= 1.0 / args.stream_fps
            if stream:
                publish_frame(pub, bgr)
                last_frame = now

            started = time.perf_counter()
            try:
                pts, box = lm(bgr)
                face = pts is not None and dg.plausible(pts)
            except Exception as exc:
                # Analysis failure is not a normal/no-face result.
                if previous_error != "landmark_detection_failed":
                    print(f"[ERROR] Landmark detection: {exc}", flush=True)
                    presence = Presence(2, 5)
                    presence_id = None
                    text, level = "Analysis error", None
                    last_status = float("-inf")
                previous_error = "landmark_detection_failed"
                if now - last_status >= args.heartbeat:
                    if publish_status(pub, args, True, None, None, previous_error):
                        last_status = now
                if output_preview(pub, bgr, None, None, text, level, stream=stream, show=not args.no_show):
                    break
                continue
            detection_ms = (time.perf_counter() - started) * 1000

            if previous_error in ("camera_read_failed", "landmark_detection_failed"):
                last_status = float("-inf")
                previous_error = None
                text, level = "Waiting for face", None
            event = presence.update(face)
            if event == "enter":
                presence_id = uuid.uuid4().hex
                last_sample = float("-inf")
                text, level = "Face detected", None
                publish_event(pub, args, "enter", presence_id, captured_at)
                last_status = float("-inf")
            elif event == "leave":
                publish_event(pub, args, "leave", presence_id, captured_at)
                presence_id = None
                text, level = "Face left", None
                previous_error = None
                last_status = float("-inf")

            if face and presence.inside and now - last_sample >= args.interval:
                last_sample = now
                try:
                    result, diagram = make_sample(pts, args, presence_id, captured_at, detection_ms, sample_seq + 1)
                    sample_seq = result["seq"]
                    # Both messages share an ID; receiver must join in either arrival order.
                    sent_result = pub.publish_json("result", result)
                    sent_diagram = pub.publish("diagram", diagram, qos=1)
                    level = result["level"]
                    text = f"LM {result['landmark_score']:.3f}  {level or 'ungraded'}"
                    if previous_error:
                        previous_error = None
                        last_status = float("-inf")
                    print(f"[RESULT] #{result['seq']:06d} {text} {result['infer_ms']:.1f}ms "
      f"queued={sent_result and sent_diagram}", flush=True)
                except Exception as exc:
                    text, level = "Sample error", None
                    previous_error = "sample_failed"
                    last_status = float("-inf")
                    print(f"[ERROR] Sample: {exc}", flush=True)

            if now - last_status >= args.heartbeat:
                if publish_status(pub, args, True, bool(presence.inside), presence_id, previous_error):
                    last_status = now

            if output_preview(pub, bgr, pts, box, text, level, stream=stream, show=not args.no_show):
                break
    except KeyboardInterrupt:
        print("\n[INFO] stopping", flush=True)
    finally:
        cap.release()
        if not args.no_show:
            cv2.destroyAllWindows()
        pub.close()


if __name__ == "__main__":
    main()
