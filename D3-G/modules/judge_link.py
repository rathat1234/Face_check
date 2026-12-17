import json
import math
from functools import lru_cache

from . import ROOT


LEVEL_MESSAGES = {
    "normal": "AI 출력은 의료 진단을 대체하지 않습니다.",
    "check": "비대칭 약간 의심 · 다시 촬영해 주세요 (의료 진단 아님)",
    "suspect": "얼굴 비대칭 의심 · 확인 필요 (의료 진단 아님)",
}


@lru_cache(maxsize=1)
def load_params() -> dict:
    """시작 시 v6 설정을 검증하고 독립 호출에서도 같은 파라미터를 사용한다."""
    params = json.loads((ROOT / "params_v6.json").read_text(encoding="utf-8"))
    fusion = params["fusion"]
    levels = params["two_level"]
    values = [fusion[k] for k in ("w_cnn", "w_lm", "bias", "logit_clip")]
    values.extend((levels["low"], levels["high"]))
    if not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        raise ValueError("params_v6.json: 유효하지 않은 계수")
    if not (
        0 < fusion["logit_clip"] < 0.5 and 0 <= levels["low"] <= levels["high"] <= 1
    ):
        raise ValueError("params_v6.json: 임계값 범위 오류")
    transition = params.get("state_transition")
    if not isinstance(transition, dict):
        raise ValueError("params_v6.json: state_transition 설정이 필요합니다")
    check_exit = transition.get("check_exit")
    suspect_exit = transition.get("suspect_exit")
    if not (
        type(check_exit) in (int, float)
        and type(suspect_exit) in (int, float)
        and 0 < check_exit <= levels["low"]
        and check_exit < suspect_exit <= levels["high"]
    ):
        raise ValueError("params_v6.json: check_exit 또는 suspect_exit 범위 오류")
    count = transition.get("required_count")
    if type(count) is not int or count < 1:
        raise ValueError("params_v6.json: required_count는 양의 정수여야 합니다")
    return params


def _logit(value, epsilon):
    # 변환 및 극단값 처리
    value = min(max(float(value), epsilon), 1.0 - epsilon)
    return math.log(value / (1.0 - value))


def calculate_score(cnn_score, landmark_score):
    # cnn 및 landmark 통합
    fusion = load_params()["fusion"]
    clip = fusion["logit_clip"]

    value = (
        fusion["w_cnn"] * _logit(cnn_score, clip)
        + fusion["w_lm"] * _logit(landmark_score, clip)
        + fusion["bias"]
    )

    return 1.0 / (1.0 + math.exp(-value))


def classify_score(fused):
    # 융합 점수를 통한 최종 판정
    levels = load_params()["two_level"]

    if fused >= levels["high"]:
        return "suspect"

    if fused >= levels["low"]:
        return "check"

    return "normal"


def judge(cnn_score: float, landmark_score: float) -> dict:
    """
    최종 점수 산출 및 단일 판정 결과 반환.

    상태 전환, 연속 판정 횟수, 히스테리시스,
    LOG 기록, FCM 발송은 담당하지 않는다.
    """

    # 1. 최종 점수 산출
    fused = calculate_score(cnn_score, landmark_score)

    # 2. 단일 판정
    level = classify_score(fused)

    # 3. 판정 결과 반환
    return {
        "state": "normal" if level == "normal" else "risk",
        "fused_score": fused,
        "score": int(round(fused * 100)),
        "level": level,
        "message": LEVEL_MESSAGES[level],
        "cnn_score": float(cnn_score),
        "landmark_score": float(landmark_score),
    }
