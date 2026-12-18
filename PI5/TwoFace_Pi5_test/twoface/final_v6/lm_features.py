"""Left/right asymmetry features from 68-point landmarks (iBUG order), scale-free (divided by eye distance)."""
import numpy as np

# mirrored point pairs (subject-left, subject-right)
PAIRS = {
    "jaw":   [(i, 16 - i) for i in range(8)],
    "brow":  [(17, 26), (18, 25), (19, 24), (20, 23), (21, 22)],
    "eye":   [(36, 45), (37, 44), (38, 43), (39, 42), (40, 47), (41, 46)],
    "nose":  [(31, 35), (32, 34)],
    "mouth": [(48, 54), (49, 53), (50, 52), (59, 55), (58, 56), (60, 64), (61, 63), (67, 65)],
}
FEATURES = ["brow_dy", "eye_dy", "nose_dy", "mouth_dy", "jaw_dy", "brow_dx", "eye_dx", "mouth_dx", "jaw_dx",
            "eye_open", "mouth_corner", "mouth_tilt", "midline_shift"]


def align(p):
    """Rotate/scale so the eye line is horizontal, eye distance = 1, origin = eye midpoint."""
    le, re_ = p[36:42].mean(0), p[42:48].mean(0)
    v = re_ - le; d = np.linalg.norm(v) + 1e-9
    c, s = v / d
    R = np.array([[c, s], [-s, c]])
    q = (p - (le + re_) / 2) @ R.T / d
    # midline: x where mirrored pairs meet (median of pair midpoints)
    mids = np.array([(q[a, 0] + q[b, 0]) / 2 for g in PAIRS.values() for a, b in g])
    q[:, 0] -= np.median(mids)
    return q


def features(p):
    q = align(np.asarray(p, np.float64))
    f = {}
    for g in ["brow", "eye", "nose", "mouth", "jaw"]:
        f[g + "_dy"] = np.mean([abs(q[a, 1] - q[b, 1]) for a, b in PAIRS[g]])
    for g in ["brow", "eye", "mouth", "jaw"]:
        f[g + "_dx"] = np.mean([abs(abs(q[a, 0]) - abs(q[b, 0])) for a, b in PAIRS[g]])
    lo = abs(q[[37, 38], 1].mean() - q[[41, 40], 1].mean()); ro = abs(q[[43, 44], 1].mean() - q[[47, 46], 1].mean())
    f["eye_open"] = abs(lo - ro) / (lo + ro + 1e-6)
    f["mouth_corner"] = abs(q[48, 1] - q[54, 1])
    f["mouth_tilt"] = abs(np.arctan2(q[54, 1] - q[48, 1], q[54, 0] - q[48, 0]))
    f["midline_shift"] = abs(q[[51, 57, 62, 66], 0].mean() - q[[27, 30, 33], 0].mean())
    return np.array([f[k] for k in FEATURES])
