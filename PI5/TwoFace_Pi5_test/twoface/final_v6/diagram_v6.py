"""v6 diagram = team colour diagram + mirrored-face overlay.
The 68 points are reflected with left/right index swap, then fitted back onto the face with a least-squares
similarity transform (brows/eyes/nose/mouth), so head roll and shift cancel and only local asymmetry is left. The
reflection is drawn on top in thin dark grey (jaw left out: head turn moves it even on symmetric faces). A symmetric face -> overlay sits on the original lines;
a palsied face -> overlay separates at the brow / eye / mouth corner. The gap is amplified x AMP so the
asymmetry is several pixels wide instead of 1-2. Same canvas/box rule as diagram_gen.render_standard."""
import numpy as np, cv2
import diagram_gen as dg
MIR = np.array(list(range(16, -1, -1)) + list(range(26, 16, -1)) + [27, 28, 29, 30] + [35, 34, 33, 32, 31]
               + [45, 44, 43, 42, 47, 46, 39, 38, 37, 36, 41, 40]
               + [54, 53, 52, 51, 50, 49, 48, 59, 58, 57, 56, 55] + [64, 63, 62, 61, 60, 67, 66, 65])
assert sorted(MIR) == list(range(68))
AMP = 1.5
GREY = (60, 60, 60)
FIT = np.r_[17:68]   # brows, nose, eyes, mouth (jaw left out: it moves most with head turn)
def _sim(a, b):
    """least-squares similarity transform mapping a -> b (rotation, scale, shift)."""
    ma, mb = a.mean(0), b.mean(0); A, B = a - ma, b - mb
    U, S, Vt = np.linalg.svd(A.T @ B); R = U @ Vt
    if np.linalg.det(R) < 0: U[:, -1] *= -1; R = U @ Vt
    s = S.sum() / (A ** 2).sum()
    return lambda p: (p - ma) @ R * s + mb
def mirrored(q):
    m = q[MIR].copy(); m[:, 0] = -m[:, 0]          # left/right swapped reflection
    m = _sim(m[FIT], q[FIT])(m)                     # best overall fit -> head roll/shift/scale removed
    return q + AMP * (m - q)
def render_v6(pts, side=640, long=480):
    x0, y0 = pts.min(0); x1, y1 = pts.max(0)
    s = long / max(x1 - x0, y1 - y0)
    q = (pts - [(x0 + x1) / 2, (y0 + y1) / 2]) * s + side / 2
    img = dg.draw(q, (side, side))
    o = np.round(mirrored(q)).astype(np.int32); thin, _ = dg.thickness(q); t = max(1, thin)
    for a, b, closed in [(17, 22, False), (22, 27, False), (27, 31, False), (31, 36, False),
                         (36, 42, True), (42, 48, True), (48, 60, True)]:
        cv2.polylines(img, [o[a:b]], closed, GREY, t, cv2.LINE_AA)
    allq = np.vstack([q, mirrored(q)[17:]]); pad = max(dg.thickness(q))
    box = (max(0, allq[:, 0].min() - pad), max(0, allq[:, 1].min() - pad), min(side, allq[:, 0].max() + pad), min(side, allq[:, 1].max() + pad))
    return img, box
