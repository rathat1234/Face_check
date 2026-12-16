"""장치별 판정 상태. hub는 MQTT 및 추론 스레드에서 공통 LOCK으로 호출한다."""
import math
from dataclasses import dataclass
from typing import Optional


LEVELS = {"idle": None, "normal": "normal", "warning": "check", "risk": "suspect"}
WARNING_EXIT = 0.43
RISK_EXIT = 0.68
REQUIRED_COUNT = 3


@dataclass
class _Session:
    presence_id: str
    state: str = "idle"
    candidate: Optional[str] = None
    count: int = 0
    last_seq: Optional[int] = None

    def clear_count(self):
        self.candidate = None
        self.count = 0


def _target(state, level, fused_score):
    # 진입은 judge_link의 v6 판정, 해제는 README 5.3의 43/68점 기준.
    if level == "suspect":
        return "risk"
    if state == "risk":
        if fused_score >= RISK_EXIT:
            return "risk"
        return "warning" if fused_score >= WARNING_EXIT else "normal"
    if state == "warning":
        return "warning" if fused_score >= WARNING_EXIT else "normal"
    return "warning" if level == "check" else "normal"


class StateManager:
    def __init__(self):
        self._sessions = {}
        self._closed = set()
        self._seen = set()

    def remember(self, device_id, event_id):
        self._seen.add((device_id, event_id))

    def seen(self, device_id, event_id):
        return (device_id, event_id) in self._seen

    def start(self, device_id, presence_id):
        """같은 세션의 반복 enter/heartbeat는 누적 횟수를 보존한다."""
        if not presence_id or (device_id, presence_id) in self._closed:
            return False
        current = self._sessions.get(device_id)
        if current is None or current.presence_id != presence_id:
            self.end(device_id)
            self._sessions[device_id] = _Session(presence_id)
        return True

    def end(self, device_id, presence_id=None):
        """지연된 leave는 다른 세션을 종료하지 않는다."""
        current = self._sessions.get(device_id)
        if presence_id:
            self._closed.add((device_id, presence_id))
        if current is None or (presence_id and current.presence_id != presence_id):
            return False
        self._closed.add((device_id, current.presence_id))
        del self._sessions[device_id]
        return True

    def is_current(self, device_id, presence_id, seq=None):
        current = self._sessions.get(device_id)
        return (current is not None and current.presence_id == presence_id
                and (seq is None or current.last_seq is None or seq > current.last_seq))

    def interrupt(self, device_id):
        """추론 오류는 연속 횟수만 끊는다. 정상 복귀로 계산하지 않는다."""
        current = self._sessions.get(device_id)
        if current:
            current.clear_count()

    def update(self, device_id, event_id, presence_id, seq, level, fused_score):
        """유효한 새 샘플에만 전환 결과를 반환한다. 중복 및 지연 결과는 None."""
        if not event_id or self.seen(device_id, event_id):
            return None
        if level not in ("normal", "check", "suspect") or not math.isfinite(fused_score):
            raise ValueError("invalid judgment")
        if not 0.0 <= fused_score <= 1.0:
            raise ValueError("fused_score outside [0, 1]")
        if not self.start(device_id, presence_id) or not self.is_current(device_id, presence_id, seq):
            return None

        self.remember(device_id, event_id)
        session = self._sessions[device_id]
        if seq is not None:
            session.last_seq = seq
        prev = session.state
        target = _target(prev, level, fused_score)
        if target == prev:
            session.clear_count()
            reason = "hold"
            count = 0
        else:
            if session.candidate != target:
                session.candidate = target
                session.count = 0
            session.count += 1
            count = session.count
            immediate = target == "risk" or (prev == "idle" and target == "normal")
            if immediate or count >= REQUIRED_COUNT:
                session.state = target
                reason = "immediate" if immediate else "three_consecutive"
                session.clear_count()
            else:
                reason = "pending"

        return {
            "prev_state": prev,
            "state": session.state,
            "level": LEVELS[session.state],
            "raw_level": level,
            "candidate_state": session.candidate,
            "consecutive_count": count,
            "state_changed": prev != session.state,
            "reason": reason,
        }
