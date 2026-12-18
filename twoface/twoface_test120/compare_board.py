"""PC (ONNX INT8) vs AI-G NPU comparison for the 120 test diagrams. Prints the README table.

On the board, after running tcnnapp on every in/*.png (one log per image, file name = image name):
    grep -H "class:" <log folder>/*.log > board_test120.txt        # copy this file back to this folder
On the PC:
    python compare_board.py board_test120.txt [--ms 12.3]      # --ms = board NPU time (warm-up excluded)

Board CNN score = best class-1 box / (best class-0 + best class-1), 0 if both < 0.25 (same rule as ai_g_infer).
'PC (board rule)' recomputes PC with the board's conf 0.05 cut, so the two columns differ only by NPU conversion."""
import argparse, csv, json, re, sys
from pathlib import Path
import numpy as np
HERE = Path(__file__).resolve().parent; F = HERE.parents[2] / "final_v6"; sys.path.insert(0, str(F))
from d3g_judge import fuse

def board_scores(text):
    best = {}
    for line in text.splitlines():
        m = re.search(r"([^/\\:]+)\.log:.*class:\s*(\d+)\s+score:[ \t]*([0-9.eE+-]+)", line)
        if not m: continue
        d = best.setdefault(m.group(1), {0: 0.0, 1: 0.0}); c = int(m.group(2))
        if c in d: d[c] = max(d[c], float(m.group(3)) / 100)
    return {k: (0.0 if max(v.values()) < 0.25 else v[1] / max(v[0] + v[1], 1e-12)) for k, v in best.items()}

def pc_board_rule(r, conf):
    rr, m = float(r["pc_ratio"]), float(r["pc_max"])
    a, b = (m, rr * m / (1 - rr)) if rr < 0.5 else ((1 - rr) * m / rr, m)
    a, b = (a if a >= conf else 0), (b if b >= conf else 0)
    return 0.0 if max(a, b) < 0.25 else b / max(a + b, 1e-12)

def metrics(y, s, t):
    p = s >= t; return (100 * (p == (y == 1)).mean(), 100 * (p & (y == 1)).sum() / (y == 1).sum(), 100 * (~p & (y == 0)).sum() / (y == 0).sum())

ap = argparse.ArgumentParser(); ap.add_argument("log"); ap.add_argument("--ms", type=float); ap.add_argument("--conf", type=float, default=0.05)
a = ap.parse_args()
R = list(csv.DictReader(open(HERE / "PC_test120_reference.csv", encoding="utf-8"))); T = json.load(open(HERE / "thresholds.json"))
B = board_scores(Path(a.log).read_text(encoding="utf-8", errors="replace"))
miss = [r["name"] for r in R if r["name"] not in B]
if miss: print(f"! board log missing {len(miss)} images (scored as no box -> 0): {miss[:5]}")
y = np.array([int(r["label"]) for r in R]); lm = [float(r["lm"]) for r in R]
pc = np.array([float(r["pc_cnn"]) for r in R]); pcb = np.array([pc_board_rule(r, a.conf) for r in R]); bd = np.array([B.get(r["name"], 0.0) for r in R])
fz = lambda c: np.array([fuse(x, l) for x, l in zip(c, lm)])
d = np.abs(bd - pcb); i = int(d.argmax())
four = ["meei_completeflaccid2_1", "meei_severeflaccid2_1", "meei_normal2_1", "fei_1-11"]
d4 = [abs(B.get(n, 0) - pcb[[r["name"] for r in R].index(n)]) for n in four if n in B]
f = lambda m: " / ".join(f"{x:.1f}" for x in m)
print("| 항목 | PC (ONNX INT8) | PC (보드 규칙 conf 0.05) | AI-G NPU |\n|---|---|---|---|")
if d4: print(f"| 그림 4장 CNN 점수 차이 | 기준 | 기준 | 최대 {max(d4):.3f} |")
print(f"| 시험 120장 CNN 점수 차이 | – | 기준 | 평균 {d.mean():.3f} · 최대 {d.max():.3f} ({R[i]['name']}) |")
print(f"| 시험 120장 CNN 단독 (정확도 / 재현율 / 특이도) | {f(metrics(y, pc, T['cnn_threshold']))} | {f(metrics(y, pcb, T['cnn_threshold']))} | {f(metrics(y, bd, T['cnn_threshold']))} |")
print(f"| 시험 120장 CNN + 랜드마크 | {f(metrics(y, fz(pc), T['fused_threshold']))} | {f(metrics(y, fz(pcb), T['fused_threshold']))} | {f(metrics(y, fz(bd), T['fused_threshold']))} |")
print(f"| 추론 시간 (예열 제외 평균) | 17.5 ms (PC CPU) | – | {a.ms} ms |" if a.ms else "| 추론 시간 | 17.5 ms (PC CPU) | – | --ms 로 입력 |")
n = (np.abs(fz(bd) - fz(pcb)) * 100).round()
print(f"\n최종 점수(0~100) 차이: 평균 {n.mean():.1f}점, 최대 {n.max():.0f}점 · 48/73 구간이 바뀐 그림 {sum(1 for p, q in zip(fz(pcb), fz(bd)) if (p >= .4798) + (p >= .7266) != (q >= .4798) + (q >= .7266))}/120")
