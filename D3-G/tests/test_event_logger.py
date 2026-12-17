"""임시 저장소에서 판정 이력, 재전송, 발송 결과를 검사한다."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID

from modules.event_logger import EventLogger
from modules.inference import InferenceWorker
from modules.judge_link import judge
from modules.logger import StatusStore
from modules.mqtt_client import PNG_HEADER, Receiver
from modules.state_manager import StateManager


class EventLogTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = dict(
            team="test",
            pi_name="cam1",
            pi_b_name="cam2",
            heartbeat_timeout_sec=9,
            max_image_bytes=4096,
        )
        self.store = StatusStore(self.root, "cam1", 9)
        self.log = self.store.event_logger
        self.state = StateManager(self.config, self.store)
        self.link = Mock()
        self.link.infer.return_value = (0.5000003, {})
        self.worker = InferenceWorker(self.state, self.link)

    def analyze(self, seq, landmark, device="cam1"):
        event = {
            "event_id": UUID(int=seq).hex,
            "seq": seq,
            "presence_id": "p",
            "diagram_png": PNG_HEADER,
            "landmark_score": landmark,
        }
        self.worker.submit(device, event)
        self.worker._analyze(device, self.worker.pending.pop(device))

    def test_judgment_fields_and_transition_reasons(self):
        for n, landmark in enumerate((0.01, 0.25, 0.25, 0.25, 0.9000123, 0.9), 1):
            self.analyze(n, landmark)
        rows = [json.loads(line) for line in self.log.events.read_bytes().splitlines()]
        self.assertEqual(len(rows), 6)
        self.assertEqual(
            [r["reason"] for r in rows],
            [
                "immediate",
                "pending",
                "pending",
                "three_consecutive",
                "immediate",
                "hold",
            ],
        )
        row = rows[4]
        self.assertEqual(row["event_type"], "judgment")
        self.assertIsNotNone(datetime.fromisoformat(row["timestamp"]).tzinfo)
        self.assertEqual((row["event_id"], row["seq"]), (UUID(int=5).hex, 5))
        self.assertEqual((row["device_id"], row["presence_id"]), ("cam1", "p"))
        expected = judge(0.5000003, 0.9000123)
        for field in ("cnn_score", "landmark_score", "fused_score", "score"):
            self.assertEqual(row[field], expected[field])
        self.assertEqual((row["prev_state"], row["new_state"]), ("warning", "risk"))
        self.assertEqual((rows[3]["state"], rows[3]["level"]), ("risk", "check"))
        self.assertTrue(row["fcm_eligible"])
        self.assertFalse(row["fcm_attempted"])
        self.assertFalse(row["fcm_sent"])
        self.assertEqual(row["fcm_status"], "not_configured")
        self.assertEqual(rows[5]["fcm_status"], "not_required")
        self.assertFalse(self.log.notifications.exists())

    def test_state_log_only_confirmed_changes(self):
        self.state.receive(
            "cam1", "event", dict(kind="enter", id="in", presence_id="p")
        )
        self.assertFalse(self.log.state_log.exists())
        for seq, score in enumerate(
            (0.01, 0.25, 0.25, 0.25, 0.9, 0.9, 0.01, 0.01, 0.01), 1
        ):
            self.analyze(seq, score)
        self.log.record("cam1", "A", dict(event_id="err", event_type="inference_error"))
        self.state.receive(
            "cam1", "event", dict(kind="leave", id="out", presence_id="p")
        )
        rows = [
            json.loads(line)
            for line in (self.root / "state_log.jsonl").read_bytes().splitlines()
        ]
        self.assertEqual(
            [(r["seq"], r["prev_state"], r["new_state"]) for r in rows],
            [
                (1, "active", "normal"),
                (4, "normal", "warning"),
                (5, "warning", "risk"),
                (9, "risk", "normal"),
            ],
        )
        self.assertEqual([r["seq"] for r in rows if r["fcm_eligible"]], [5])
        self.assertEqual(len(self.log.recent_events()), 12)
        for row in rows:
            self.assertTrue(row["state_changed"])
            self.assertEqual((row["device_id"], row["presence_id"]), ("cam1", "p"))
            self.assertEqual(row["event_id"], UUID(int=row["seq"]).hex)
            self.assertIn(row["reason"], ("immediate", "three_consecutive"))
            self.assertIsNotNone(row["fused_score"])

    def test_state_log_duplicate_and_device_isolation_after_restart(self):
        self.analyze(1, 0.9)
        self.analyze(1, 0.9, "cam2")
        restored = EventLogger(self.root)
        row = restored.recent_events()[0]
        self.assertFalse(restored.record("cam1", "A", row))
        rows = [
            json.loads(line) for line in restored.state_log.read_bytes().splitlines()
        ]
        self.assertEqual([r["device_id"] for r in rows], ["cam1", "cam2"])

    def test_state_log_failure_preserves_fcm_and_original_event(self):
        self.log.state_log.mkdir()  # 같은 이름의 디렉터리로 쓰기 실패 유도
        self.worker.sender = Mock()
        with self.assertLogs(level="ERROR"):
            self.analyze(1, 0.9)
        self.worker.sender.submit.assert_called_once_with("cam1", UUID(int=1).hex)
        self.assertEqual(self.store.read("cam1")["level"], "suspect")
        self.assertEqual(self.log.recent_events()[0]["new_state"], "risk")

    def test_concurrent_duplicate_and_device_isolation(self):
        def write(device):
            return self.log.record(
                device,
                "A" if device == "cam1" else "B",
                {"event_id": "same", "event_type": "enter"},
            )

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(write, ["cam1", "cam2"] * 15)), 2)
        self.assertCountEqual(
            [r["device_id"] for r in self.log.recent_events()], ["cam1", "cam2"]
        )

    def test_replay_beyond_dashboard_window_after_restart(self):
        self.analyze(1, 0.9)
        for i in range(2, 105):
            self.log.record(
                "cam1", "A", {"event_id": UUID(int=i).hex, "message": "가" * 500}
            )
        restored = StatusStore(self.root, "cam1", 9)
        rows = restored.recent_events()
        self.assertEqual(len(rows), 100)
        self.assertEqual(rows[0]["event_id"], UUID(int=5).hex)
        first = UUID(int=1)
        submit = Mock()
        receiver = Receiver(self.config, StateManager(self.config, restored), submit)
        receiver.receive("test/cam1/result", json.dumps({"id": first.hex}).encode())
        receiver.receive("test/cam1/diagram", first.bytes + PNG_HEADER)
        submit.assert_not_called()
        self.assertFalse(
            restored.event_logger.record("cam1", "A", {"event_id": first.hex})
        )
        self.assertEqual(len(self.log.events.read_bytes().splitlines()), 104)

    def test_success_failure_and_duplicate_callbacks(self):
        self.analyze(1, 0.9)
        self.analyze(1, 0.9, "cam2")
        self.analyze(2, 0.9)
        before = self.log.events.read_bytes()
        uid = UUID(int=1).hex
        record = self.log.record_fcm_result
        self.assertFalse(record("cam1", UUID(int=2).hex, success=True))
        self.assertTrue(record("cam1", uid, success=True))
        self.assertTrue(record("cam2", uid, success=False))
        self.assertFalse(record("cam1", uid, success=False))
        self.assertEqual(before, self.log.events.read_bytes())
        self.assertEqual(len(self.log.notifications.read_bytes().splitlines()), 2)
        restored = EventLogger(self.root)
        self.assertFalse(restored.record_fcm_result("cam2", uid, success=True))
        rows = restored.recent_events()
        self.assertEqual(
            [r["fcm_status"] for r in rows], ["success", "failed", "not_required"]
        )
        self.assertEqual([r["fcm_attempted"] for r in rows], [True, True, False])
        self.assertEqual([r["fcm_sent"] for r in rows], [True, False, False])

    def test_legacy_rows_and_truncated_tail(self):
        self.log.events.write_bytes(b'{"event_id":"old","camera":"B"}\n{"broken":')
        with self.assertLogs(level="WARNING"):
            restored = EventLogger(self.root)
            self.assertFalse(restored.record("cam2", "B", {"event_id": "old"}))
            self.assertTrue(restored.record("cam1", "A", {"event_id": "new"}))
            self.assertEqual(
                [r["event_id"] for r in restored.recent_events()], ["old", "new"]
            )

    def test_failed_append_keeps_judgment_and_allows_retry(self):
        with (
            patch("modules.event_logger._append", side_effect=OSError("full")),
            self.assertLogs(level="ERROR"),
        ):
            self.analyze(1, 0.9)
        row = self.store.read("cam1")
        self.assertEqual(row["level"], "suspect")
        self.assertFalse(self.store.recorded("cam1", row["event_id"]))
        self.assertTrue(self.log.record("cam1", "A", dict(row, event_type="judgment")))

    def test_leave_keeps_presence_only_in_history(self):
        for kind in ("enter", "leave"):
            self.state.receive(
                "cam1", "event", dict(kind=kind, id=kind, presence_id="p")
            )
        self.assertIsNone(self.store.read("cam1")["presence_id"])
        rows = self.store.recent_events()
        self.assertEqual([r["event_type"] for r in rows], ["enter", "leave"])
        self.assertEqual(rows[-1]["presence_id"], "p")
