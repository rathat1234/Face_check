"""Landmarks + diagrams with OpenCV YuNet face detection (v6 pipeline).
photo -> YuNet face box (calibrated to the Haar-style square box LBF was trained on) -> LBF 68 landmarks
      -> rotation tries + landmark-based refit (same as diagram_gen) -> render_standard diagram.
Fallback when YuNet finds nothing: OpenCV Haar. The team YOLO face model is not used.
Calibration (973 MEEI+FEI photos where both detect): Haar centre = YuNet centre + (0.001, -0.023) * s,
Haar side = 0.909 * s, s = max(YuNet w, h)."""
import sys
from pathlib import Path
import cv2
import numpy as np
import diagram_gen as dg
from diagram_gen import draw, render_standard, plausible, thickness  # noqa: F401  (same drawing as before)

_HERE = Path(__file__).resolve().parent
YUNET_CAL = (0.001, -0.023, 0.909)
YUNET_SCORE = 0.6
YUNET_MAX_SIDE = 960        # detect on a down-scaled copy, boxes are scaled back


class YuNetFace:
    def __init__(self, model=None, score=YUNET_SCORE):
        model = Path(model) if model else _HERE / "face_detection_yunet_2023mar.onnx"
        self.det = cv2.FaceDetectorYN.create(str(model), "", (320, 320), score, 0.3, 50)

    def __call__(self, bgr):
        h, w = bgr.shape[:2]; s = min(1.0, YUNET_MAX_SIDE / max(h, w))
        im = cv2.resize(bgr, (int(w * s), int(h * s))) if s < 1 else bgr
        self.det.setInputSize((im.shape[1], im.shape[0])); _, f = self.det.detect(im)
        if f is None or not len(f):
            return None
        b = max(f, key=lambda r: r[2] * r[3])[:4] / s
        side = max(b[2], b[3]); cx = b[0] + b[2] / 2 + YUNET_CAL[0] * side; cy = b[1] + b[3] / 2 + YUNET_CAL[1] * side
        sq = YUNET_CAL[2] * side
        return np.array([cx - sq / 2, cy - sq / 2, sq, sq]).round().astype(int)


class Landmarker(dg.Landmarker):
    """Same fitting as diagram_gen.Landmarker; only the face box comes from YuNet (Haar as fallback)."""
    def __init__(self, lbf=None, yunet=None):
        super().__init__(lbf, face=str(_HERE / "__no_yolo__.onnx"))   # disables the YOLO fallback
        self.yn = YuNetFace(yunet)
        self.last_detector = None

    def detect_box(self, bgr, gray):
        box = self.yn(bgr)
        if box is not None:
            self.last_detector = "yunet"; return box
        h, w = gray.shape
        faces = self.det.detectMultiScale(gray, 1.1, 5, minSize=(max(24, w // 8), max(24, h // 8)))
        if len(faces):
            self.last_detector = "haar"; return max(faces, key=lambda b: b[2] * b[3])
        self.last_detector = None; return None

    def __call__(self, bgr):
        gray = cv2.equalizeHist(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
        h, w = gray.shape
        box = self.detect_box(bgr, gray)
        if box is None:
            return None, None
        bw = float(box[2]); best = None
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        for a0 in dg.ROT_TRIES:                       # same rotation tries as diagram_gen
            M = cv2.getRotationMatrix2D((float(cx), float(cy)), float(a0), 1.0)
            rot = cv2.warpAffine(gray, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
            q = self._fit(rot, box)
            if q is None:
                continue
            ext = max(np.ptp(q[:, 0]), np.ptp(q[:, 1]))
            if not (0.5 * bw < ext < 1.6 * bw):
                continue
            roll = abs(np.degrees(np.arctan2(*(q[42:48].mean(0) - q[36:42].mean(0))[::-1])))
            score = roll + 0.2 * abs(a0)
            if best is None or score < best[0]:
                best = (score, cv2.transform(q[None], cv2.invertAffineTransform(M))[0])
        if best is None:
            return None, None
        pts = best[1]
        for _ in range(2):                            # same landmark-based refit as diagram_gen
            eye_r, eye_l = pts[36:42].mean(0), pts[42:48].mean(0)
            ang = np.degrees(np.arctan2(eye_l[1] - eye_r[1], eye_l[0] - eye_r[0]))
            ctr = pts.mean(0)
            M = cv2.getRotationMatrix2D((float(ctr[0]), float(ctr[1])), float(ang), 1.0)
            rot = cv2.warpAffine(gray, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
            p_rot = cv2.transform(pts[None], M)[0]
            x0, y0 = p_rot.min(0); x1, y1 = p_rot.max(0)
            s_ = max(x1 - x0, y1 - y0) * dg.REFIT_SCALE
            c_x, c_y = (x0 + x1) / 2, (y0 + y1) / 2 + s_ * dg.REFIT_SHIFT
            q = self._fit(rot, np.array([c_x - s_ / 2, c_y - s_ / 2, s_, s_]).round().astype(int))
            if q is None:
                break
            old_ext = max(np.ptp(pts[:, 0]), np.ptp(pts[:, 1])); new_ext = max(np.ptp(q[:, 0]), np.ptp(q[:, 1]))
            if not (0.8 * old_ext < new_ext < 1.25 * old_ext):
                break
            pts = cv2.transform(q[None], cv2.invertAffineTransform(M))[0]
        return pts, box


def photo_to_diagram(lm, bgr):
    pts, _ = lm(bgr)
    if pts is None or not plausible(pts):
        return None, None
    img, _ = render_standard(pts)
    return img, pts
