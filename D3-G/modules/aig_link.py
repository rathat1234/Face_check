"""D3-G to AI-G SSH/SCP link for the existing Two_Face m30 model."""

import logging
import math
import re
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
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
        # Linux D3-G에서 SCP와 SSH가 같은 연결을 공유한다. Windows 기본 SSH는 제외한다.
        if sys.platform != "win32":
            self.ssh_options.extend(
                [
                    "-o",
                    "ControlMaster=auto",
                    "-o",
                    "ControlPath=~/.ssh/aig-%C",
                    "-o",
                    "ControlPersist=10m",
                ]
            )

    def close(self):
        """진행 중인 로컬 SSH/SCP가 다음 대기 주기에 종료되도록 한다."""
        self.stopped.set()

    def _read_inference(self, process):
        """첫 유효 점수에 종료를 요청하고, 종료 직전의 다른 클래스 출력까지 수집한다."""
        lines = []
        exit_sent = False
        for line in process.stdout:
            lines.append(line)
            if not exit_sent and self.cnn_from_log(line)[0] is not None:
                try:
                    process.stdin.write("x\n")
                    process.stdin.flush()
                except BrokenPipeError:
                    # 파일 모드에서 결과를 출력한 직후 자체 종료한 경우.
                    pass
                exit_sent = True
        process.wait()
        return "".join(lines), ""

    def _run(self, command, *, stop_on_score=False):
        if self.stopped.is_set():
            raise InterruptedError("AI-G 종료 요청")
        deadline = time.monotonic() + self.timeout
        with (
            subprocess.Popen(
                command,
                stdin=subprocess.PIPE if stop_on_score else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if stop_on_score else subprocess.PIPE,
                text=True,
                errors="replace",
            ) as process,
            ThreadPoolExecutor(max_workers=1) as reader,
        ):
            try:
                output = (
                    reader.submit(self._read_inference, process)
                    if stop_on_score
                    else reader.submit(process.communicate)
                )
                while not self.stopped.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"{command[0]} 시간 초과")
                    if not wait([output], timeout=min(0.25, remaining)).done:
                        continue
                    stdout, stderr = output.result()
                    return subprocess.CompletedProcess(
                        command, process.returncode, stdout, stderr
                    )
                raise InterruptedError("AI-G 종료 요청")
            except BaseException:
                process.kill()
                process.wait()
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
        remote_output = f"/tmp/twoface_{safe_id}_out.png"
        cleanup = f"rm -f {shlex.quote(remote_image)} {shlex.quote(remote_output)}"
        remote_cleaned = False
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
            # 가상 터미널에서 줄 단위 출력을 받고 같은 SSH 연결로 종료 및 정리한다.
            command = (
                f"tcnnapp -i file -p {shlex.quote(remote_image)} "
                f"-w 640 -h 640 -o file -P {shlex.quote(remote_output)} -W 640 -H 640 "
                f"-n {shlex.quote(self.model)} 2>&1; "
                f'rc=$?; {cleanup} || echo D3G_CLEANUP_FAILED; exit "$rc"'
            )
            result = self._run(
                ["ssh", "-tt", *self.ssh_options, self.address, command],
                stop_on_score=True,
            )
            if result.returncode:
                raise RuntimeError("AI-G tcnnapp 실패")
            remote_cleaned = "D3G_CLEANUP_FAILED" not in result.stdout
            cnn, classes = self.cnn_from_log(result.stdout + "\n" + result.stderr)
            if cnn is None:
                raise RuntimeError("AI-G 로그에서 class/score를 찾지 못했습니다")
            return cnn, classes
        finally:
            try:
                local_image.unlink(missing_ok=True)
            except OSError:
                logging.exception("AI-G 임시 파일 삭제 실패")
            if not remote_cleaned:
                self._cleanup_remote(cleanup)

    def _cleanup_remote(self, cleanup):
        """전송 실패, SSH 중단 또는 원격 정리 오류가 발생한 경우 한 번 더 정리한다."""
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
