"""발송 대상, 비동기 처리, SDK 요청을 실제 수신자 없이 검사한다."""

import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID

from modules.fcm_sender import FCMSender, FirebaseTransport
from modules.inference import InferenceWorker
from modules.logger import StatusStore
from modules.mqtt_client import PNG_HEADER
from modules.state_manager import StateManager


class SenderTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = StatusStore(self.root, "a", 9)
        self.log = self.store.event_logger
        self.transport = Mock()
        self.transport.send.return_value = "accepted"
        self.sender = FCMSender(self.store, self.transport)
        self.sender.start()
        self.addCleanup(self.sender.close)
        state = StateManager(
            dict(pi_name="a", pi_b_name="b", heartbeat_timeout_sec=9), self.store
        )
        link = Mock()
        link.infer.return_value = (0.5, {})
        self.worker = InferenceWorker(state, link, self.sender)

    def analyze(self, seq, score, camera="a"):
        self.worker.submit(
            camera,
            dict(
                seq=seq,
                event_id=UUID(int=seq).hex,
                presence_id="p",
                diagram_png=PNG_HEADER,
                landmark_score=score,
            ),
        )
        self.worker._analyze(camera, self.worker.pending.pop(camera))

    def test_transition_hold_recovery_and_reentry(self):
        for seq, score in enumerate(
            (0.01, 0.25, 0.25, 0.25, 0.9, 0.9, 0.01, 0.01, 0.01, 0.9), 1
        ):
            self.analyze(seq, score)
        self.sender.close()
        rows = self.store.recent_events()
        self.assertEqual([row["seq"] for row in rows if row["fcm_sent"]], [5, 10])
        self.assertEqual(self.transport.send.call_count, 2)
        self.assertEqual(self.store.read("a")["alert_status"], "발송 성공")
        self.assertEqual(self.store.read("a")["level"], "suspect")
        restarted = StatusStore(self.root, "a", 9)
        self.assertFalse(restarted.event_logger.claim_fcm("a", UUID(int=10).hex))
        self.assertEqual(restarted.read("a")["fcm_status"], "success")

    def test_blocked_delivery_does_not_hold_state_or_overwrite_newer_event(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(camera):
            entered.set()
            release.wait(5)
            return "accepted"

        self.transport.send.side_effect = slow
        self.analyze(1, 0.9)
        self.assertTrue(entered.wait(2))
        self.assertFalse(self.sender.submit("a", UUID(int=1).hex))
        self.assertEqual(self.store.read("a")["fcm_status"], "pending")
        self.analyze(2, 0.9)
        self.analyze(1, 0.9, "b")
        self.assertFalse(release.is_set())
        self.assertEqual(self.store.read("a")["seq"], 2)
        release.set()
        self.sender.close()
        self.assertEqual(self.transport.send.call_count, 2)
        self.assertEqual(self.store.read("a")["alert_status"], "미발송")
        self.assertEqual(self.store.read("b")["alert_status"], "발송 성공")
        self.assertEqual(
            [r["fcm_status"] for r in self.store.recent_events()],
            ["success", "not_required", "success"],
        )

    def test_failure_isolated_and_sensitive_text_not_logged(self):
        secret = "sensitive-test-value"
        self.transport.send.side_effect = [RuntimeError(secret), "accepted"]
        with self.assertLogs(level="WARNING") as captured:
            self.analyze(1, 0.9)
            self.analyze(2, 0.9)
            self.analyze(1, 0.9, "b")
            self.sender.close()
        self.assertEqual(self.transport.send.call_count, 2)
        self.assertEqual(self.store.read("a")["level"], "suspect")
        self.assertEqual(self.store.read("b")["level"], "suspect")
        rows = self.store.recent_events()
        self.assertEqual(rows[0]["fcm_status"], "failed")
        self.assertEqual(rows[0]["fcm_error"], "send_failed")
        self.assertTrue(rows[0]["fcm_attempted"])
        self.assertTrue(rows[-1]["fcm_sent"])
        self.assertNotIn(secret, str(captured.output))
        for path in self.root.glob("*.json*"):
            self.assertNotIn(secret, path.read_text(encoding="utf-8"))

    def test_missing_sdk_does_not_break_judgment(self):
        self.transport.send.side_effect = ImportError()
        with self.assertLogs(level="WARNING"):
            self.analyze(1, 0.9)
            self.sender.close()
        status = self.store.read("a")
        self.assertEqual((status["state"], status["level"]), ("risk", "suspect"))
        self.assertEqual(status["fcm_error"], "sdk_unavailable")
        self.assertFalse(status["fcm_attempted"])

    def test_disabled_when_fid_absent(self):
        with patch.dict("os.environ", {"D3G_FCM_FID": "  "}):
            self.assertIsNone(FCMSender.from_env(self.store))

    def test_queue_error_keeps_confirmed_state(self):
        with (
            patch.object(self.sender, "submit", side_effect=RuntimeError()),
            self.assertLogs(level="ERROR"),
        ):
            self.analyze(1, 0.9)
        row = self.store.read("a")
        self.assertEqual(row["level"], "suspect")
        self.assertEqual(row["fcm_error"], "queue_error")
        self.assertFalse(row["fcm_attempted"])
        self.transport.send.assert_not_called()

    def test_no_replay_of_pending_request_after_restart(self):
        self.log.record(
            "a",
            "A",
            dict(
                event_id="u",
                event_type="judgment",
                level="suspect",
                prev_level="normal",
                state_changed=True,
                fcm_status="pending",
            ),
        )
        restarted = StatusStore(self.root, "a", 9)
        self.assertFalse(restarted.event_logger.claim_fcm("a", "u"))
        self.assertEqual(restarted.recent_events()[0]["fcm_status"], "unknown")

    def test_full_queue_does_not_block_or_retry(self):
        small = FCMSender(self.store, self.transport, capacity=1)
        self.worker.sender = small
        self.analyze(1, 0.9)
        with self.assertLogs(level="WARNING"):
            self.analyze(1, 0.9, "b")
        self.assertEqual(self.store.read("b")["fcm_error"], "queue_full")
        self.assertFalse(self.store.read("b")["fcm_attempted"])
        small.start()
        small.close()
        self.transport.send.assert_called_once_with("A")


class FirebaseSDKTests(unittest.TestCase):
    def test_fid_and_android_payload_without_network(self):
        try:
            import firebase_admin
        except ImportError:
            self.skipTest("requirements-fcm.txt 설치 시 실행")
        from google.auth.credentials import AnonymousCredentials

        transport = FirebaseTransport("test-fid")
        response = Mock(status_code=200)
        response.json.return_value = {"name": "projects/demo/messages/accepted"}
        with (
            patch.dict("os.environ", {"GOOGLE_CLOUD_PROJECT": "demo"}),
            patch("google.auth.default", return_value=(AnonymousCredentials(), "demo")),
            patch("requests.sessions.Session.send", return_value=response) as send,
        ):
            try:
                # Windows의 SDK 종료 과정은 asyncio 루프용 로컬 socketpair를 생성한다.
                with patch(
                    "socket.socket.connect",
                    side_effect=AssertionError("external connection"),
                ):
                    self.assertEqual(
                        transport.send("A"), "projects/demo/messages/accepted"
                    )
            finally:
                transport.close()
        send.assert_called_once()
        request = send.call_args.args[0]
        self.assertTrue(request.url.endswith("/projects/demo/messages:send"))
        message = json.loads(request.body)["message"]
        self.assertEqual(message["fid"], "test-fid")
        self.assertEqual(message["android"]["notification"]["channel_id"], "risk_alert")
        self.assertEqual(message["android"]["priority"], "high")
        self.assertIn("카메라 A", message["notification"]["body"])
        self.assertNotIn("data", message)
        with self.assertRaises(ValueError):
            firebase_admin.get_app("d3g-alerts")
