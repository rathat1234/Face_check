"""카메라 관측값, 상태 전환과 대시보드 스냅샷."""

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Optional, Set

from .judge_link import LEVEL_MESSAGES, load_params
from .logger import StatusStore, initial_status, now_iso


# 대시보드는 check와 suspect 모두 state=risk로 받고 level로 구분한다.
DASHBOARD_STATE = {
    None: "active",
    "normal": "normal",
    "check": "risk",
    "suspect": "risk",
}


@dataclass
class _Session:
    """한 장치의 한 재실 구간. level은 확정 전까지 None이다."""

    presence_id: Optional[str]
    rules: dict
    level: Optional[str] = None
    candidate: Optional[str] = None
    count: int = 0
    last_seq: Optional[int] = None
    seen: Set[str] = field(default_factory=set)

    def clear_count(self):
        self.candidate = None
        self.count = 0

    def _target(self, raw_level, fused_score):
        # 진입은 v6 단일 판정, 해제는 README 5.3의 반올림 전 점수 기준.
        if raw_level == "suspect":
            return "suspect"
        if self.level == "suspect" and fused_score >= self.rules["suspect_exit"]:
            return "suspect"
        if self.level in ("check", "suspect"):
            return "check" if fused_score >= self.rules["check_exit"] else "normal"
        return raw_level

    def update(self, raw_level, fused_score):
        if raw_level not in LEVEL_MESSAGES or not 0 <= fused_score <= 1:
            raise ValueError("invalid judgment")
        previous = self.level
        target = self._target(raw_level, fused_score)
        if target == previous:
            self.clear_count()
            count = 0
            reason = "hold"
        else:
            if self.candidate != target:
                self.candidate = target
                self.count = 0
            self.count += 1
            count = self.count
            immediate = target == "suspect" or (previous is None and target == "normal")
            if immediate or count >= self.rules["required_count"]:
                self.level = target
                self.clear_count()
                if immediate:
                    reason = "immediate"
                else:
                    # 기존 3회 전환 로그의 사유 코드를 유지한다.
                    reason = "three_consecutive" if count == 3 else "consecutive"
            else:
                reason = "pending"

        return {
            "state": DASHBOARD_STATE[self.level],
            "level": self.level,
            "prev_level": previous,
            "raw_level": raw_level,
            "candidate_level": self.candidate,
            "consecutive_count": count,
            "state_changed": self.level != previous,
            "reason": reason,
            "message": LEVEL_MESSAGES.get(self.level, "얼굴 감지 · 판정 대기 중"),
        }


class StateManager:
    """MQTT와 추론 작업자가 같은 관측 상태를 기준으로 읽고 쓰도록 한다."""

    def __init__(self, config: dict, store: StatusStore):
        self.store = store
        self.lock = store.lock
        self.camera_a = config["pi_name"]
        self.camera_b = config["pi_b_name"]
        self.timeout = config["heartbeat_timeout_sec"]
        self._transition_rules = load_params()["state_transition"]
        self.connected = {}
        self.observations = {}
        self._sessions = {}
        self.frames = {}
        self.frame_ready = threading.Condition(self.lock)
        self.last_frame_save = 0.0
        self.closed = False

    def _update_observation(self, pi_name, message, face_detected, *, event=False):
        presence_id = message.get("presence_id")
        now = time.monotonic()
        previous = self.observations.get(pi_name, {})
        fresh = bool(previous) and now - previous["last_seen"] < self.timeout
        session = self._sessions.get(pi_name)
        previous_id = previous.get("presence_id") or (
            session.presence_id if session else None
        )
        ts = message.get("ts")
        if type(ts) not in (float, int) or not math.isfinite(ts):
            ts = None
        last_ts = previous.get("ts")
        if fresh and ts is not None and last_ts is not None and ts < last_ts:
            return False
        new_presence = (
            previous_id is not None
            and presence_id is not None
            and previous_id != presence_id
        )
        if event and face_detected is False and new_presence:
            return False

        same_presence = fresh and previous["face_detected"] is True and not new_presence
        if event and face_detected and same_presence and previous_id == presence_id:
            return False  # 중복 입장이 확정 상태를 덮어쓰지 않도록 한다.
        if face_detected is not True or new_presence or (previous and not fresh):
            self._sessions.pop(pi_name, None)
        elif presence_id is None:
            presence_id = previous_id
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
        self.observations[pi_name] = {
            "ts": ts if ts is not None or not fresh else last_ts,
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
                if not self._update_observation(pi_name, message, face):
                    return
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
                elif (
                    pi_name not in self._sessions
                    or current.get("presence_id") != presence_id
                    or current.get("state") not in ("normal", "risk", "active", "fail")
                ):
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
                    presence = message.get("presence_id") or self.observations.get(
                        pi_name, {}
                    ).get("presence_id")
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
                    self.store.write(
                        pi_name,
                        current,
                        log_event=True,
                        log_fields={"event_type": event_kind, "presence_id": presence},
                    )

    def camera_connection(self, pi_name):
        return "연결" if self.connected.get(pi_name) else "연결 끊김"

    def prepare(self, pi_name, event):
        """큐에 넣기 전에 순서를 검사하고, 처리 중인 요청을 현재 세션에 묶는다."""
        if not self.is_current(pi_name, event):
            return False
        observation = self.observations.get(pi_name, {})
        presence = event["presence_id"] or observation.get("presence_id")
        session = self._sessions.get(pi_name)
        if session is None or session.presence_id != presence:
            session = self._sessions[pi_name] = _Session(
                presence, self._transition_rules
            )
        # MQTT 재전송 캐시에서 밀려난 UUID도 같은 재실 중에는 다시 세지 않는다.
        uid = event["event_id"]
        if uid in session.seen:
            return False
        seq = event.get("seq")
        if seq is not None:
            if session.last_seq is not None and seq <= session.last_seq:
                return False
            session.last_seq = seq
        session.seen.add(uid)
        event["presence_id"] = presence
        event["_session"] = session
        return True

    def is_current(self, pi_name, event):
        if "_session" in event and event["_session"] is not self._sessions.get(pi_name):
            return False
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

    def apply_judgment(self, pi_name, result):
        """작업자가 현재 세션을 확인한 뒤 같은 잠금 안에서 호출한다."""
        return self._sessions[pi_name].update(result["level"], result["fused_score"])

    def interrupt(self, pi_name):
        """추론 실패는 연속 횟수만 끊고 정상 복귀로 계산하지 않는다."""
        self._sessions[pi_name].clear_count()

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
            status["camera_landmarks_stream_available"] = (
                self.recent_frame(self.camera_a, "frame_landmarks") is not None
            )
            status["camera_b_landmarks_stream_available"] = (
                self.recent_frame(self.camera_b, "frame_landmarks") is not None
            )
            return status

    def receive_frame(self, camera: str, payload: bytes, kind="frame") -> None:
        now = time.monotonic()
        key = camera if kind == "frame" else (camera, kind)
        with self.frame_ready:
            self.frames[key] = (now, payload)
            self.frame_ready.notify_all()
            if kind != "frame" or camera != self.camera_a or now - self.last_frame_save < 5.0:
                return
            self.last_frame_save = now
        directory = self.store.captures / "frames"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"frame_{time.time_ns()}.jpg").write_bytes(payload)
        except OSError:
            logging.exception("카메라 프레임 저장 실패")

    def recent_frame(self, camera: str, kind="frame"):
        key = camera if kind == "frame" else (camera, kind)
        frame = self.frames.get(key)
        if frame is not None and time.monotonic() - frame[0] < self.timeout:
            return frame
        return None

    def wait_frame(self, camera, previous, kind="frame"):
        def available():
            frame = self.recent_frame(camera, kind)
            return self.closed or (frame is not None and frame is not previous)

        with self.frame_ready:
            if (
                self.frame_ready.wait_for(available, timeout=self.timeout)
                and not self.closed
            ):
                return self.recent_frame(camera, kind)
        return None

    def close(self):
        with self.frame_ready:
            self.closed = True
            self.frame_ready.notify_all()
