"""카메라 상태 파일 저장 및 이벤트 기록 연결."""

import json
import logging
import threading
import time
from pathlib import Path

from .event_logger import EventLogger, now_iso, read_json


def initial_status(state="offline", message="Pi 5 데이터 대기 중"):
    return {
        "state": state,
        "face_detected": False,
        "score": None,
        "blink_count": None,
        "dwell_sec": None,
        "latency_sec": None,
        "image_url": None,
        "alert_status": "미연동",
        "message": message,
        "timestamp": now_iso(),
        "devices": {
            "d3g": "연결",
            "aig": "미확인",
            "camera": "미확인",
            "sms": "미연동",
        },
    }


class StatusStore:
    """카메라별 원자적 상태 교체와 이벤트 조회를 직렬화한다."""

    def __init__(self, data_dir: Path, camera_a: str, timeout: float):
        self.captures = data_dir / "captures"
        self.captures.mkdir(parents=True, exist_ok=True)
        self.event_logger = EventLogger(data_dir)
        self.events = self.event_logger.events
        self.camera_a = camera_a
        self.timeout = timeout
        self.lock = threading.RLock()

    def label(self, camera: str) -> str:
        return "A" if camera == self.camera_a else "B"

    def status_path(self, camera: str) -> Path:
        name = "status.json" if camera == self.camera_a else "status_b.json"
        return self.events.with_name(name)

    def read(self, camera: str) -> dict:
        if camera is None:
            return initial_status()
        path = self.status_path(camera)
        with self.lock:
            try:
                if time.time() - path.stat().st_mtime > self.timeout:
                    return initial_status("offline", "Pi 5 MQTT heartbeat 시간 초과")
                value = read_json(path.read_text(encoding="utf-8"))
                if not isinstance(value, dict) or not isinstance(
                    value.get("devices", {}), dict
                ):
                    raise ValueError("invalid status")
                self.event_logger.merge_current_result(camera, value)
                return value
            except FileNotFoundError:
                pass
            except (OSError, ValueError, RecursionError):
                logging.exception("상태 읽기 실패: %s", path)
        return initial_status()

    def recorded(self, camera, uid):
        return self.event_logger.recorded(camera, self.label(camera), uid)

    def write(
        self, camera: str, value: dict, log_event=False, *, log_fields=None
    ) -> bool:
        """상태 저장 후 새 이벤트를 기록했을 때만 True를 반환한다."""
        path = self.status_path(camera)
        with self.lock:
            value["timestamp"] = value.get("timestamp") or now_iso()
            tmp = path.with_suffix(".tmp")
            try:
                tmp.write_text(
                    json.dumps(value, ensure_ascii=False, allow_nan=False),
                    encoding="utf-8",
                )
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
            if log_event:
                try:
                    return self.event_logger.record(
                        camera, self.label(camera), {**value, **(log_fields or {})}
                    )
                except (OSError, ValueError, TypeError):
                    # 로그 오류를 AI-G 추론 실패로 오인해 확정 상태를 덮어쓰지 않는다.
                    logging.exception(
                        "이벤트 기록 실패: %s %s", camera, value.get("event_id")
                    )
            return False

    def recent_events(self) -> list:
        return self.event_logger.recent_events()
