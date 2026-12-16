"""D3-G to AI-G SSH/SCP link for the existing Two_Face m30 model."""
import re
import shlex
import subprocess
from pathlib import Path


class AIGLink:
    def __init__(self, address, model, work_dir, timeout=35, min_conf=0.25):
        self.address = address
        self.model = model
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.min_conf = min_conf
        self.ssh_options = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                            "-o", "StrictHostKeyChecking=accept-new"]

    def check(self):
        model = shlex.quote(self.model)
        result = subprocess.run(["ssh", *self.ssh_options, self.address,
                                 f"command -v tcnnapp && test -f {model}net.so"],
                                capture_output=True, text=True, timeout=self.timeout)
        if result.returncode:
            raise RuntimeError("AI-G 연결 또는 m30 모델 확인 실패: " + (result.stderr or result.stdout).strip()[-300:])

    def infer(self, image_bytes, request_id):
        """Send a 640x640 diagram to AI-G; return stroke score, class scores and elapsed ms."""
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", request_id)[:64] or "event"
        local_image = self.work_dir / f"{safe_id}.png"
        remote_image = f"/tmp/twoface_{safe_id}.png"
        remote_log = f"/tmp/twoface_{safe_id}.log"
        remote_output = f"/tmp/twoface_{safe_id}_out.png"
        local_image.write_bytes(image_bytes)
        try:
            sent = subprocess.run(["scp", "-q", *self.ssh_options, str(local_image),
                                   f"{self.address}:{remote_image}"], capture_output=True,
                                  text=True, timeout=self.timeout)
            if sent.returncode:
                raise RuntimeError("AI-G 이미지 전송 실패: " + sent.stderr.strip()[-300:])
            command = (
                f"(sleep 3; echo x) | tcnnapp -i file -p {shlex.quote(remote_image)} "
                f"-w 640 -h 640 -o file -P {shlex.quote(remote_output)} -W 640 -H 640 "
                f"-n {shlex.quote(self.model)} > {shlex.quote(remote_log)} 2>&1; "
                f"cat {shlex.quote(remote_log)}"
            )
            result = subprocess.run(["ssh", *self.ssh_options, self.address, command],
                                    capture_output=True, text=True, timeout=self.timeout)
            text = result.stdout + "\n" + result.stderr
            cnn, classes = self.cnn_from_log(text)
            if result.returncode and cnn is None:
                raise RuntimeError("AI-G tcnnapp 실패: " + text.strip()[-500:])
            if cnn is None:
                raise RuntimeError("AI-G 로그에서 class/score를 찾지 못했습니다: " + text.strip()[-300:])
            return cnn, classes
        finally:
            try:
                local_image.unlink()
            except OSError:
                pass
            cleanup = (f"rm -f {shlex.quote(remote_image)} {shlex.quote(remote_log)} "
                       f"{shlex.quote(remote_output)}")
            try:
                subprocess.run(["ssh", *self.ssh_options, self.address, cleanup],
                               capture_output=True, text=True, timeout=6)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def cnn_from_log(self, text):
        hits = re.findall(r"class:\s*(\d+)\s+score:[ \t]*([0-9.eE+-]+)", text)
        best = {0: 0.0, 1: 0.0}
        for class_id, score in hits:
            class_id = int(class_id) - 1  # AI-G: 1=no_stroke, 2=stroke
            if class_id in best:
                best[class_id] = max(best[class_id], float(score) / 100.0)
        normal, stroke = best[0], best[1]
        if max(normal, stroke) < self.min_conf:
            return 0.0, best
        return stroke / max(normal + stroke, 1e-12), best
