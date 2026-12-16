"""장치별 상태 전환, 연속 판정 및 히스테리시스 테스트."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from judge_link import classify_score
from state_manager import StateManager


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.manager = StateManager()
        self.seq = 0

    def score(self, value, device="A", presence="one", uid=None):
        self.seq += 1
        return self.manager.update(device, uid or str(self.seq), presence, self.seq,
                                   classify_score(value), value)

    def states(self, *values):
        return [self.score(v)["state"] for v in values]

    def test_warning_from_idle(self):
        self.assertEqual(self.states(.55, .55, .55), ["idle", "idle", "warning"])

    def test_normal_interrupts_warning(self):
        self.assertEqual(self.states(.1, .55, .55, .2, .55, .55, .55),
                         ["normal"] * 6 + ["warning"])

    def test_suspect_immediate(self):
        self.assertEqual(self.states(.5, .8, .9), ["idle", "risk", "risk"])
        self.assertFalse(self.score(.9)["state_changed"])
        self.assertEqual(self.score(.9, "B")["state"], "risk")

    def test_hysteresis(self):
        self.assertEqual(self.states(.9, .68, .68, .68, .6799, .43, .5),
                         ["risk"] * 6 + ["warning"])
        self.assertEqual(self.states(.43, .43, .43, .4299, .2, .2),
                         ["warning"] * 5 + ["normal"])

    def test_risk_to_normal_must_be_consecutive(self):
        self.assertEqual(self.states(.88, .1, .2, .5, .25, .25, .25),
                         ["risk"] * 6 + ["normal"])

    def test_duplicate(self):
        self.score(.5, uid="u")
        self.assertIsNone(self.score(.9, uid="u"))
        self.assertEqual(self.score(.5)["consecutive_count"], 2)
        self.assertEqual(self.score(.5)["state"], "warning")

    def test_device_isolation(self):
        self.score(.55)
        self.score(.55, "B")
        self.score(.55)
        self.assertEqual(self.score(.55)["state"], "warning")
        self.assertEqual(self.score(.55, "B")["consecutive_count"], 2)
        self.assertEqual(self.score(.9, "B")["state"], "risk")
        self.assertEqual(self.score(.45)["state"], "warning")

    def test_new_presence_and_late_leave(self):
        self.score(.55)
        self.score(.55)
        self.assertEqual(self.score(.55, presence="two")["consecutive_count"], 1)
        self.assertFalse(self.manager.end("A", "one"))
        self.assertIsNone(self.score(.95))
        self.assertEqual(self.score(.55, presence="two")["consecutive_count"], 2)

    def test_error_breaks_count(self):
        self.states(.8, .1, .1)
        self.manager.interrupt("A")
        self.assertEqual(self.states(.1, .1, .1), ["risk", "risk", "normal"])

    def test_unrounded_entry_boundaries(self):
        self.assertEqual(self.states(.4798, .7266, .72661), ["normal", "normal", "risk"])


if __name__ == "__main__":
    unittest.main()
