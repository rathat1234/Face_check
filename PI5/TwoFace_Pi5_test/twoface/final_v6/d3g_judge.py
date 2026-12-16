"""Two_Face v6 · D3-G side reference: combine Pi landmark score + AI-G CNN score -> 2-level judgement -> status.json.
Reference for watch.py (owner: D3-G). Same keys as D3-G/status.example.json; score 0-100, not a probability.

  python d3g_judge.py --event events/x.json --aig out/x.csv --status status.json --captures captures

Levels (params_v6.json "two_level"): score < 48 normal / 48-72 check (screen only) / >= 73 suspect (SMS)."""
import argparse, base64, csv, json, os, time
from pathlib import Path
import numpy as np
HERE = Path(__file__).resolve().parent
P = json.loads((HERE / "params_v6.json").read_text(encoding="utf-8"))

def fuse(cnn, landmark):
    F = P["fusion"]; e = F["logit_clip"]; lg = lambda p: np.log(min(max(p, e), 1 - e) / (1 - min(max(p, e), 1 - e)))
    return float(1 / (1 + np.exp(-(F["w_cnn"] * lg(cnn) + F["w_lm"] * lg(landmark) + F["bias"]))))

def judge(cnn, landmark):
    f = fuse(cnn, landmark); T = P["two_level"]
    level = "suspect" if f >= T["high"] else "check" if f >= T["low"] else "normal"
    msg = {"normal": "AI 출력은 의료 진단을 대체하지 않습니다.",
           "check": "비대칭 약간 의심 · 다시 촬영해 주세요 (의료 진단 아님)",
           "suspect": "얼굴 비대칭 의심 · 확인 필요 (의료 진단 아님)"}[level]
    return {"score": int(round(100 * f)), "level": level, "state": "normal" if level == "normal" else "risk", "message": msg}

def write_atomic(path, data):
    tmp = Path(str(path) + ".tmp"); tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8"); os.replace(tmp, path)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", required=True); ap.add_argument("--aig", required=True)
    ap.add_argument("--status", default="status.json"); ap.add_argument("--captures", default="captures")
    a = ap.parse_args()
    ev = json.loads(Path(a.event).read_text(encoding="utf-8")); r = next(csv.DictReader(open(a.aig, encoding="utf-8")))
    j = judge(float(r["cnn"]), float(ev["landmark_score"]))
    Path(a.captures).mkdir(parents=True, exist_ok=True); name = ev["event_id"].replace(":", "_") + ".jpg"
    (Path(a.captures) / name).write_bytes(base64.b64decode(ev.get("photo_jpg") or ev["diagram_jpg"]))
    st = {"state": j["state"], "score": j["score"], "face_detected": True, "blink_count": None, "dwell_sec": None,
          "latency_sec": round(int(r["infer_ms"]) / 1000, 1), "image_url": f"/captures/{name}", "message": j["message"],
          "alert_status": "발송 대상" if j["level"] == "suspect" else "미발송", "timestamp": time.strftime("%H:%M:%S"),
          "devices": {"d3g": "연결", "aig": "연결", "camera": "연결", "sms": "미연동"}}
    write_atomic(a.status, st); print(j["level"], j["score"], "->", a.status)
