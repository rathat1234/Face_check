"""D3-G to AI-G SSH/SCP link for the existing Two_Face m30 model."""

import logging
import math
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path


class AIGLink:
    def __init__(self, address, model, work_dir, timeout=35, min_conf=0.25):
        self.stopped = threading.Event()
        self.address = address
        self.model = model
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.min_conf = min_conf
        self.ssh_options = [
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=accept-new",
        ]

    def close(self):
        """진행 중인 로컬 SSH/SCP가 다음 대기 주기에 종료되도록 한다."""
        self.stopped.set()

    def _run(self, command):
        if self.stopped.is_set():
            raise InterruptedError("AI-G 종료 요청")
        deadline = time.monotonic() + self.timeout
        with subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        ) as process:
            try:
                while not self.stopped.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"{command[0]} 시간 초과")
                    try:
                        stdout, stderr = process.communicate(
                            timeout=min(0.25, remaining)
                        )
                    except subprocess.TimeoutExpired:
                        continue
                    return subprocess.CompletedProcess(
                        command, process.returncode, stdout, stderr
                    )
                raise InterruptedError("AI-G 종료 요청")
            except BaseException:
                process.kill()
                process.communicate()
                raise

    def check(self):
        model = shlex.quote(self.model)
        result = self._run(
            [
                "ssh",
                *self.ssh_options,
                self.address,
                f"command -v tcnnapp && test -f {model}net.so",
            ]
        )
        if result.returncode:
            raise RuntimeError("AI-G 연결 또는 m30 모델 확인 실패")

    def infer(self, image_bytes, request_id):
        """요청별 파일로 640×640 도식을 전송하고 CNN 점수와 클래스별 최댓값을 반환한다."""
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", request_id)[:64] or "event"
        local_image = self.work_dir / f"{safe_id}.png"
        remote_image = f"/tmp/twoface_{safe_id}.png"
        remote_log = f"/tmp/twoface_{safe_id}.log"
        remote_output = f"/tmp/twoface_{safe_id}_out.png"
        try:
            local_image.write_bytes(image_bytes)
            sent = self._run(
                [
                    "scp",
                    "-q",
                    *self.ssh_options,
                    str(local_image),
                    f"{self.address}:{remote_image}",
                ]
            )
            if sent.returncode:
                raise RuntimeError("AI-G 이미지 전송 실패")
            command = (
                f"(sleep 3; echo x) | tcnnapp -i file -p {shlex.quote(remote_image)} "
                f"-w 640 -h 640 -o file -P {shlex.quote(remote_output)} -W 640 -H 640 "
                f"-n {shlex.quote(self.model)} > {shlex.quote(remote_log)} 2>&1; "
                f'rc=$?; cat {shlex.quote(remote_log)}; exit "$rc"'
            )
            result = self._run(["ssh", *self.ssh_options, self.address, command])
            text = result.stdout + "\n" + result.stderr
            cnn, classes = self.cnn_from_log(text)
            if result.returncode:
                raise RuntimeError("AI-G tcnnapp 실패")
            if cnn is None:
                raise RuntimeError("AI-G 로그에서 class/score를 찾지 못했습니다")
            return cnn, classes
        finally:
            try:
                local_image.unlink(missing_ok=True)
            except OSError:
                logging.exception("AI-G 임시 파일 삭제 실패")
            cleanup = (
                f"rm -f {shlex.quote(remote_image)} {shlex.quote(remote_log)} "
                f"{shlex.quote(remote_output)}"
            )
            try:
                cleaned = subprocess.run(
                    ["ssh", *self.ssh_options, self.address, cleanup],
                    capture_output=True,
                    text=True,
                    timeout=6,
                )
                if cleaned.returncode:
                    logging.warning("AI-G 임시 파일 정리 실패")
            except (OSError, subprocess.TimeoutExpired):
                logging.exception("AI-G 임시 파일 정리 실패")

    def cnn_from_log(self, text):
        hits = re.findall(r"class:\s*(\d+)\s+score:[ \t]*([0-9.eE+-]+)", text)
        best = {0: 0.0, 1: 0.0}
        found = False
        for class_id, score in hits:
            class_id = int(class_id) - 1  # AI-G: 1=no_stroke, 2=stroke
            if class_id in best:
                confidence = float(score) / 100.0
                if not math.isfinite(confidence) or confidence < 0:
                    raise ValueError("AI-G class score 오류")
                found = True
                best[class_id] = max(best[class_id], confidence)
        if not found:
            return None, best
        normal, stroke = best[0], best[1]
        if max(normal, stroke) < self.min_conf:
            return 0.0, best
        return stroke / max(normal + stroke, 1e-12), best
