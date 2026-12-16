"""v6 landmark score: retrain with 68-point jitter augmentation, refit fusion + 2-level lines on val, score test once.

Problem: live LBF points shake by ~0.5 % of face width between frames; the asymmetry features are |left - right|
values, so noise alone pushes them up and the landmark score of normal faces jumps 0.3 -> 0.97.

Protocol (no YOLO retraining, CNN = existing PC INT8 ONNX):
  1. Landmark model: StandardScaler + LogisticRegression(C=0.5, balanced) on train (same as params_v6), but each
     train photo also enters as AUG_COPIES jittered copies (Gaussian, sigma = k * face width, face width = |p0 - p16|).
     k candidates: 0.25 / 0.5 / 0.75 / 1.0 %, plus the existing model (k = 0).
  2. k is chosen on val with CRITERION (fixed below before any candidate was fitted; also written to criterion.json).
  3. Fusion (LogisticRegression balanced on [logit cnn, logit lm], clip 1e-4) and lines are refit on clean val photos,
     with the same rules as params_v6: equal recall/specificity, low = highest line with recall >= 90 %,
     high = lowest line with specificity >= 90 %.
  4. Test is scored once, at 0 % and 0.5 % jitter (TEST_DRAWS draws per photo; the jittered points feed both the
     landmark score and a re-rendered v6 diagram for the CNN), old params_v6 vs new params.
params_v6.json is only read. Outputs go to runs_v6_wd0008/lm_jitter/.
"""
import csv, io, json, re, sys, time
from pathlib import Path
import numpy as np
import onnxruntime as ort
from PIL import Image
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

H = Path(__file__).resolve().parent
sys.path.insert(0, str(H / "final_v6"))
from lm_features import features  # noqa: E402
import diagram_v6  # noqa: E402

RUN = H / "runs_v6_wd0008"
OUT = RUN / "lm_jitter"
ONNX = RUN / "models" / "twoface_pruned_int8_qdq.onnx"
OLD = json.loads((H / "final_v6" / "params_v6.json").read_text(encoding="utf-8"))

KS = [0.0, 0.0025, 0.005, 0.0075, 0.01]   # 0 = existing landmark model (params_v6, no copies)
AUG_COPIES = 20                           # jittered copies per train photo (original also kept)
EVAL_K = 0.005                            # jitter seen live (diagnosis), used for val selection and test
VAL_DRAWS = TEST_DRAWS = 20
SEED_AUG, SEED_VAL, SEED_TEST = 0, 1, 2
CLIP = 1e-4
CRITERION = dict(
    primary="val landmark-only balanced accuracy, mean of (clean photos, 0.5 % jitter x20 draws), "
            "line = clean-val point where recall == specificity (same rule as params_v6 threshold)",
    tie="if within 1.0 %p of the best, take the smallest k (least change to the features)",
    reason="the live failure is a score shift under jitter; a model must stay good on clean photos AND keep "
           "normal faces below the line when points shake. Test is not used.",
)


# ---- helpers -----------------------------------------------------------------------------
def face_w(p):
    return float(np.linalg.norm(p[0] - p[16]))


def jitter(p, k, rng):
    return p + rng.normal(0.0, k * face_w(p), p.shape) if k > 0 else p.copy()


def lg(p, e=CLIP):
    p = np.clip(p, e, 1 - e); return np.log(p / (1 - p))


def sig(z):
    return 1 / (1 + np.exp(-z))


def lm_score(L, X):
    return sig(((X - np.array(L["mean"])) / np.array(L["scale"])) @ np.array(L["coef"]) + L["intercept"])


def fuse(F, c, l):
    return sig(F["w_cnn"] * lg(c, F["logit_clip"]) + F["w_lm"] * lg(l, F["logit_clip"]) + F["bias"])


def met(y, s, t):
    p = s >= t; P, N = y == 1, y == 0
    return dict(acc=float((p == P).mean()), rec=float((p & P).sum() / P.sum()), spec=float((~p & N).sum() / N.sum()))


def auc(y, s):
    a, b = s[y == 1], s[y == 0]
    return float(((a[:, None] > b[None]).sum() + .5 * (a[:, None] == b[None]).sum()) / (len(a) * len(b)))


def thr_eq(y, s):
    return min(np.unique(s), key=lambda t: abs(met(y, s, t)["rec"] - met(y, s, t)["spec"]))


def thr_low(y, s):
    return max(t for t in np.unique(s) if met(y, s, t)["rec"] >= .9)


def thr_high(y, s):
    return min(t for t in np.unique(s) if met(y, s, t)["spec"] >= .9)


class CNN:
    def __init__(self):
        self.s = ort.InferenceSession(str(ONNX), providers=["CPUExecutionProvider"]); self.n = self.s.get_inputs()[0].name

    def img(self, rgb):
        o = self.s.run(None, {self.n: rgb.astype(np.float32).transpose(2, 0, 1)[None] / 255.0})[0][0]
        s = o[4:6]; i = s.max(0).argmax(); a, b = float(s[0, i]), float(s[1, i])
        return 0.0 if max(a, b) < .25 else b / max(a + b, 1e-12)

    def pts(self, p):   # same path as build_dataset_v6: render -> JPEG q95 -> RGB
        im, _ = diagram_v6.render_v6(p); b = io.BytesIO(); Image.fromarray(im).save(b, "JPEG", quality=95); b.seek(0)
        return self.img(np.asarray(Image.open(b).convert("RGB")))


def board_scores(fn):   # same parser as board/twoface_test120/refit_board.py
    best = {}
    for line in open(fn, encoding="utf-8", errors="replace"):
        m = re.search(r'([^/]+)\.log:.*class:\s*(\d+)\s+score:\s*([0-9.]+)', line)
        if m:
            d = best.setdefault(m.group(1), {}); c = int(m.group(2)) - 1; d[c] = max(d.get(c, 0), float(m.group(3)) / 100)
    return {k: (0.0 if max(d.get(0, 0), d.get(1, 0)) < .25 else d.get(1, 0) / max(d.get(0, 0) + d.get(1, 0), 1e-12))
            for k, d in best.items()}


# ---- main --------------------------------------------------------------------------------
def main():
    OUT.mkdir(exist_ok=True)
    (OUT / "criterion.json").write_text(json.dumps(dict(CRITERION, candidates_k=KS, aug_copies=AUG_COPIES,
                                        eval_k=EVAL_K, val_draws=VAL_DRAWS, written=time.strftime("%Y-%m-%d %H:%M:%S")),
                                        indent=1, ensure_ascii=False), encoding="utf-8")
    M = list(csv.DictReader(open(RUN / "data" / "manifest_v6.csv", encoding="utf-8")))
    Z = np.load(RUN / "data" / "landmarks68.npz")
    rows = {sp: [m for m in M if m["split"] == sp] for sp in ["train", "val", "test"]}
    y = {sp: np.array([int(m["cls"]) for m in r]) for sp, r in rows.items()}
    src = {sp: np.array([m["source"] for m in r]) for sp, r in rows.items()}
    P = {sp: [Z[m["file"]].astype(np.float64) for m in r] for sp, r in rows.items()}
    feat = lambda ps: np.array([features(p) for p in ps])

    # jittered point sets, drawn once and shared by every model (paired comparison)
    rv, rt = np.random.default_rng(SEED_VAL), np.random.default_rng(SEED_TEST)
    Pv_j = [[jitter(p, EVAL_K, rv) for p in P["val"]] for _ in range(VAL_DRAWS)]
    Pt_j = [[jitter(p, EVAL_K, rt) for p in P["test"]] for _ in range(TEST_DRAWS)]
    Xv, Xt = feat(P["val"]), feat(P["test"])
    Xv_j = [feat(d) for d in Pv_j]; Xt_j = [feat(d) for d in Pt_j]
    yv_j, yt_j = np.tile(y["val"], VAL_DRAWS), np.tile(y["test"], TEST_DRAWS)

    # 1) landmark candidates ------------------------------------------------------------------
    Xtr0, ytr0 = feat(P["train"]), y["train"]
    cand = {}
    for k in KS:
        if k == 0:
            L = dict(OLD["landmark"])
        else:
            ra = np.random.default_rng(SEED_AUG)
            Xa = [Xtr0] + [feat([jitter(p, k, ra) for p in P["train"]]) for _ in range(AUG_COPIES)]
            Xa = np.vstack(Xa); ya = np.tile(ytr0, AUG_COPIES + 1)
            sc = StandardScaler().fit(Xa); lr = LogisticRegression(C=0.5, class_weight="balanced", max_iter=5000)
            lr.fit(sc.transform(Xa), ya)
            L = dict(mean=sc.mean_.tolist(), scale=sc.scale_.tolist(), coef=lr.coef_[0].tolist(), intercept=float(lr.intercept_[0]))
        sv = lm_score(L, Xv); sv_j = np.concatenate([lm_score(L, x) for x in Xv_j])
        t = thr_eq(y["val"], sv); mc, mj = met(y["val"], sv, t), met(yv_j, sv_j, t)
        nv = (y["val"] == 0); nvj = np.tile(nv, VAL_DRAWS)
        r = dict(k=k, line=float(t), clean=dict(mc, bal=(mc["rec"] + mc["spec"]) / 2, auc=auc(y["val"], sv)),
                 jit=dict(mj, bal=(mj["rec"] + mj["spec"]) / 2, auc=auc(yv_j, sv_j)),
                 normal_mean_clean=float(sv[nv].mean()), normal_mean_jit=float(sv_j[nvj].mean()),
                 normal_ge08_jit=float((sv_j[nvj] >= .8).mean()))
        r["criterion"] = (r["clean"]["bal"] + r["jit"]["bal"]) / 2
        cand[k] = dict(L=L, r=r)
        print(f"k={100 * k:.2f}%  crit {r['criterion']:.4f}  clean bal {r['clean']['bal']:.3f} auc {r['clean']['auc']:.3f} | "
              f"jit bal {r['jit']['bal']:.3f} auc {r['jit']['auc']:.3f} | normal mean {r['normal_mean_clean']:.3f}->{r['normal_mean_jit']:.3f}",
              flush=True)
    best = max(c["r"]["criterion"] for c in cand.values())
    k_sel = min(k for k, c in cand.items() if c["r"]["criterion"] >= best - 0.01)
    L_new = cand[k_sel]["L"]
    print("selected k =", k_sel, flush=True)

    # 2) CNN scores (PC INT8): clean from stored diagrams, jittered from re-rendered diagrams --------
    cnn = CNN(); t0 = time.time()
    cv = np.array([cnn.img(np.asarray(Image.open(RUN / "data" / "images" / "val" / f"{m['file']}.jpg").convert("RGB"))) for m in rows["val"]])
    ct = np.array([cnn.img(np.asarray(Image.open(RUN / "data" / "images" / "test" / f"{m['file']}.jpg").convert("RGB"))) for m in rows["test"]])
    cv_j = np.concatenate([[cnn.pts(p) for p in d] for d in Pv_j])
    ct_j = np.concatenate([[cnn.pts(p) for p in d] for d in Pt_j])
    print(f"CNN done {time.time() - t0:.0f}s", flush=True)

    # 3) fusion + lines on clean val ------------------------------------------------------------
    lv_old, lv_new = lm_score(OLD["landmark"], Xv), lm_score(L_new, Xv)
    st = LogisticRegression(class_weight="balanced").fit(np.c_[lg(cv), lg(lv_new)], y["val"])
    F_new = dict(w_cnn=float(st.coef_[0, 0]), w_lm=float(st.coef_[0, 1]), bias=float(st.intercept_[0]), logit_clip=CLIP)
    fv_new = fuse(F_new, cv, lv_new)
    t_eq, lo, hi = float(thr_eq(y["val"], fv_new)), float(thr_low(y["val"], fv_new)), float(thr_high(y["val"], fv_new))
    # baseline reproduction check: old fusion on the same val scores must give the published lines
    fv_old = fuse(OLD["fusion"], cv, lv_old)
    assert abs(thr_eq(y["val"], fv_old) - OLD["threshold"]) < 1e-6
    assert abs(thr_low(y["val"], fv_old) - OLD["two_level"]["low"]) < 1e-6 and abs(thr_high(y["val"], fv_old) - OLD["two_level"]["high"]) < 1e-6

    new = json.loads(json.dumps(OLD))
    new.update(version="v6_lmjit", landmark=L_new, threshold=t_eq)
    new["fusion"] = F_new
    new["two_level"].update(low=lo, high=hi, note="refit on clean val photos after landmark jitter training; confirm with board-camera faces")
    new["landmark_training"] = dict(
        data="train 510 photos + %d jittered copies each" % AUG_COPIES, jitter="Gaussian per point, sigma = %.2f %% of face width |p0-p16|" % (100 * k_sel),
        model="StandardScaler + LogisticRegression(C=0.5, class_weight=balanced)", k_selected=k_sel,
        selection="val only: " + CRITERION["primary"], seed=SEED_AUG)
    new["note"] = OLD["note"] + "; fusion fit with PC INT8 CNN scores on clean val (same as params_v6)"
    (OUT / "params_v6_lmjit.json").write_text(json.dumps(new, indent=1, ensure_ascii=False), encoding="utf-8")

    # 4) scoring: val (info) and test (final) -------------------------------------------------------
    systems = {"old": (OLD["landmark"], OLD["fusion"], OLD["threshold"], OLD["two_level"]["low"], OLD["two_level"]["high"]),
               "new": (L_new, F_new, t_eq, lo, hi)}
    srcs = {"val": (Xv, Xv_j, cv, cv_j, VAL_DRAWS), "test": (Xt, Xt_j, ct, ct_j, TEST_DRAWS)}
    B = board_scores(RUN / "board" / "twoface_test120" / "board_test120_m30.txt")
    cb = np.array([B.get(m["file"], 0.0) for m in rows["test"]])
    print("board m30 test photos with detections:", sum(m["file"] in B for m in rows["test"]), "/ 120 (missing -> 0, same as refit_board.py)")
    res = {}
    for sp, (X0, Xj, c0, cj, D) in srcs.items():
        for cond in ["0%", "0.5%"] + (["0% board m30"] if sp == "test" else []):
            yy = y[sp] if cond != "0.5%" else np.tile(y[sp], D)
            ss = src[sp] if cond != "0.5%" else np.tile(src[sp], D)
            X = X0 if cond != "0.5%" else np.vstack(Xj)
            c = {"0%": c0, "0.5%": cj, "0% board m30": cb}[cond]
            for name, (L, F, t, a, b) in systems.items():
                l = lm_score(L, X); f = fuse(F, c, l); N = yy == 0
                m_t, m_lo, m_hi = met(yy, f, t), met(yy, f, a), met(yy, f, b)
                res[(sp, cond, name)] = dict(
                    n=int(len(yy)), auc=auc(yy, f), lm_auc=auc(yy, l), at_t=m_t, at_low=m_lo, at_high=m_hi,
                    spec_fei=float((f[ss == "fei"] < t).mean()), spec_meei=float((f[(ss == "meei_photo") & N] < t).mean()),
                    miss_low=float((f[yy == 1] < a).mean()), sms_normal=float((f[N] >= b).mean()),
                    sms_normal_cnn_ok=float(((f >= b) & (c < .25))[N].mean()), cnn_normal_ge05=float((c[N] >= .5).mean()),
                    lm_normal_mean=float(l[N].mean()), lm_normal_ge08=float((l[N] >= .8).mean()),
                    sms_meei_normal=float((f[(ss == "meei_photo") & N] >= b).mean()))
    json.dump(dict(criterion=CRITERION, candidates={str(k): c["r"] for k, c in cand.items()}, k_selected=k_sel,
                   results={" | ".join(k): v for k, v in res.items()}),
              open(OUT / "results.json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    write_md(cand, k_sel, res, new)
    print((OUT / "compare_KO.md").read_text(encoding="utf-8"))


def pc(x): return f"{100 * x:.1f}"


def write_md(cand, k_sel, res, new):
    o = OLD
    L = ["# 랜드마크 흔들림 증강 재학습 결과 (v6_lmjit)", "",
         f"- 흔들림: 68점마다 가우시안, σ = 얼굴 폭(0번–16번 점 거리) × k. 학습 사진 510장 + 장마다 흔들린 사본 {AUG_COPIES}장.",
         f"- 고르는 기준 (후보 학습 전에 고정, criterion.json): {CRITERION['primary']}. 동률(1.0%p 이내)이면 작은 k.",
         f"- 선택: **k = {100 * k_sel:.2f}%**. 시험 세트는 아래 마지막 채점에만 사용.", "",
         "## 1. 검증 세트 후보 비교 (랜드마크 점수만)", "",
         "| k | 기준 점수 | 깨끗 균형정확도 | 깨끗 AUC | 0.5% 흔들림 균형정확도 | 0.5% AUC | 정상 평균 점수 깨끗→흔들림 | 흔들림 시 정상 중 0.8 이상 |",
         "|---|---:|---:|---:|---:|---:|---|---:|"]
    for k, c in cand.items():
        r = c["r"]; mark = " ✔" if k == k_sel else ""
        L.append(f"| {100 * k:.2f}%{' (기존)' if k == 0 else ''}{mark} | {pc(r['criterion'])} | {pc(r['clean']['bal'])} | {r['clean']['auc']:.3f} | "
                 f"{pc(r['jit']['bal'])} | {r['jit']['auc']:.3f} | {r['normal_mean_clean']:.3f} → {r['normal_mean_jit']:.3f} | {pc(r['normal_ge08_jit'])}% |")
    F = new["fusion"]; T = new["two_level"]
    L += ["", "## 2. 새 융합 계수와 기준 (깨끗한 검증 사진, 규칙은 params_v6와 동일)", "",
          "| 항목 | 기존 params_v6 | 새 params_v6_lmjit |", "|---|---|---|",
          f"| 융합 | {o['fusion']['w_cnn']:.4f}·logit(cnn) + {o['fusion']['w_lm']:.4f}·logit(lm) + {o['fusion']['bias']:.4f} | "
          f"{F['w_cnn']:.4f}·logit(cnn) + {F['w_lm']:.4f}·logit(lm) + {F['bias']:.4f} |",
          f"| 비교용 기준 (재현율 = 특이도) | {o['threshold']:.4f} | {new['threshold']:.4f} |",
          f"| 낮은 선 (재현율 90%) | {o['two_level']['low']:.4f} ({round(100 * o['two_level']['low'])}점) | {T['low']:.4f} ({round(100 * T['low'])}점) |",
          f"| 높은 선 (특이도 90%) | {o['two_level']['high']:.4f} ({round(100 * o['two_level']['high'])}점) | {T['high']:.4f} ({round(100 * T['high'])}점) |", ""]
    for sp, title in [("test", "3. 시험 세트 120장 (마지막 채점, 기준은 각 params의 검증 세트 값)"), ("val", "참고: 검증 세트 120장 (기준을 정한 세트라 낙관적)")]:
        L += [f"## {title}", "",
              f"흔들림 0.5%는 같은 사진을 {TEST_DRAWS}번 흔든 결과를 합친 값입니다 (사진 120장 × {TEST_DRAWS}). "
              "흔든 점으로 랜드마크 점수와 도식(CNN 입력)을 모두 다시 계산했습니다.", "",
              "| 조건 | params | 정확도 | 재현율 | 특이도 (FEI / MEEI 정상) | AUC | 낮은 선 재현율 | 높은 선 특이도 | 마비 놓침 (낮은 선 미만) | 정상인 문자 (높은 선 이상) | 그중 CNN 정상(<0.25) | MEEI 정상 문자 | 정상 랜드마크 평균 / 0.8 이상 | 정상인 CNN ≥ 0.5 |",
              "|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---:|"]
        for cond in ["0%", "0.5%", "0% board m30"]:
            for name in ["old", "new"]:
                r = res.get((sp, cond, name))
                if r is None: continue
                a = r["at_t"]
                L.append(f"| {cond} | {'기존' if name == 'old' else '**새**'} | {pc(a['acc'])} | {pc(a['rec'])} | {pc(a['spec'])} ({pc(r['spec_fei'])} / {pc(r['spec_meei'])}) | "
                         f"{r['auc']:.3f} | {pc(r['at_low']['rec'])} | {pc(r['at_high']['spec'])} | {pc(r['miss_low'])}% | {pc(r['sms_normal'])}% | "
                         f"{pc(r['sms_normal_cnn_ok'])}% | {pc(r['sms_meei_normal'])}% | {r['lm_normal_mean']:.3f} / {pc(r['lm_normal_ge08'])}% | {pc(r['cnn_normal_ge05'])}% |")
        L.append("")
    L += ["- 정확도·재현율·특이도는 각 params의 비교용 기준(재현율 = 특이도 선)에서 잰 값입니다.",
          "- 보드 m30 줄은 보드에서 잰 시험 세트 CNN 점수(흔들림 0%)를 그대로 쓰고 랜드마크·융합만 바꾼 결과입니다. 흔든 도식은 보드에서 돌리지 않았습니다.",
          "- 0.5% 흔들림은 실제 카메라 프레임 흔들림을 흉내 낸 것이며, 실제 보드 카메라 시험으로 확인해야 합니다."]
    (OUT / "compare_KO.md").write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
