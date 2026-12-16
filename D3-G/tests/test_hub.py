"""MQTT 메시지 처리와 AI-G 추론 결과의 허브 연동 테스트."""
import importlib.util
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class HubTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.common = ModuleType("common")
        self.common.CONFIG = dict(pi_name="A", pi_names=["A", "B"], aig="", aig_model="")
        self.common.ROOT = Path(folder.name)
        self.common.TEAM = "team"
        self.common.connect = Mock()
        self.common.topic = lambda dev, kind: f"team/{dev}/{kind}"
        self.common.unpack = json.loads
        self.load_hub()

    def load_hub(self):
        spec = importlib.util.spec_from_file_location("hub", ROOT / "hub.py")
        self.hub = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"common": self.common}):
            spec.loader.exec_module(self.hub)
        self.hub.AIG.infer = Mock(return_value=(.5, {}))

    def send(self, topic_kind, device="A", **msg):
        self.hub.on_mqtt(f"team/{device}/{topic_kind}", json.dumps(dict(cam=device, **msg)).encode())

    def pair(self, seq, lm=.25, device="A", presence="one", uid=None, reverse=False):
        uid = uid or uuid.uuid4()
        def result():
            self.send("result", device, id=uid.hex, seq=seq, presence_id=presence,
                      landmark_score=lm, face_detected=True)
        def diagram():
            self.hub.on_mqtt(f"team/{device}/diagram", uid.bytes + b"\x89PNG\r\n\x1a\n")
        for call in ((diagram, result) if reverse else (result, diagram)):
            call()
        return uid

    def process(self):
        self.hub.process_event(self.hub.EVENT_QUEUE.get_nowait())
        self.hub.EVENT_QUEUE.task_done()
        return self.hub.read_status()

    def heartbeat(self, face=True, presence="one", **extra):
        self.send("status", online=True, camera=True, face_detected=face,
                  presence_id=presence, **extra)

    def test_display_and_heartbeat(self):
        for seq, lm in enumerate([.05, .25, .25, .25], 1):
            self.pair(seq, lm, reverse=seq % 2 == 0)
            status = self.process()
            if seq in (2, 3):
                self.assertEqual((status["state"], status["level"], status["raw_level"]),
                                 ("normal", "normal", "check"))
            self.heartbeat(state="active")
        self.assertEqual(self.hub.read_status()["state"], "warning")
        self.assertEqual(self.hub.read_status()["level"], "check")

    def test_duplicate_queued_completed_restart(self):
        uid = self.pair(1)
        self.pair(1, uid=uid)
        self.assertEqual(self.hub.EVENT_QUEUE.qsize(), 1)
        self.process()
        self.pair(1, uid=uid)
        self.assertTrue(self.hub.EVENT_QUEUE.empty())
        self.assertEqual(self.hub.AIG.infer.call_count, 1)
        self.assertEqual(len(self.hub.EVENTS_PATH.read_text(encoding="utf-8").splitlines()), 1)
        self.load_hub()
        self.pair(1, uid=uid)
        self.assertTrue(self.hub.EVENT_QUEUE.empty())

    def test_late_inference_after_leave(self):
        def leave(*args):
            self.send("event", kind="leave", id=uuid.uuid4().hex, presence_id="one")
            return .9, {}
        self.pair(1, lm=.85)
        self.hub.AIG.infer.side_effect = leave
        self.assertEqual(self.process()["state"], "idle")
        self.assertFalse(self.hub.read_status()["face_detected"])

    def test_heartbeat_absent_resets_streak(self):
        self.pair(1)
        self.process()
        self.pair(2)
        self.process()
        self.heartbeat(False, None)
        self.pair(3, presence="new")
        self.assertEqual(self.process()["consecutive_count"], 1)

    def test_reconnect_discards_old_inference(self):
        self.heartbeat()
        self.pair(1)
        self.process()
        self.pair(2, lm=.9)
        self.send("status", online=False, face_detected=None, state="offline")
        self.heartbeat()
        self.assertEqual(self.process()["state"], "idle")
        self.pair(3)
        self.assertEqual(self.process()["consecutive_count"], 1)

    def test_delayed_idle_does_not_close_new_session(self):
        self.heartbeat(ts=20)
        self.pair(1, lm=.9)
        self.process()
        self.heartbeat(False, None, ts=10)
        self.assertEqual(self.hub.read_status()["state"], "risk")

    def test_failure_and_resume(self):
        self.pair(1)
        self.process()
        self.pair(2)
        self.hub.AIG.infer.side_effect = RuntimeError("simulated failure")
        self.assertEqual(self.process()["state"], "fail")
        self.hub.AIG.infer.side_effect = None
        self.pair(3)
        self.assertEqual(self.process()["consecutive_count"], 1)

    def test_duplicate_enter_while_counting(self):
        args = dict(kind="enter", presence_id="one", id=uuid.uuid4().hex)
        self.send("event", **args)
        for seq in (1, 2, 3):
            self.pair(seq)
            self.process()
            self.send("event", **args)
        self.assertEqual(self.hub.read_status()["state"], "warning")

    def test_devices_and_stale_sequence(self):
        self.pair(1)
        self.process()
        self.pair(1, .9, device="B")
        self.assertEqual(self.process()["state"], "risk")
        self.pair(2)
        self.assertEqual(self.process()["consecutive_count"], 2)
        self.pair(1, .9)
        self.assertTrue(self.hub.EVENT_QUEUE.empty())
        self.pair(3)
        self.assertEqual(self.process()["state"], "warning")
        self.assertEqual(self.hub.LATEST["B"]["state"], "risk")


if __name__ == "__main__":
    unittest.main()
