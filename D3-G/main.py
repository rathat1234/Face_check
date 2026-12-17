"""D3-G 프로그램 초기화, 연결 및 종료."""

import logging
import os
import signal
import threading
from contextlib import ExitStack

from modules.aig_link import AIGLink
from modules.config_loader import load_config
from modules.dashboard import Dashboard
from modules.fcm_sender import FCMSender
from modules.inference import InferenceWorker
from modules.judge_link import load_params
from modules.logger import StatusStore
from modules.mqtt_client import Receiver, connect, disconnect
from modules.state_manager import StateManager


def run(config: dict, stop: threading.Event) -> None:
    """초기화 중 실패해도 이미 열린 자원은 역순으로 정리한다."""
    load_params()
    data = config["data_dir"]
    store = StatusStore(data, config["pi_name"], config["heartbeat_timeout_sec"])
    state = StateManager(config, store)
    link = AIGLink(
        config["aig"],
        config["aig_model"],
        data / "incoming",
        timeout=config["aig_timeout_sec"],
        min_conf=config["min_cnn_conf"],
    )
    sender = FCMSender.from_env(store)
    worker = InferenceWorker(state, link, sender)
    receiver = Receiver(config, state, worker.submit)
    with ExitStack() as stack:
        server = stack.enter_context(
            Dashboard((config["host"], config["http_port"]), state)
        )
        stack.callback(state.close)
        if sender is not None:
            sender.start()
            stack.callback(sender.close)
        worker.start()
        stack.callback(worker.close)
        client = connect(config, receiver, stop)
        if client is not None:
            stack.callback(disconnect, client, config["team"])
            server.serve(stop)


def main(*, legacy=False) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    stop = threading.Event()

    def request_stop(signum, frame):
        stop.set()

    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            stack.callback(signal.signal, sig, signal.signal(sig, request_stop))
        try:
            if legacy:
                with Dashboard((os.environ.get("HOST", "127.0.0.1"), 8080)) as server:
                    server.serve(stop)
            else:
                run(load_config(), stop)
        except KeyboardInterrupt:
            stop.set()
        except Exception:
            logging.exception("D3-G 실행 실패")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
