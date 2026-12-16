"""Apply the existing v6 fusion and thresholds using params_v6.json."""
import json
import math
from pathlib import Path

PARAMS = json.loads((Path(__file__).resolve().parent / "params_v6.json").read_text(encoding="utf-8"))


def _logit(value, epsilon):
    value = min(max(float(value), epsilon), 1.0 - epsilon)
    return math.log(value / (1.0 - value))


def judge(cnn_score, landmark_score):
    fusion = PARAMS["fusion"]
    value = (fusion["w_cnn"] * _logit(cnn_score, fusion["logit_clip"])
             + fusion["w_lm"] * _logit(landmark_score, fusion["logit_clip"])
             + fusion["bias"])
    fused = 1.0 / (1.0 + math.exp(-value))
    levels = PARAMS["two_level"]
    level = "suspect" if fused >= levels["high"] else "check" if fused >= levels["low"] else "normal"
    state = "normal" if level == "normal" else "risk"
    message = {
        "normal": "AI 출력은 의료 진단을 대체하지 않습니다.",
        "check": "비대칭 약간 의심 · 다시 촬영해 주세요 (의료 진단 아님)",
        "suspect": "얼굴 비대칭 의심 · 확인 필요 (의료 진단 아님)",
    }[level]
    return {"score": int(round(fused * 100)), "level": level, "state": state,
            "message": message, "cnn_score": float(cnn_score),
            "landmark_score": float(landmark_score)}
