"""카메라 관측값, 상태 전환과 대시보드 스냅샷."""

import logging
import math
import threading
import time

from .logger import StatusStore, initial_status, now_iso


class StateManager:
    """MQTT와 추론 작업자가 같은 관측 상태를 기준으로 읽고 쓰도록 한다."""

    def __init__(self, config: dict, store: StatusStore):
        self.store = store
        self.lock = store.lock
        self.camera_a = config["pi_name"]
        self.camera_b = config["pi_b_name"]
        self.timeout = config["heartbeat_timeout_sec"]
        self.connected = {}
        self.observations = {}
        self.frames = {}
        self.frame_ready = threading.Condition(self.lock)
        self.last_frame_save = 0.0
        self.closed = False

    def _update_observation(self, pi_name, message, face_detected, *, event=False):
        presence_id = message.get("presence_id")
        now = time.monotonic()
        previous = self.observations.get(pi_name, {})
        previous_id = previous.get("presence_id")
        new_presence = (
            previous_id is not None
            and presence_id is not None
            and previous_id != presence_id
        )
        if event and face_detected is False and new_presence:
            return False

        fresh = bool(previous) and now - previous["last_seen"] < self.timeout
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
            processing_ms = (
                value if type(value) in (int, float) and 0 <= value < math.inf else None
            )
        if face_detected and same_presence and presence_id is None:
            presence_id = previous_id
        self.observations[pi_name] = {
            "face_detected": face_detected,
            "presence_id": presence_id if face_detected else None,
            "started_at": started_at,
            "blink_count": blink_count if face_detected else None,
            "processing_ms": processing_ms if face_detected is not None else None,
            "last_seen": now,
        }
        return True

    def _metrics(self, pi_name, now):
        observation = self.observations.get(pi_name)
        if not observation or now - observation["last_seen"] >= self.timeout:
            return {
                "face_detected": None,
                "blink_count": None,
                "dwell_sec": None,
                "processing_ms": None,
            }
        started_at = observation["started_at"]
        return {
            "face_detected": observation["face_detected"],
            "blink_count": observation["blink_count"],
            "dwell_sec": int(now - started_at) if started_at is not None else None,
            "processing_ms": observation["processing_ms"],
        }

    def receive(self, pi_name: str, kind: str, message: dict) -> None:
        if kind == "status":
            face = message.get("face_detected")
            if (
                not message.get("online")
                or message.get("camera") is False
                or type(face) is not bool
            ):
                face = None
            with self.lock:
                self._update_observation(pi_name, message, face)
                online = bool(message.get("online"))
                self.connected[pi_name] = online and bool(message.get("camera"))
                presence_id = self.observations[pi_name]["presence_id"]
                current = self.store.read(pi_name)
                if not online:
                    current = initial_status("offline", "Pi 5 연결 종료")
                elif face is None:
                    current = initial_status(
                        "fail", "Pi 5 영상 또는 얼굴 탐지 상태를 확인하세요"
                    )
                elif not face:
                    current = initial_status("idle", "카메라 연결 · 얼굴 대기 중")
                elif current.get("presence_id") != presence_id or current.get(
                    "state"
                ) not in ("normal", "risk", "fail"):
                    current = initial_status("active", "얼굴 감지 중")
                current["timestamp"] = now_iso()
                current["face_detected"] = face is True
                current["presence_id"] = presence_id
                current.setdefault("devices", {})["camera"] = self.camera_connection(
                    pi_name
                )
                self.store.write(pi_name, current)

        elif kind == "event":
            event_kind = message.get("kind")
            if event_kind in ("enter", "leave"):
                with self.lock:
                    entered = event_kind == "enter"
                    if not self._update_observation(
                        pi_name, message, entered, event=True
                    ):
                        return
                    current = initial_status(
                        "active" if entered else "idle",
                        "얼굴 감지" if entered else "얼굴 없음 · 대기 중",
                    )
                    current.update(
                        {
                            "event_id": message.get("id") or message.get("event_id"),
                            "face_detected": entered,
                            "presence_id": message.get("presence_id")
                            if entered
                            else None,
                        }
                    )
                    current["devices"]["camera"] = self.camera_connection(pi_name)
                    self.store.write(pi_name, current, log_event=True)

    def camera_connection(self, pi_name):
        return "연결" if self.connected.get(pi_name) else "연결 끊김"

    def is_current(self, pi_name, event):
        observation = self.observations.get(pi_name)
        if observation is None:
            return True
        return (
            time.monotonic() - observation["last_seen"] < self.timeout
            and observation["face_detected"] is True
            and (
                event["presence_id"] is None
                or observation["presence_id"] == event["presence_id"]
            )
        )

    def snapshot(self) -> dict:
        """상태, 체류 시간, 스트림 가용성을 한 시점의 값으로 반환한다."""
        with self.lock:
            status = self.store.read(self.camera_a)
            status["camera_b_analysis"] = self.store.read(self.camera_b)
            now = time.monotonic()
            camera_a = self._metrics(self.camera_a, now)
            status["camera_metrics"] = {
                "a": camera_a,
                "b": self._metrics(self.camera_b, now),
            }
            for key in ("dwell_sec", "blink_count"):
                if camera_a[key] is not None:
                    status[key] = camera_a[key]
            status["camera_stream_available"] = (
                self.recent_frame(self.camera_a) is not None
            )
            status["camera_b_stream_available"] = (
                self.recent_frame(self.camera_b) is not None
            )
            return status

    def receive_frame(self, camera: str, payload: bytes) -> None:
        now = time.monotonic()
        with self.frame_ready:
            self.frames[camera] = (now, payload)
            self.frame_ready.notify_all()
            if camera != self.camera_a or now - self.last_frame_save < 5.0:
                return
            self.last_frame_save = now
        directory = self.store.captures / "frames"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"frame_{time.time_ns()}.jpg").write_bytes(payload)
        except OSError:
            logging.exception("카메라 프레임 저장 실패")

    def recent_frame(self, camera: str):
        frame = self.frames.get(camera)
        if frame is not None and time.monotonic() - frame[0] < self.timeout:
            return frame
        return None

    def wait_frame(self, camera, previous):
        def available():
            frame = self.recent_frame(camera)
            return self.closed or (frame is not None and frame is not previous)

        with self.frame_ready:
            if (
                self.frame_ready.wait_for(available, timeout=self.timeout)
                and not self.closed
            ):
                return self.frames[camera]
        return None

    def close(self):
        with self.frame_ready:
            self.closed = True
            self.frame_ready.notify_all()
