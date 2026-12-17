"""장치별 UUID로 판정 이력과 비동기 FCM 결과를 연결하는 JSONL 저장소."""

import json
import logging
import math
import threading
from datetime import datetime
from pathlib import Path

# 기존 화면의 state는 확인 권장과 마비 의심을 모두 risk로 표현한다.
# 로그의 전환 전후 값은 README 5장의 상태 코드로 두 단계를 구분한다.
STATE_CODES = {
    None: "active",
    "normal": "normal",
    "check": "warning",
    "suspect": "risk",
}
TRANSITION_FIELDS = (
    "timestamp",
    "device_id",
    "camera",
    "event_id",
    "seq",
    "presence_id",
    "prev_state",
    "new_state",
    "prev_level",
    "level",
    "raw_level",
    "state_changed",
    "reason",
    "consecutive_count",
    "landmark_score",
    "cnn_score",
    "fused_score",
    "score",
    "fcm_eligible",
)
FCM_ERRORS = {
    "send_failed",
    "sdk_unavailable",
    "queue_full",
    "queue_error",
    "expired",
    "stopped",
}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def entered_suspect(decision):
    return decision.get("state_changed") is True and decision.get("level") == "suspect"


def _finite_float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("유한하지 않은 숫자")
    return value


def read_json(raw):
    return json.loads(raw, parse_float=_finite_float, parse_constant=_finite_float)


def _tail(stream, limit):
    """2초마다 조회되는 대시보드가 누적 로그 전체를 다시 읽지 않게 한다."""
    position = stream.seek(0, 2)
    chunks = []
    count = 0
    while position and count <= limit:
        size = min(position, 65536)
        position -= size
        stream.seek(position)
        chunk = stream.read(size)
        chunks.append(chunk)
        count += chunk.count(b"\n")
    return b"".join(reversed(chunks)).splitlines()[-limit:]


def _rows(path, limit=None):
    try:
        with path.open("rb") as stream:
            for line in stream if limit is None else _tail(stream, limit):
                try:
                    row = read_json(line)
                except (ValueError, RecursionError):
                    logging.warning("%s 손상된 행 건너뜀", path.name)
                    continue
                if isinstance(row, dict):
                    yield row
    except FileNotFoundError:
        return


def _append(path, row):
    data = json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
    with path.open("ab+") as stream:
        # 정전 등으로 끝 행이 잘렸더라도 다음 이벤트와 붙이지 않는다.
        if stream.tell():
            stream.seek(-1, 2)
            if stream.read(1) != b"\n":
                data = b"\n" + data
        stream.write(data + b"\n")


class EventLogger:
    """단일 허브의 MQTT, 추론, 발송 스레드 간 중복 검사와 추가를 직렬화한다."""

    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.events = data_dir / "events.jsonl"
        self.state_log = data_dir / "state_log.jsonl"
        self.notifications = data_dir / "notifications.jsonl"
        self._lock = threading.Lock()
        self._seen = set()
        self._legacy = set()
        self._eligible = set()
        self._unclaimed = set()
        self._inflight = set()
        self._results = {}
        # 화면의 최근 100건과 별개로 재시작 시 전체 이력에서 식별자를 복구한다.
        for row in _rows(self.events):
            self._remember(row)
        try:
            for row in _rows(self.notifications):
                device, uid = row.get("device_id"), row.get("event_id")
                if (
                    isinstance(device, str)
                    and isinstance(uid, str)
                    and (device, uid) in self._eligible
                    and type(row.get("fcm_sent")) is bool
                ):
                    self._results[device, uid] = self._result_fields(
                        row["fcm_sent"],
                        row.get("fcm_completed_at"),
                        row.get("fcm_error"),
                    )
        except OSError:
            logging.exception("FCM 발송 이력 읽기 실패")

    def _remember(self, row):
        uid = row.get("event_id")
        if not isinstance(uid, str) or not uid:
            return
        device = row.get("device_id")
        if not isinstance(device, str):
            # 기존 행에는 실제 장치명 대신 A/B가 있고, 초기 A 기록은 이마저 없다.
            camera = "B" if row.get("camera") == "B" else "A"
            self._legacy.add((camera, uid))
            return
        self._seen.add((device, uid))
        if row.get("fcm_eligible") is True:
            self._eligible.add((device, uid))

    def _contains(self, device, camera, uid):
        return (device, uid) in self._seen or (camera, uid) in self._legacy

    def recorded(self, device, camera, uid):
        with self._lock:
            return self._contains(device, camera, uid)

    def record(self, device, camera, value):
        """같은 장치에서 같은 UUID를 한 번만 기록한다. 서로 다른 판정은 유지한다."""
        uid = value.get("event_id")
        with self._lock:
            if self._contains(device, camera, uid):
                return False
            eligible = value.get("event_type") == "judgment" and entered_suspect(value)
            pending = eligible and value.get("fcm_status") == "pending"
            row = {
                **value,
                "timestamp": value.get("timestamp") or now_iso(),
                "received_at": now_iso(),
                "device_id": device,
                "camera": camera,
                "fcm_eligible": eligible,
                "fcm_attempted": False,
                "fcm_sent": False,
                "fcm_status": "not_configured" if eligible else "not_required",
            }
            if row.get("event_type") == "judgment":
                row["prev_state"] = STATE_CODES[row["prev_level"]]
                row["new_state"] = STATE_CODES[row["level"]]
            if pending:
                row["fcm_status"] = "pending"
            _append(self.events, row)
            self._remember(row)
            if pending:
                self._unclaimed.add((device, uid))
            if row.get("event_type") == "judgment" and row.get("state_changed") is True:
                transition = {field: row.get(field) for field in TRANSITION_FIELDS}
                try:
                    _append(self.state_log, transition)
                except OSError:
                    # 전환 로그 저장이 실패해도 원본 판정과 FCM 발송은 유지한다.
                    logging.exception("상태 전환 로그 기록 실패: %s %s", device, uid)
            return True

    def claim_fcm(self, device_id, event_id):
        """현재 실행에서 새로 기록한 발송 대상만 한 번 인계한다."""
        key = (device_id, event_id)
        with self._lock:
            if key not in self._unclaimed:
                return False
            self._unclaimed.remove(key)
            self._inflight.add(key)
            return True

    @staticmethod
    def _result_fields(success, completed_at, error=None):
        if success:
            error = None
        elif not isinstance(error, str) or error not in FCM_ERRORS:
            error = "send_failed"
        return {
            "fcm_completed_at": completed_at,
            "fcm_attempted": success or error == "send_failed",
            "fcm_sent": success,
            "fcm_status": "success" if success else "failed",
            "fcm_error": error,
        }

    def record_fcm_result(self, device_id, event_id, *, success: bool, error=None):
        """실제 발송 모듈이 호출할 최종 결과 기록. 인증 정보나 응답 원문은 받지 않는다."""
        if type(success) is not bool:
            raise ValueError("success must be bool")
        key = (device_id, event_id)
        with self._lock:
            if key not in self._eligible or key in self._results:
                return False
            result = self._result_fields(success, now_iso(), error)
            self._unclaimed.discard(key)
            self._inflight.discard(key)
            self._results[key] = result
            _append(
                self.notifications,
                {"device_id": device_id, "event_id": event_id, **result},
            )
            return True

    def _merge_result(self, device, row):
        uid = row.get("event_id")
        if not isinstance(device, str) or not isinstance(uid, str):
            return
        key = (device, uid)
        result = self._results.get(key)
        if result:
            row.update(result)
            row["alert_status"] = "발송 성공" if result["fcm_sent"] else "발송 실패"
        elif (
            row.get("fcm_status") == "pending"
            and key not in self._unclaimed
            and key not in self._inflight
        ):
            # 재시작 전의 미완료 요청은 전달 여부를 확정할 수 없다.
            row.update(
                fcm_status="unknown",
                fcm_attempted=None,
                fcm_sent=None,
                alert_status="발송 결과 미확인",
            )

    def merge_current_result(self, device, row):
        with self._lock:
            self._merge_result(device, row)

    def recent_events(self):
        """기존 /api/events의 행 수와 순서를 유지하며 발송 결과를 합친다."""
        with self._lock:
            try:
                rows = list(_rows(self.events, limit=100))
            except OSError:
                logging.exception("이벤트 읽기 실패")
                return []
            for row in rows:
                self._merge_result(row.get("device_id"), row)
            return rows
