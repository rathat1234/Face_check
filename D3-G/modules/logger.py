"""기존 카메라 상태 파일과 공용 JSONL 이벤트 저장소."""

import json
import logging
import math
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path


def _finite_float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("유한하지 않은 숫자")
    return value


def _read_json(raw):
    return json.loads(raw, parse_float=_finite_float, parse_constant=_finite_float)


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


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
        self.events = data_dir / "events.jsonl"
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
                value = _read_json(path.read_text(encoding="utf-8"))
                if not isinstance(value, dict) or not isinstance(
                    value.get("devices", {}), dict
                ):
                    raise ValueError("invalid status")
                return value
            except FileNotFoundError:
                pass
            except (OSError, ValueError, RecursionError):
                logging.exception("상태 읽기 실패: %s", path)
        return initial_status()

    def write(self, camera: str, value: dict, log_event=False) -> None:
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
                row = {"received_at": now_iso(), **value, "camera": self.label(camera)}
                with self.events.open("a", encoding="utf-8") as stream:
                    stream.write(
                        json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                    )

    def recent_events(self) -> list:
        """손상된 행이 있어도 나머지 최근 기록을 반환한다."""
        with self.lock:
            try:
                with self.events.open("rb") as stream:
                    lines = deque(stream, maxlen=100)
            except FileNotFoundError:
                return []
            except OSError:
                logging.exception("이벤트 읽기 실패")
                return []
        rows = []
        for line in lines:
            try:
                row = _read_json(line)
                if isinstance(row, dict):
                    rows.append(row)
            except (ValueError, RecursionError):
                logging.warning("손상된 이벤트 행 건너뜀")
        return rows
