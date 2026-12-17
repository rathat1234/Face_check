"""루프백 소켓에서 실제 Paho 클라이언트와 HTTP 서버를 검사한다."""

import _thread
import json
import signal
import socket
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID

from test_core import JPEG, PNG

import main
from modules.dashboard import Dashboard
from modules.logger import StatusStore
from modules.mqtt_client import Receiver
from modules.state_manager import StateManager

HOST = "127.0.0.1"


def request(port, path, method="GET", body=None):
    conn = HTTPConnection(HOST, port, timeout=3)
    try:
        conn.request(method, path, body, {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            return response.status, response.read()
    finally:
        conn.close()


def read_packet(stream):
    """테스트 브로커에서 고정 헤더와 MQTT 가변 길이 필드를 읽는다."""
    packet = stream.read(1)
    if not packet:
        raise EOFError("MQTT client disconnected")
    size = 0
    for shift in range(0, 28, 7):
        digit = stream.read(1)[0]
        size |= (digit & 127) << shift
        if digit < 128:
            return packet[0], stream.read(size)
    raise ValueError("MQTT packet length")


def publish(sock, topic, payload):
    if not isinstance(payload, bytes):
        payload = json.dumps(payload).encode()
    name = topic.encode()
    data = len(name).to_bytes(2, "big") + name + payload
    size = len(data)
    header = bytearray(b"\x30")
    while size >= 128:
        header.append(size % 128 + 128)
        size //= 128
    header.append(size)
    sock.sendall(header + data)


class Integration(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_camera_views(self):
        config = dict(team="test", pi_name="a", pi_b_name="b",
                      heartbeat_timeout_sec=2, max_image_bytes=2048)
        state = StateManager(config, StatusStore(self.root, "a", 2))
        receiver = Receiver(config, state, Mock())
        for camera in "ab":
            receiver.receive(f"test/{camera}/frame", JPEG + camera.encode() + b"\xff\xd9")
            receiver.receive(f"test/{camera}/frame_landmarks",
                             JPEG + camera.encode() + b"landmarks\xff\xd9")
        with Dashboard((HOST, 0), state) as server, ThreadPoolExecutor(1) as pool:
            stop = threading.Event()
            future = pool.submit(server.serve, stop)
            try:
                port = server.server_port
                for camera in "ab":
                    self.check_stream(port, camera)
                    self.check_stream(port, camera, "frame_landmarks")
                    self.check_stream(port, camera)
                self.assertEqual(request(port, "/api/camera.mjpg?view=invalid")[0], 400)
                with state.lock:
                    state.frames.pop(("a", "frame_landmarks"))
                status = json.loads(request(port, "/api/status")[1])
                self.assertTrue(status["camera_stream_available"])
                self.assertFalse(status["camera_landmarks_stream_available"])
                self.assertTrue(status["camera_b_landmarks_stream_available"])
                self.assertEqual(len(list(self.root.glob("captures/frames/*.jpg"))), 1)
            finally:
                stop.set()
                state.close()
                future.result(timeout=3)

    def handshake(self, conn, stream):
        kind, body = read_packet(stream)
        self.assertEqual(kind, 0x10)
        self.assertIn(b"test-hub", body)
        self.assertIn(b"test/hub/status", body)
        self.assertIn(b'{"online":false,"device_id":"hub"}', body)
        conn.sendall(b"\x20\x02\x00\x00")
        topics = []
        for _ in range(12):
            kind, body = read_packet(stream)
            self.assertEqual(kind, 0x82)
            self.assertEqual(body[-1], 1)
            topics.append(body[4:-1].decode())
            conn.sendall(b"\x90\x03" + body[:2] + b"\x01")
        self.assertCountEqual(
            topics,
            [
                f"test/{c}/{k}"
                for c in "ab"
                for k in ("frame", "frame_landmarks", "status", "event", "result", "diagram")
            ],
        )

    def exercise(self, broker, port):
        # 끊긴 세션의 구독을 다음 연결에서 되살려야 한다.
        for attempt in range(2):
            conn, _ = broker.accept()
            conn.settimeout(5)
            with conn, conn.makefile("rb") as stream:
                self.handshake(conn, stream)
                if attempt == 0:
                    continue
                for camera in "ab":
                    prefix = f"test/{camera}/"
                    publish(
                        conn, prefix + "frame", JPEG + camera.encode() + b"\xff\xd9"
                    )
                    publish(
                        conn, prefix + "frame_landmarks", JPEG + camera.encode() + b"landmarks\xff\xd9"
                    )
                    publish(
                        conn,
                        prefix + "status",
                        dict(
                            online=True,
                            camera=True,
                            face_detected=True,
                            presence_id="p",
                        ),
                    )
                    publish(conn, prefix + "diagram", UUID(int=3).bytes + PNG)
                    publish(
                        conn,
                        prefix + "result",
                        dict(
                            id=UUID(int=3).hex,
                            landmark_score=0.9,
                            seq=2,
                            presence_id="p",
                            cam=camera,
                        ),
                    )
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    events = json.loads(request(port, "/api/events")[1])
                    if len(events) == 2:
                        break
                    time.sleep(0.02)
                self.assertEqual([row["camera"] for row in events], ["A", "B"])
                status = json.loads(request(port, "/api/status")[1])
                self.assertTrue(status["camera_stream_available"])
                self.assertTrue(status["camera_b_stream_available"])
                self.assertTrue(status["camera_landmarks_stream_available"])
                self.assertTrue(status["camera_b_landmarks_stream_available"])
                for camera, row in [("a", status), ("b", status["camera_b_analysis"])]:
                    self.assertEqual(row["level"], "suspect")
                    self.assertEqual(request(port, row["image_url"]), (200, PNG))
                    self.check_stream(port, camera)
                    self.check_stream(port, camera, "frame_landmarks")
                    self.check_stream(port, camera)
                self.assertEqual(request(port, "/api/camera.mjpg?view=invalid")[0], 400)
                self.assertEqual(len(list(self.root.glob("captures/frames/*.jpg"))), 1)
                self.assertEqual(
                    request(port, "/"), (200, Path("index.html").read_bytes())
                )
                self.assertEqual(request(port, "/config.json", "HEAD")[0], 404)
                self.assertEqual(request(port, "/captures/../events.jsonl")[0], 404)
                _thread.interrupt_main()
                kind, body = read_packet(stream)
                self.assertEqual(kind, 0x33)
                self.assertEqual(body[2:17], b"test/hub/status")
                self.assertEqual(json.loads(body[19:]), {"online": False})
                conn.sendall(b"\x40\x02" + body[17:19])
                self.assertEqual(read_packet(stream), (0xE0, b""))

    def check_stream(self, port, camera, kind="frame"):
        conn = HTTPConnection(HOST, port, timeout=3)
        try:
            conn.request(
                "GET", "/api/camera" + ("-b" if camera == "b" else "") + ".mjpg"
                + ("?view=frame_landmarks" if kind == "frame_landmarks" else "")
            )
            with conn.getresponse() as response:
                self.assertIn("boundary=frame", response.getheader("Content-Type"))
                self.assertEqual(response.readline(), b"--frame\r\n")
                self.assertIn(b"image/jpeg", response.readline())
                size = int(response.readline().split(b":")[1])
                self.assertEqual(response.readline(), b"\r\n")
                self.assertEqual(
                    response.read(size), JPEG + camera.encode()
                    + (b"landmarks" if kind == "frame_landmarks" else b"") + b"\xff\xd9"
                )
        finally:
            conn.close()

    def test_hub_reconnect_to_shutdown(self):
        previous = signal.getsignal(signal.SIGINT)
        before = set(threading.enumerate())
        with socket.socket() as broker, socket.socket() as http:
            broker.bind((HOST, 0))
            broker.listen()
            broker.settimeout(5)
            http.bind((HOST, 0))
            port = http.getsockname()[1]
            http.close()
            config = dict(
                broker=HOST,
                mqtt_port=broker.getsockname()[1],
                host=HOST,
                http_port=port,
                data_dir=self.root,
                team="test",
                pi_name="a",
                pi_b_name="b",
                aig="dummy",
                aig_model="model",
                aig_timeout_sec=5,
                min_cnn_conf=0.25,
                max_image_bytes=2048,
                heartbeat_timeout_sec=10,
            )

            def driver():
                try:
                    self.exercise(broker, port)
                except BaseException:
                    _thread.interrupt_main()
                    raise

            with (
                ThreadPoolExecutor(1) as pool,
                patch("main.load_config", return_value=config),
                patch.dict("os.environ", {"D3G_FCM_FID": "test-fid"}),
                patch(
                    "modules.fcm_sender.FirebaseTransport.send", return_value="ok"
                ) as send,
                patch(
                    "modules.aig_link.AIGLink._run",
                    return_value=Mock(
                        returncode=0,
                        stdout="class: 1 score: 20 class: 2 score: 80",
                        stderr="",
                    ),
                ),
                patch(
                    "modules.aig_link.subprocess.run", return_value=Mock(returncode=0)
                ),
                self.assertLogs(level="INFO"),
            ):
                task = pool.submit(driver)
                result = main.main()
                task.result(timeout=10)
                self.assertEqual(result, 0)
                self.assertCountEqual(
                    [call.args[0] for call in send.call_args_list], ["A", "B"]
                )
                notifications = (self.root / "notifications.jsonl").read_text(
                    encoding="utf-8"
                )
                self.assertEqual(
                    [
                        json.loads(line)["fcm_sent"]
                        for line in notifications.splitlines()
                    ],
                    [True, True],
                )
        self.assertEqual(previous, signal.getsignal(signal.SIGINT))
        self.assertFalse(set(threading.enumerate()) - before)
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex((HOST, port)), 0)

    def test_legacy_post(self):
        with (
            patch("modules.dashboard.ROOT", self.root),
            Dashboard((HOST, 0)) as server,
            ThreadPoolExecutor(1) as pool,
        ):
            stop = threading.Event()
            future = pool.submit(server.serve, stop)
            port = server.server_port
            try:
                self.assertEqual(request(port, "/api/status", "POST", b"{}")[0], 400)
                self.assertEqual(
                    request(port, "/api/status", "POST", b'{"state":"warning"}')[0], 200
                )
                self.assertEqual(
                    json.loads(request(port, "/api/status")[1])["state"], "warning"
                )
                self.assertTrue((self.root / "status.json").exists())
            finally:
                stop.set()
                future.result(timeout=2)
