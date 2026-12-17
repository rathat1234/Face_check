"""운영 설정, 이벤트와 외부 장치를 사용하지 않는 회귀 검사."""

import hashlib
import json
import os
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID

from modules.aig_link import AIGLink
from modules.config_loader import load_config
from modules.inference import InferenceWorker
from modules.judge_link import classify_score, judge, load_params
from modules.logger import StatusStore
from modules.mqtt_client import Receiver, connect
from modules.state_manager import StateManager

PNG = b"\x89PNG\r\n\x1a\nsample"
JPEG = b"\xff\xd8frame\xff\xd9"


class Regression(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = dict(
            pi_name="a",
            pi_b_name="b",
            team="test",
            max_image_bytes=64,
            heartbeat_timeout_sec=9,
        )
        self.store = StatusStore(self.root, "a", 9)
        self.state = StateManager(self.config, self.store)
        self.link = Mock()
        self.link.infer.return_value = (0.8, {0: 0.2, 1: 0.8})
        self.worker = InferenceWorker(self.state, self.link)
        self.receiver = Receiver(self.config, self.state, self.worker.submit)

    def start(self):
        self.worker.start()
        self.addCleanup(self.worker.close)

    def send(self, camera, kind, data):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.receiver.receive(f"test/{camera}/{kind}", data)

    def sample(self, camera, number, score=0.8, image=PNG, reverse=False):
        uid = UUID(int=number)
        packets = [
            (
                "result",
                dict(
                    id=uid.hex,
                    cam=camera,
                    seq=number,
                    landmark_score=score,
                    presence_id="p",
                ),
            ),
            ("diagram", uid.bytes + image),
        ]
        for kind, data in reversed(packets) if reverse else packets:
            self.send(camera, kind, data)

    def events(self, count):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            rows = self.store.recent_events()
            if len(rows) >= count:
                return rows
            time.sleep(0.01)
        self.fail(f"event timeout: {count}")

    def test_baseline_grid(self):
        # 수정 전 judge()의 0.01 간격 전체 조합. 플랫폼별 libm 오차만 반올림한다.
        values = []
        for i, k in product(range(101), repeat=2):
            row = judge(i / 100, k / 100)
            self.assertEqual(
                row["state"], "normal" if row["level"] == "normal" else "risk"
            )
            values.append(
                [
                    round(row["fused_score"], 10),
                    row["score"],
                    row["level"],
                    row["message"],
                ]
            )
        self.assertEqual(
            hashlib.sha256(json.dumps(values).encode()).hexdigest(),
            "bd395c6b0b5a244aafa830d1e63227894d9821f54aa36b31a52403c4c01bf0d8",
        )
        levels = load_params()["two_level"]
        # 화면 점수는 48이지만 반올림 전 융합값은 low 미만이다.
        edge = judge(0.5, 0.2)
        self.assertEqual((edge["score"], edge["level"]), (48, "normal"))
        self.assertEqual(classify_score(levels["low"]), "check")
        self.assertEqual(classify_score(levels["high"]), "suspect")

    def test_config(self):
        path = self.root / "config.json"
        with self.assertRaises(FileNotFoundError):
            load_config(path)
        path.write_text("{")
        with self.assertRaises(ValueError):
            load_config(path)
        values = dict(
            broker="localhost",
            aig="dummy",
            aig_model="/model",
            data_dir="logs",
            pi_b_name="cam1",
        )
        path.write_text(json.dumps(values))
        cfg = load_config(path)
        self.assertEqual(cfg["data_dir"], self.root.resolve() / "logs")
        self.assertIsNone(cfg["pi_b_name"])
        for key, value in [
            ("broker", ""),
            ("mqtt_port", 0),
            ("http_port", 65536),
            ("min_cnn_conf", "nan"),
            ("heartbeat_timeout_sec", -1),
            ("aig_timeout_sec", False),
            ("team", "a/b"),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                path.write_text(json.dumps({**values, key: value}))
                load_config(path)

    def test_status_and_metrics(self):
        msg = dict(
            online=True,
            camera=True,
            face_detected=True,
            presence_id="p",
            processing_ms=1.5,
            blink_count=3,
        )
        for changes, expected in [
            ({"online": False}, "offline"),
            ({"camera": False}, "fail"),
            ({"face_detected": False}, "idle"),
            ({}, "active"),
        ]:
            self.send("a", "status", {**msg, **changes})
            self.assertEqual(self.store.read("a")["state"], expected)
        with self.state.lock:
            self.state.observations["a"]["started_at"] -= 4
        self.send("a", "status", {**msg, "blink_count": -1})
        status = self.state.snapshot()
        self.assertEqual(status["blink_count"], 3)
        self.assertGreaterEqual(status["dwell_sec"], 4)
        self.assertEqual(status["camera_metrics"]["a"]["processing_ms"], 1.5)
        self.send("a", "event", dict(kind="leave", presence_id="old"))
        self.assertEqual(self.store.read("a")["state"], "active")
        self.send("a", "frame", JPEG)
        os.utime(self.root / "status.json", (1, 1))
        with patch(
            "modules.state_manager.time.monotonic", return_value=time.monotonic() + 12
        ):
            status = self.state.snapshot()
            self.assertEqual(status["state"], "offline")
            self.assertFalse(status["camera_stream_available"])
            self.assertIsNone(status["camera_metrics"]["a"]["face_detected"])
        self.send("a", "status", msg)
        self.assertEqual(self.store.read("a")["state"], "active")
        self.assertEqual(self.store.recent_events(), [])

    def test_concurrent_cameras_and_duplicates(self):
        self.start()

        def produce(camera):
            for _ in range(3):
                self.send(
                    camera, "event", dict(kind="enter", id="same", presence_id="p")
                )
                self.sample(
                    camera,
                    1,
                    0.01 if camera == "a" else 0.9,
                    PNG + camera.encode(),
                    camera == "b",
                )

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(produce, "abba"))
        rows = self.events(4)
        self.assertCountEqual([r["camera"] for r in rows], list("ABAB"))
        calls = self.link.infer.call_args_list
        self.assertCountEqual(
            [c.args for c in calls],
            [(PNG + c.encode(), f"{c}-{UUID(int=1).hex}") for c in "ab"],
        )
        status = self.state.snapshot()
        b = status["camera_b_analysis"]
        self.assertEqual((status["state"], b["state"]), ("normal", "risk"))
        self.assertEqual(
            (status["alert_status"], b["alert_status"]), ("미발송", "발송 대상(미연동)")
        )
        for camera, row in [("a", status), ("b", b)]:
            self.assertEqual(
                (self.root / row["image_url"].lstrip("/")).read_bytes(),
                PNG + camera.encode(),
            )
            self.send(
                camera,
                "status",
                dict(online=True, camera=True, face_detected=True, presence_id="p"),
            )
            self.assertEqual(self.store.read(camera)["score"], row["score"])
        self.assertEqual(len(self.store.recent_events()), 4)

    def test_latest_per_camera_and_late_response(self):
        entered, release = threading.Event(), threading.Event()

        def infer(image, request):
            entered.set()
            release.wait(3)
            return 0.7, {}

        self.link.infer.side_effect = infer
        self.start()
        self.addCleanup(release.set)
        self.send("a", "event", dict(kind="enter", id="e", presence_id="p"))
        self.sample("a", 1)
        self.assertTrue(entered.wait(2))
        self.sample("b", 2)
        self.sample("b", 3)
        self.send("a", "event", dict(kind="leave", id="l", presence_id="p"))
        release.set()
        rows = self.events(3)
        self.assertEqual([r["event_id"] for r in rows], ["e", "l", UUID(int=3).hex])
        self.assertEqual(self.store.read("a")["state"], "idle")
        self.assertEqual(self.link.infer.call_count, 2)

    def test_missing_and_invalid(self):
        self.send("other", "frame", JPEG)
        self.send("a", "frame", b"bad")
        with self.assertLogs(level="WARNING"):
            for kind, data in [
                ("diagram", b"bad"),
                ("status", b"\xff"),
                ("status", {"online": "false"}),
                ("result", []),
                ("result", dict(id="abc")),
                ("event", dict(cam="b")),
            ]:
                self.send("a", kind, data)
            for n in range(20):
                self.send("a", "diagram", UUID(int=n).bytes + PNG)
        self.assertEqual(len(self.receiver.partial["a"]), 16)
        self.assertFalse(self.worker.pending)
        self.assertFalse(self.state.frames)

    def test_failure_recovery(self):
        self.link.infer.side_effect = [TimeoutError("late"), OSError("down"), (0.5, {})]
        self.start()
        with self.assertLogs(level="ERROR"):
            for n, score, image in [
                (1, None, PNG),
                (2, "nan", PNG),
                (3, 0.5, PNG * 10),
                (4, 0.5, PNG),
                (5, 0.5, PNG),
                (6, 0.5, PNG),
            ]:
                self.sample("a", n, score, image)
                rows = self.events(n)
        self.assertEqual([r["state"] for r in rows], ["fail"] * 5 + ["risk"])
        self.assertEqual(self.link.infer.call_count, 3)

    def test_jsonl_tail_and_corruption(self):
        for i in range(101):
            self.store.write("a", dict(state="idle", event_id=i), True)
        self.assertEqual(self.store.recent_events()[0]["event_id"], 1)
        with self.store.events.open("ab") as stream:
            stream.write(b"\xff\n")
        (self.root / "status.json").write_text("{")
        with self.assertLogs(level="WARNING"):
            self.assertEqual(len(self.store.recent_events()), 99)
            self.assertEqual(self.store.read("a")["state"], "offline")
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_check_and_repeated_analyses(self):
        self.link.infer.return_value = (0.5, {})
        self.start()
        for n in (1, 2, 3, 4):
            self.sample("a", n, 0.25)
            row = self.events(n)[-1]
            self.assertEqual((row["seq"], row["raw_level"]), (n, "check"))
            self.assertEqual(
                (row["level"], row["state"]),
                (None, "active") if n < 3 else ("check", "risk"),
            )
            self.assertEqual(row["alert_status"], "미발송")
            self.assertEqual(row["state_changed"], n == 3)
            self.assertEqual(row["consecutive_count"], n if n <= 3 else 0)
            self.send(
                "a",
                "status",
                dict(online=True, camera=True, face_detected=True, presence_id="p"),
            )
            self.assertEqual(self.store.read("a")["seq"], n)

    def test_duplicate_and_out_of_order_cannot_replace_pending(self):
        self.link.infer.return_value = (0.5, {})
        self.sample("a", 2, 0.25)
        self.sample("a", 1, 0.95)
        self.sample("a", 2, 0.95, reverse=True)
        self.start()
        self.assertEqual(self.events(1)[0]["seq"], 2)
        self.sample("a", 2, 0.95)
        self.sample("a", 3, 0.25)
        self.assertEqual(self.events(2)[-1]["consecutive_count"], 2)
        self.assertEqual(self.link.infer.call_count, 2)
        # 새 수신기에서도 최근 판정 UUID의 재전송은 추론으로 넘기지 않는다.
        submit = Mock()
        self.receiver = Receiver(self.config, self.state, submit)
        self.sample("a", 3)
        submit.assert_not_called()
        self.sample("b", 3)
        submit.assert_called_once()

    def test_confirmed_level_message_and_failure_interrupt(self):
        self.link.infer.side_effect = (
            [(0.5, {})] * 3 + [TimeoutError()] + [(0.5, {})] * 3
        )
        self.start()
        with self.assertLogs(level="ERROR"):
            for n, score in enumerate((0.9, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01), 1):
                self.sample("a", n, score)
                rows = self.events(n)
        self.assertEqual(
            [row.get("level") for row in rows],
            ["suspect"] * 3 + [None] + ["suspect", "suspect", "normal"],
        )
        self.assertEqual(rows[3]["state"], "fail")
        self.assertEqual(rows[4]["consecutive_count"], 1)
        self.assertEqual(rows[4]["message"], rows[0]["message"])
        self.assertEqual(rows[4]["raw_level"], "normal")
        self.assertEqual(rows[6]["reason"], "three_consecutive")

    def test_startup_retry_limit(self):
        config = dict(self.config, broker="localhost", mqtt_port=1883)
        with (
            patch("paho.mqtt.client.Client") as factory,
            self.assertLogs(level="WARNING"),
        ):
            client = factory.return_value
            client.connect.side_effect = OSError("refused")
            stop = Mock()
            stop.is_set.return_value = False
            with self.assertRaises(OSError):
                connect(config, self.receiver, stop)
            self.assertEqual(client.connect.call_count, 5)
            self.assertEqual(stop.wait.call_count, 4)
            client.disconnect.assert_called_once()
            client.loop_stop.assert_called_once()

    def test_aig_log(self):
        link = AIGLink("dummy", "model", self.root)
        self.assertEqual(link.cnn_from_log("class: 2 score: 24")[0], 0)
        self.assertEqual(link.cnn_from_log("class: 2 score: 25")[0], 1)
        self.assertEqual(
            link.cnn_from_log(
                "class: 1 score: 20 class: 2 score: 80 class: 2 score: 3"
            ),
            (0.8, {0: 0.2, 1: 0.8}),
        )
        self.assertIsNone(link.cnn_from_log("no data")[0])

    def test_scp_ssh_cleanup(self):
        link = AIGLink("dummy", "model", self.root)
        ok = Mock(returncode=0, stdout="class: 2 score: 50", stderr="")
        bad = Mock(returncode=1, stdout="", stderr="")
        with (
            patch.object(
                link,
                "_run",
                side_effect=[
                    ok,
                    ok,
                    ok,
                    Mock(
                        returncode=0,
                        stdout="class: 2 score: 50\nD3G_CLEANUP_FAILED",
                        stderr="",
                    ),
                    bad,
                    ok,
                    bad,
                    ok,
                    Mock(returncode=0, stdout="", stderr=""),
                ],
            ) as run,
            patch("modules.aig_link.subprocess.run", return_value=ok) as cleanup,
        ):
            self.assertEqual(link.infer(PNG, "b-123")[0], 1)
            self.assertIn("twoface_b-123.png", run.call_args_list[0].args[0][-1])
            ssh = run.call_args_list[1]
            self.assertTrue(ssh.kwargs["stop_on_score"])
            self.assertIn("-tt", ssh.args[0])
            command = ssh.args[0][-1]
            self.assertNotIn("sleep", command)
            self.assertIn("tcnnapp -i file", command)
            self.assertIn(
                "rm -f /tmp/twoface_b-123.png /tmp/twoface_b-123_out.png", command
            )
            cleanup.assert_not_called()
            self.assertEqual(link.infer(PNG, "a-456")[0], 1)
            cleanup.assert_called_once()
            for _ in range(3):
                with self.assertRaises(RuntimeError):
                    link.infer(PNG, "a-123")
            self.assertEqual(cleanup.call_count, 3)
            self.assertFalse(list(self.root.glob("*.png")))

    def test_linux_ssh_sharing_for_all_commands(self):
        with patch("modules.aig_link.sys.platform", "linux"):
            link = AIGLink("dummy", "model", self.root)
        ok = Mock(returncode=0, stdout="class: 2 score: 50", stderr="")
        with (
            patch.object(link, "_run", return_value=ok) as run,
            patch("modules.aig_link.subprocess.run", return_value=ok) as cleanup,
        ):
            link.check()
            link.infer(PNG, "first")
            link.infer(PNG, "second")
            cleanup.assert_not_called()
            run.return_value = Mock(returncode=1)
            with self.assertRaisesRegex(RuntimeError, "이미지 전송 실패"):
                link.infer(PNG, "failed")
            cleanup.assert_called_once()

        commands = [
            call.args[0] for call in run.call_args_list + cleanup.call_args_list
        ]
        self.assertEqual(
            [cmd[0] for cmd in commands],
            ["ssh", "scp", "ssh", "scp", "ssh", "scp", "ssh"],
        )
        for cmd in commands:
            options = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-o"]
            self.assertIn("ControlMaster=auto", options)
            self.assertIn("ControlPath=~/.ssh/aig-%C", options)
            self.assertIn("ControlPersist=10m", options)

    def test_native_windows_ssh_uses_existing_options(self):
        with patch("modules.aig_link.sys.platform", "win32"):
            link = AIGLink("dummy", "model", self.root)
        self.assertIn("BatchMode=yes", link.ssh_options)
        self.assertFalse(any(opt.startswith("Control") for opt in link.ssh_options))

    def test_stream_exits_on_score_and_reads_remaining_classes(self):
        link = AIGLink("dummy", "model", self.root, timeout=2)
        # 실제 양방향 파이프를 사용한다. x를 받아야만 두 번째 점수가 출력된다.
        fake_app = """
import sys
print("loading")
print("class: 0 score: 100")
print("class: 1 score: ", end="", flush=True)
print("20.0%", flush=True)
assert sys.stdin.readline().strip() == "x"
print("class: 2 score: 80", flush=True)
"""
        result = link._run([sys.executable, "-c", fake_app], stop_on_score=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(link.cnn_from_log(result.stdout), (0.8, {0: 0.2, 1: 0.8}))

    def test_stream_waits_for_valid_result_and_exits_once(self):
        link = AIGLink("dummy", "model", self.root)
        process = Mock()

        def lines():
            yield "loading\n"
            yield "class: 0 score: 97\n"
            yield "class: 2 score: unavailable\n"
            process.stdin.write.assert_not_called()
            yield "class: 2 score: 10\n"
            process.stdin.write.assert_called_once_with("x\n")
            process.stdin.flush.assert_called_once()
            yield "class: 1 score: 15\n"

        process.stdout = lines()
        stdout, _ = link._read_inference(process)
        process.stdin.write.assert_called_once()
        self.assertEqual(link.cnn_from_log(stdout), (0.0, {0: 0.15, 1: 0.1}))

    def test_stream_timeout_and_stop_without_score(self):
        link = AIGLink("dummy", "model", self.root, timeout=0.3)
        cmd = [
            sys.executable,
            "-c",
            "import sys; print('ready', flush=True); sys.stdin.readline()",
        ]
        with self.assertRaises(TimeoutError):
            link._run(cmd, stop_on_score=True)
        link.timeout = 10
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(link._run, cmd, stop_on_score=True)
            time.sleep(0.15)
            link.close()
            with self.assertRaises(InterruptedError):
                running.result(timeout=2)

    def test_process_timeout_and_stop(self):
        link = AIGLink("dummy", "model", self.root, timeout=0.1)
        cmd = [sys.executable, "-c", "import time; time.sleep(20)"]
        with self.assertRaises(TimeoutError):
            link._run(cmd)
        link.timeout = 10
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(link._run, cmd)
            time.sleep(0.15)
            link.close()
            with self.assertRaises(InterruptedError):
                running.result(timeout=2)
