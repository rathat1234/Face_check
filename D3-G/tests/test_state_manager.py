"""v6 단일 판정에 이은 장치별 전환 및 재실 경계 검사."""

import json
import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from modules.judge_link import classify_score, load_params
from modules.logger import StatusStore
from modules.state_manager import StateManager


class TransitionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = dict(pi_name="a", pi_b_name="b", heartbeat_timeout_sec=9)
        self.manager = StateManager(self.config, StatusStore(self.root, "a", 9))
        self.seq = 0

    def score(self, value, camera="a", presence="p"):
        self.seq += 1
        event = dict(event_id=str(self.seq), seq=self.seq, presence_id=presence)
        result = dict(level=classify_score(value), fused_score=value)
        with self.manager.lock:
            self.assertTrue(self.manager.prepare(camera, event))
            return self.manager.apply_judgment(camera, result)

    def levels(self, *values):
        return [self.score(v)["level"] for v in values]

    def heartbeat(self, face=True, presence="p", **changes):
        status = dict(
            online=True, camera=True, face_detected=face, presence_id=presence
        )
        self.manager.receive("a", "status", {**status, **changes})

    def test_check_requires_three_uninterrupted_results(self):
        self.assertEqual(
            self.levels(0.1, 0.55, 0.55, 0.2, 0.55, 0.55, 0.55),
            ["normal"] * 6 + ["check"],
        )

    def test_custom_transition_settings_from_json(self):
        params = dict(
            load_params(),
            state_transition={
                "check_exit": 0.35,
                "suspect_exit": 0.6,
                "required_count": 2,
            },
        )
        (self.root / "params_v6.json").write_text(json.dumps(params), encoding="utf-8")
        self.addCleanup(load_params.cache_clear)
        with patch("modules.judge_link.ROOT", self.root):
            load_params.cache_clear()
            self.manager = StateManager(self.config, self.manager.store)
            self.assertEqual(self.levels(0.1, 0.55), ["normal", "normal"])
            result = self.score(0.55)
            self.assertEqual(
                (result["level"], result["reason"]), ("check", "consecutive")
            )
            self.assertEqual(
                self.levels(0.4, 0.4, 0.34, 0.34), ["check"] * 3 + ["normal"]
            )
            self.assertEqual(
                self.levels(0.9, 0.6, 0.59, 0.59), ["suspect"] * 3 + ["check"]
            )

    def test_invalid_transition_settings_are_rejected(self):
        params = load_params()
        self.addCleanup(load_params.cache_clear)
        with patch("modules.judge_link.ROOT", self.root):
            for field, value in (
                ("check_exit", 0.5),
                ("check_exit", None),
                ("suspect_exit", 0.4),
                ("suspect_exit", 0.8),
                ("required_count", 0),
                ("required_count", 1.5),
                ("required_count", True),
            ):
                with self.subTest(field=field, value=value):
                    rules = {**params["state_transition"], field: value}
                    (self.root / "params_v6.json").write_text(
                        json.dumps(dict(params, state_transition=rules)),
                        encoding="utf-8",
                    )
                    load_params.cache_clear()
                    with self.assertRaisesRegex(ValueError, field):
                        load_params()

    def test_suspect_immediate_and_no_repeat(self):
        self.assertEqual(self.levels(0.55, 0.8), [None, "suspect"])
        self.assertFalse(self.score(0.9)["state_changed"])
        self.assertEqual(
            self.levels(0.1, 0.2, 0.3, 0.9), ["suspect"] * 2 + ["normal", "suspect"]
        )

    def test_hysteresis_and_target_changes(self):
        self.assertEqual(
            self.levels(0.9, 0.68, 0.68, 0.68, 0.6799, 0.43, 0.5),
            ["suspect"] * 6 + ["check"],
        )
        self.assertEqual(
            self.levels(0.43, 0.43, 0.43, 0.4299, 0.2, 0.2),
            ["check"] * 5 + ["normal"],
        )
        self.assertEqual(
            self.levels(0.88, 0.1, 0.2, 0.5, 0.25, 0.25, 0.25),
            ["suspect"] * 6 + ["normal"],
        )

    def test_unrounded_v6_entry_boundaries(self):
        levels = load_params()["two_level"]
        low, high = levels["low"], levels["high"]
        self.assertEqual(
            self.levels(
                math.nextafter(low, 0), low, low, math.nextafter(high, 0), high
            ),
            ["normal", "normal", "normal", "check", "suspect"],
        )

    def test_device_isolation(self):
        self.score(0.55)
        self.score(0.55, "b")
        self.score(0.55)
        self.assertEqual(self.score(0.55)["level"], "check")
        self.assertEqual(self.score(0.55, "b")["consecutive_count"], 2)
        self.assertEqual(self.score(0.9, "b")["level"], "suspect")
        self.assertEqual(self.score(0.45)["level"], "check")

    def test_duplicate_uuid_with_new_sequence_is_ignored_per_device(self):
        self.score(0.6)
        duplicate = dict(event_id="1", seq=99, presence_id="p")
        self.assertFalse(self.manager.prepare("a", duplicate))
        self.assertTrue(self.manager.prepare("b", duplicate))
        self.assertEqual(self.score(0.6)["consecutive_count"], 2)

    def test_leave_and_late_reply_after_reentry(self):
        self.heartbeat()
        self.levels(0.6, 0.6)
        old = dict(event_id="old", seq=3, presence_id="p")
        self.assertTrue(self.manager.prepare("a", old))
        self.manager.receive("a", "event", dict(kind="leave", presence_id="p"))
        self.assertEqual(self.manager.snapshot()["state"], "idle")
        self.heartbeat()
        self.assertEqual(self.score(0.6)["consecutive_count"], 1)
        self.assertFalse(self.manager.is_current("a", old))

    def test_presence_change_and_delayed_leave(self):
        self.heartbeat()
        self.levels(0.6, 0.6)
        self.heartbeat(presence="new")
        self.assertEqual(self.score(0.6, presence="new")["consecutive_count"], 1)
        self.manager.receive("a", "event", dict(kind="leave", presence_id="p"))
        self.assertEqual(self.score(0.6, presence="new")["consecutive_count"], 2)
        self.assertFalse(self.manager.prepare("a", dict(presence_id="p", seq=10)))

    def test_no_face_disconnect_and_timeout(self):
        for interruption in (dict(face=False), dict(online=False), dict(camera=False)):
            self.heartbeat()
            self.score(0.6)
            self.heartbeat(**interruption)
            self.heartbeat()
            self.assertEqual(self.score(0.6)["consecutive_count"], 1)
        self.manager.observations["a"]["last_seen"] -= 10
        self.heartbeat()
        self.assertEqual(self.score(0.6)["consecutive_count"], 1)

    def test_duplicate_enter_and_stale_status(self):
        self.heartbeat(ts=10)
        self.score(0.6)
        self.manager.receive("a", "event", dict(kind="enter", presence_id="p"))
        self.heartbeat(False, None, ts=9)
        self.assertEqual(self.score(0.6)["consecutive_count"], 2)
        self.assertEqual(self.score(0.6)["level"], "check")
