"""D3-G 설정 로딩과 경로 해석."""

import json
import math
from pathlib import Path

from . import ROOT


def load_config(path: Path = ROOT / "config.json") -> dict:
    """기존 설정 키를 유지하고 상대 경로는 설정 파일 기준으로 해석한다."""
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config.json: JSON 객체가 필요합니다")
    config = {
        "team": "twoface",
        "pi_name": "cam1",
        "pi_b_name": "cam2",
        "host": "0.0.0.0",
        "mqtt_port": 1883,
        "http_port": 8080,
        "heartbeat_timeout_sec": 12,
        "aig_timeout_sec": 35,
        "max_image_bytes": 2_000_000,
        "min_cnn_conf": 0.25,
        "data_dir": "/root/two_face/Face_check/D3-G/data",
        **data,
    }
    if config["pi_b_name"] in (config["pi_name"], ""):
        config["pi_b_name"] = None
    _validate_names(config)
    for key in (
        "mqtt_port",
        "http_port",
        "max_image_bytes",
        "aig_timeout_sec",
        "heartbeat_timeout_sec",
        "min_cnn_conf",
    ):
        config[key] = _number(key, config[key])
    config["data_dir"] = (path.parent / config["data_dir"]).resolve()
    return config


def _validate_names(config: dict) -> None:
    for key in (
        "broker",
        "team",
        "pi_name",
        "pi_b_name",
        "aig",
        "aig_model",
        "data_dir",
    ):
        value = config.get(key)
        if key == "pi_b_name" and value is None:
            continue
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ValueError(f"config.json: {key} 누락 또는 형식 오류")
        if key in ("team", "pi_name", "pi_b_name") and any(c in value for c in "/+#"):
            raise ValueError(f"config.json: {key} 토픽 형식 오류")
    if not isinstance(config["host"], str):
        raise ValueError("config.json: host 형식 오류")


def _number(key, raw):
    try:
        if isinstance(raw, bool):
            raise ValueError
        if key in ("heartbeat_timeout_sec", "min_cnn_conf"):
            number = float(raw)
        else:
            number = int(raw)
            if number != float(raw):
                raise ValueError
        if not math.isfinite(number) or number < 0:
            raise ValueError
        if key == "min_cnn_conf":
            if number > 1:
                raise ValueError
        elif not number or (key.endswith("_port") and number > 65535):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"config.json: {key} 값 오류") from None
    return number
