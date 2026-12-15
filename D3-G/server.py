"""D3-G prototype server. Run with Python 3; no extra packages."""
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
import json
import os
from tempfile import NamedTemporaryFile
import time

ROOT = Path(__file__).resolve().parent
MAX_STATUS_BYTES = 64 * 1024
STATES = {"normal", "warning", "risk", "idle", "fail", "offline"}


def encode_json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_json(self, status, data):
        self.send_json_body(status, encode_json(data))

    def send_json_body(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
                data.setdefault("received_at", datetime.fromtimestamp(updated_at, timezone.utc).isoformat())
                body = encode_json(data)
            except (OSError, ValueError, RecursionError):
                body = encode_json({
                    "state": "offline",
                    "message": "수신 데이터가 없거나 15초 이상 갱신되지 않았습니다.",
                })
            self.send_json_body(200, body)
        elif self.is_public_file(path):
            super().do_GET()
        else:
            self.send_error(404)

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
            capture = Path(self.translate_path(path)).resolve()
            return capture.is_file() and (ROOT / "captures") in capture.parents
        except (OSError, ValueError, RuntimeError):
            return False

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
            self.send_json(400, {"error": "Expected a UTF-8 JSON object with a valid state"})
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

    def list_directory(self, path):
        self.send_error(403)
        return None


if __name__ == "__main__":
    ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), 8080), Handler).serve_forever()
