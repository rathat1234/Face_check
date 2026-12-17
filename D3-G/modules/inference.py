"""AI-G 직렬 추론과 결과 반영."""

import logging
import math
import threading
import time
from collections import OrderedDict

from .aig_link import AIGLink
from .event_logger import entered_suspect
from .judge_link import judge
from .logger import initial_status
from .state_manager import StateManager


class InferenceWorker:
    """AI-G는 한 번에 하나만 처리하고 카메라별 최신 대기 요청은 하나만 둔다."""

    def __init__(self, state: StateManager, link: AIGLink, sender=None):
        self.state = state
        self.store = state.store
        self.link = link
        self.sender = sender
        self.ready = threading.Condition(state.lock)
        self.pending = OrderedDict()
        self.closed = False
        self.thread = threading.Thread(target=self._run, name="AI-G")

    def start(self):
        self.thread.start()

    def close(self):
        with self.ready:
            self.closed = True
            self.pending.clear()
            self.ready.notify_all()
        self.link.close()
        self.thread.join()

    def submit(self, camera: str, event: dict) -> None:
        with self.ready:
            if not self.closed and self.state.prepare(camera, event):
                self.pending[camera] = event
                self.ready.notify()

    def _run(self):
        while True:
            with self.ready:
                self.ready.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                camera, event = self.pending.popitem(last=False)
                if not self.state.is_current(camera, event):
                    continue
            try:
                self._analyze(camera, event)
            except Exception as error:
                with self.ready:
                    if self.closed:
                        return
                    logging.exception("추론 실패: %s %s", camera, event["event_id"])
                    if self.state.is_current(camera, event):
                        try:
                            self._failed(camera, event, error)
                        except Exception:
                            logging.exception("실패 상태 기록 오류: %s", camera)

    def _failed(self, camera, event, error):
        self.state.interrupt(camera)
        status = initial_status("fail", f"AI-G 추론 실패: {str(error)[:120]}")
        status.update(
            {
                "event_id": event["event_id"],
                "seq": event.get("seq"),
                "presence_id": event["presence_id"],
                "face_detected": True,
            }
        )
        status["devices"].update(
            {"camera": self.state.camera_connection(camera), "aig": "오류"}
        )
        self.store.write(
            camera,
            status,
            log_event=True,
            log_fields={"event_type": "inference_error", "reason": "inference_error"},
        )

    def _analyze(self, pi_name: str, event: dict) -> None:
        """통신 중에는 잠금을 풀고 응답 시 같은 얼굴이 남아 있는지 다시 확인한다."""
        event_id = event["event_id"]
        raw = event["landmark_score"]
        if isinstance(raw, bool) or raw is None:
            raise ValueError("invalid landmark_score")
        landmark = float(raw)
        if not math.isfinite(landmark):
            raise ValueError("invalid landmark_score")
        image_bytes = event["diagram_png"]
        if image_bytes is None:
            raise ValueError("diagram image exceeds max_image_bytes")
        started = time.monotonic()
        request_id = f"{self.store.label(pi_name).lower()}-{event_id}"
        cnn_score, class_scores = self.link.infer(image_bytes, request_id)
        result = judge(cnn_score, landmark)
        image_name = f"{event_id if pi_name == self.state.camera_a else request_id}.png"
        diagram_dir = self.store.captures / "diagrams"
        with self.ready:
            if self.closed or not self.state.is_current(pi_name, event):
                return
            diagram_dir.mkdir(parents=True, exist_ok=True)
            (diagram_dir / image_name).write_bytes(image_bytes)
            decision = self.state.apply_judgment(pi_name, result)
            status = {
                **decision,
                "face_detected": True,
                "presence_id": event["presence_id"],
                "seq": event.get("seq"),
                "score": result["score"],
                "cnn_score": round(cnn_score, 4),
                "landmark_score": round(landmark, 4),
                "latency_sec": round(time.monotonic() - started, 2),
                "image_url": f"/captures/diagrams/{image_name}",
                "alert_status": "발송 대상(미연동)"
                if entered_suspect(decision)
                else "미발송",
                "event_id": event_id,
                "devices": {
                    "d3g": "연결",
                    "aig": "m30 NPU",
                    "camera": self.state.camera_connection(pi_name),
                    "sms": "미연동",
                },
                "class_scores": class_scores,
            }
            notify = self.sender is not None and entered_suspect(decision)
            if notify:
                status.update(alert_status="발송 대기", fcm_status="pending")
            recorded = self.store.write(
                pi_name,
                status,
                log_event=True,
                log_fields={
                    "event_type": "judgment",
                    "cnn_score": result["cnn_score"],
                    "landmark_score": result["landmark_score"],
                    "fused_score": result["fused_score"],
                },
            )
        # 상태 잠금을 해제한 뒤 전달한다. 알림 오류로 추론 상태를 변경하지 않는다.
        if notify and recorded:
            try:
                self.sender.submit(pi_name, event_id)
            except Exception:
                logging.error("FCM 큐 등록 실패 %s %s", pi_name, event_id)
                try:
                    self.store.event_logger.record_fcm_result(
                        pi_name, event_id, success=False, error="queue_error"
                    )
                except Exception:
                    logging.error("FCM 결과 기록 실패 %s %s", pi_name, event_id)
        logging.info(
            "판정 %s %s: %s → %s (%s)",
            pi_name,
            event_id,
            result["level"],
            decision["level"],
            result["score"],
        )
