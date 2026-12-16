import json
import math
from pathlib import Path


# 기존 v6 모델 파라미터 로드
PARAMS = json.loads((Path(__file__).resolve().parent / "params_v6.json").read_text(encoding="utf-8"))


def _logit(value, epsilon):
    # 변환 및 극단값 처리
    value = min(max(float(value), epsilon), 1.0 - epsilon)
    return math.log(value / (1.0 - value))


def calculate_score(cnn_score, landmark_score):
    # cnn 및 landmark 통합
    fusion = PARAMS["fusion"]
    clip = fusion["logit_clip"]

    value = ( fusion["w_cnn"] * _logit(cnn_score, clip) + fusion["w_lm"] * _logit(landmark_score, clip) + fusion["bias"] )

    return 1.0 / (1.0 + math.exp(-value))


def classify_score(fused):
    # 융합 점수를 통한 최종 판정
    levels = PARAMS["two_level"]

    if fused >= levels["high"]:
        return "suspect"

    if fused >= levels["low"]:
        return "check"

    return "normal"


def judge(cnn_score, landmark_score):
    """
    최종 점수 산출 및 단일 판정 결과 반환.

    상태 전환, 연속 판정 횟수, 히스테리시스,
    LOG 기록, FCM 발송은 담당하지 않는다.
    """

    # 1. 최종 점수 산출
    fused = calculate_score(cnn_score, landmark_score)

    # 2. 단일 판정
    level = classify_score(fused)

    # 3. 기존 판정 메시지 유지
    message = {
        "normal": "AI 출력은 의료 진단을 대체하지 않습니다.",
        "check": "비대칭 약간 의심 · 다시 촬영해 주세요 (의료 진단 아님)",
        "suspect": "얼굴 비대칭 의심 · 확인 필요 (의료 진단 아님)",
    }[level]

    # 4. 판정 결과 반환
    return {
        "fused_score": fused,
        "score": int(round(fused * 100)),
        "level": level,
        "message": message,
        "cnn_score": float(cnn_score),
        "landmark_score": float(landmark_score),
    }