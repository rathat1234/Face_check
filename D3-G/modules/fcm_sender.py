"""마비 의심 진입 알림을 추론 및 MQTT 스레드와 분리한다."""

import logging
import os
import queue
import threading
import time
from datetime import timedelta


class FirebaseTransport:
    """Android 앱이 등록한 FID로 발송한다. 인증 및 SDK 로드는 발송 스레드에서만 한다."""

    def __init__(self, fid):
        self._fid = fid
        self._app = None

    def send(self, camera):
        import firebase_admin
        from firebase_admin import messaging

        if self._app is None:
            self._app = firebase_admin.initialize_app(
                options={"httpTimeout": 8}, name="d3g-alerts"
            )
        message = messaging.Message(
            fid=self._fid,
            notification=messaging.Notification(
                title="상태 확인 요청",
                body=f"카메라 {camera}에서 이상 징후가 감지됐습니다. 대상자의 상태를 확인해 주세요.",
            ),
            android=messaging.AndroidConfig(
                priority="high",
                ttl=timedelta(seconds=60),
                notification=messaging.AndroidNotification(
                    channel_id="risk_alert", visibility="private"
                ),
            ),
        )
        return messaging.send(message, app=self._app)

    def close(self):
        if self._app is not None:
            import firebase_admin

            firebase_admin.delete_app(self._app)
            self._app = None


class FCMSender:
    """허브 하나당 발송 작업자 하나. 판정별 최초 요청만 큐에 넣는다."""

    def __init__(self, store, transport, *, capacity=32):
        self.store = store
        self.log = store.event_logger
        self.transport = transport
        self._queue = queue.Queue(maxsize=capacity)
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="FCM", daemon=True)

    @classmethod
    def from_env(cls, store):
        fid = os.environ.get("D3G_FCM_FID", "").strip()
        if not fid:
            logging.info("FCM 비활성화: D3G_FCM_FID 미설정")
            return None
        return cls(store, FirebaseTransport(fid))

    def start(self):
        self._thread.start()

    def close(self):
        # main에서 추론 작업자 종료 후 호출하므로 더 이상 새 요청이 들어오지 않는다.
        self._stopping.set()
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            logging.warning("FCM 종료 대기 시간 초과")

    def submit(self, device_id, event_id):
        if not self.log.claim_fcm(device_id, event_id):
            return False
        if self._stopping.is_set():
            self._finish(device_id, event_id, "stopped")
            return False
        try:
            self._queue.put_nowait((device_id, event_id, time.monotonic()))
            return True
        except queue.Full:
            self._finish(device_id, event_id, "queue_full")
            return False

    def _finish(self, device_id, event_id, error):
        # SDK 예외 원문에는 수신 식별자, 경로, 인증 관련 정보가 포함될 수 있다.
        if error:
            logging.warning("FCM 실패 %s %s: %s", device_id, event_id, error)
        try:
            self.log.record_fcm_result(
                device_id, event_id, success=error is None, error=error
            )
        except Exception:
            logging.error("FCM 결과 기록 실패 %s %s", device_id, event_id)

    def _run(self):
        try:
            while not self._stopping.is_set() or not self._queue.empty():
                try:
                    device, uid, queued_at = self._queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                error = None
                try:
                    if time.monotonic() - queued_at >= 60:
                        error = "expired"
                    elif not self.transport.send(self.store.label(device)):
                        error = "send_failed"
                except ImportError:
                    error = "sdk_unavailable"
                except Exception:
                    error = "send_failed"
                self._finish(device, uid, error)
        finally:
            try:
                self.transport.close()
            except Exception:
                logging.warning("FCM SDK 종료 실패")
