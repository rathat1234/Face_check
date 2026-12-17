"""허브 대시보드와 기존 SCP/POST 서버의 HTTP 처리."""

import json
import logging
import os
import time
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

from . import ROOT

MAX_STATUS_BYTES = 64 * 1024
STATES = {"normal", "warning", "risk", "idle", "fail", "offline"}


def encode_json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")


class FileHandler(SimpleHTTPRequestHandler):
    def __init__(self, request, address, server):
        self.capture_root = getattr(server, "capture_root", ROOT)
        super().__init__(request, address, server, directory=str(ROOT))

    def send_json(self, status, data):
        self.send_json_body(status, encode_json(data))

    def send_json_body(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        if self.is_public_file(self.path.split("?", 1)[0]):
            super().do_HEAD()
        else:
            self.send_error(404)

    def is_public_file(self, path):
        if path in ("/", "/index.html"):
            return True
        if not path.startswith("/captures/"):
            return False
        try:
            self.directory = str(self.capture_root)
            capture = Path(self.translate_path(path)).resolve()
            return (
                capture.is_file()
                and (self.capture_root / "captures") in capture.parents
            )
        except (OSError, ValueError, RuntimeError):
            return False

    def list_directory(self, path):
        self.send_error(403)


class LegacyHandler(FileHandler):
    """server.py의 독립 SCP/POST 모드. 허브 상태 파일과 분리한다."""

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            try:
                with (ROOT / "status.json").open(encoding="utf-8") as status_file:
                    updated_at = os.fstat(status_file.fileno()).st_mtime
                    if time.time() - updated_at > 15:
                        raise ValueError("stale status")
                    data = json.load(status_file)
                if not isinstance(data, dict):
                    raise ValueError("invalid status")
                # SCP writers do not set a server-side update timestamp.
                data.setdefault(
                    "received_at",
                    datetime.fromtimestamp(updated_at, timezone.utc).isoformat(),
                )
                body = encode_json(data)
            except (OSError, ValueError, RecursionError):
                body = encode_json(
                    {
                        "state": "offline",
                        "message": "수신 데이터가 없거나 15초 이상 갱신되지 않았습니다.",
                    }
                )
            self.send_json_body(200, body)
        elif self.is_public_file(path):
            super().do_GET()
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/status":
            self.send_error(404)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Content-Type must be application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_STATUS_BYTES:
            code = 413 if length > MAX_STATUS_BYTES else 400
            self.send_json(code, {"error": "Invalid status body length"})
            return

        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("incomplete body")
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict) or data.get("state") not in STATES:
                raise ValueError("invalid state")
            data["received_at"] = datetime.now(timezone.utc).isoformat()
            serialized = encode_json(data)
        except (ValueError, TypeError, RecursionError):
            self.send_json(
                400, {"error": "Expected a UTF-8 JSON object with a valid state"}
            )
            return

        temp_path = None
        try:
            with NamedTemporaryFile(dir=ROOT, suffix=".tmp", delete=False) as temp:
                temp_path = Path(temp.name)
                temp.write(serialized)
            temp_path.replace(ROOT / "status.json")
        except OSError:
            self.send_json(500, {"error": "Could not save status"})
            return
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        self.send_json(200, {"ok": True})


class Handler(FileHandler):
    """기존 대시보드의 A/B 상태, MJPEG와 이벤트 API."""

    def log_message(self, *_args):
        pass

    def send_camera_stream(self, pi_name):
        kind = parse_qs(urlsplit(self.path).query).get("view", ["frame"])[0]
        if kind not in ("frame", "frame_landmarks"):
            self.send_error(400, "Unknown camera view")
            return
        self.close_connection = True
        self.connection.settimeout(self.server.state.timeout)
        previous_frame = None

        try:
            self.send_response(200)
            self.send_header(
                "Content-Type", "multipart/x-mixed-replace; boundary=frame"
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            while True:
                previous_frame = self.server.state.wait_frame(pi_name, previous_frame, kind)
                if previous_frame is None:
                    return
                _, jpeg = previous_frame
                header = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
                self.wfile.write(header.encode("ascii"))
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
        except OSError:
            # Clients can disconnect while waiting for or reading a frame.
            return

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        state = self.server.state
        if path == "/api/status":
            self.send_json(200, state.snapshot())
        elif path == "/api/events":
            self.send_json(200, state.store.recent_events())
        elif path == "/api/camera.mjpg":
            self.send_camera_stream(state.camera_a)
        elif path == "/api/camera-b.mjpg" and state.camera_b:
            self.send_camera_stream(state.camera_b)
        elif self.is_public_file(path):
            super().do_GET()
        else:
            self.send_error(404)


class Dashboard(ThreadingHTTPServer):
    """요청 스레드 종료를 기다리되 유휴 클라이언트는 무한 대기하지 않는다."""

    daemon_threads = False

    def __init__(self, address, state=None):
        self.state = state
        self.capture_root = state.store.captures.parent if state else ROOT
        super().__init__(address, Handler if state else LegacyHandler)
        self.timeout = 0.25

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(self.state.timeout if self.state else 15)
        return sock, address

    def serve(self, stop):
        logging.info("대시보드 HTTP 포트 %d", self.server_port)
        while not stop.is_set():
            self.handle_request()
