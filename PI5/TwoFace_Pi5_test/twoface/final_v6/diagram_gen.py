"""Face photo -> Two_Face colour diagram (same 68-point colour rule as the team's diagrams).

Pipeline (OpenCV only, runs on PC and on the board CPU):
  1. face box  : Haar cascade (frontal, alt2) - largest face
  2. landmarks : OpenCV LBF 68-point facemark (dlib/iBUG-300W order)
  3. drawing   : white canvas the size of the photo, parts drawn in the team's colours

Usage:
  python diagram_gen.py <image_or_dir> <out_dir> [--lbf lbfmodel.yaml]
"""
import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

# colours measured from the team diagrams (RGB)
COL = dict(
    jaw=(196, 60, 168),        # magenta jaw line 0-16
    brow_r=(240, 86, 86),      # image-left brow 17-21 (subject's right)
    brow_l=(24, 156, 230),     # image-right brow 22-26
    eye_r=(156, 108, 160),     # image-left eye 36-41
    eye_l=(36, 156, 156),      # image-right eye 42-47
    nose=(36, 36, 150),        # nose triangle 27, 31, 35
    mouth=(108, 204, 20),      # outer lip 48-59 filled
)

_HERE = Path(__file__).resolve().parent
ROT_TRIES = (0, -15, 15, -30, 30)
REFIT_SCALE, REFIT_SHIFT = 1.109, -0.171   # landmark extent -> Haar-style box (median, calibrated)
BOX_SCALE, BOX_SHIFT = 0.72, 0.0   # YOLO face box -> Haar-style square box (median of matched detections)


class YoloFace:
    """Team face detector (face_yolov8s.onnx, [1,5,8400] pre-NMS). Returns best box (x,y,w,h) or None."""
    def __init__(self, path):
        import onnxruntime as ort
        self.s = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        self.name = self.s.get_inputs()[0].name

    def __call__(self, bgr, conf=0.25):
        h, w = bgr.shape[:2]
        r = 640 / max(h, w)
        nh, nw = round(h * r), round(w * r)
        dy, dx = (640 - nh) // 2, (640 - nw) // 2
        can = np.full((640, 640, 3), 114, np.uint8)
        can[dy:dy + nh, dx:dx + nw] = cv2.resize(bgr, (nw, nh))
        x = can[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
        o = self.s.run(None, {self.name: x})[0][0]
        i = o[4].argmax()
        if o[4, i] < conf:
            return None
        cx, cy, bw, bh = o[:4, i]
        return np.array([(cx - bw / 2 - dx) / r, (cy - bh / 2 - dy) / r, bw / r, bh / r])


class Landmarker:
    def __init__(self, lbf=None, face=None):
        lbf = Path(lbf) if lbf else _HERE / "lbfmodel.yaml"
        if not lbf.exists():
            sys.exit(f"LBF model not found: {lbf} (download lbfmodel.yaml from github.com/kurnianggoro/GSOC2017/data)")
        self.det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_alt2.xml")
        self.fm = cv2.face.createFacemarkLBF()
        self.fm.loadModel(str(lbf))
        face = Path(face) if face else _HERE / "face_yolov8s.onnx"
        self.yolo = YoloFace(face) if face.exists() else None

    def __call__(self, bgr):
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        h, w = gray.shape
        box = None
        faces = self.det.detectMultiScale(gray, 1.1, 5, minSize=(max(24, w // 8), max(24, h // 8)))
        if len(faces):                            # Haar box first (LBF was trained on such boxes)
            box = max(faces, key=lambda b: b[2] * b[3])
        if box is None and self.yolo is not None: # team face detector for hard (tilted / drooping) faces
            b = self.yolo(bgr)
            if b is not None:
                # LBF was trained on square Haar-style boxes: make the box square around its centre
                cx, cy, s_ = b[0] + b[2] / 2, b[1] + b[3] / 2, max(b[2], b[3]) * BOX_SCALE
                box = np.array([cx - s_ / 2, cy - s_ / 2 + s_ * BOX_SHIFT, s_, s_]).round().astype(int)
        if box is None:
            return None, None
        bw = float(box[2])
        best = None
        # try several in-plane rotations; keep the fit whose eye line is most level in the rotated frame
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        for a0 in ROT_TRIES:
            M = cv2.getRotationMatrix2D((float(cx), float(cy)), float(a0), 1.0)
            rot = cv2.warpAffine(gray, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
            q = self._fit(rot, box)
            if q is None:
                continue
            ext = max(np.ptp(q[:, 0]), np.ptp(q[:, 1]))
            if not (0.5 * bw < ext < 1.6 * bw):
                continue
            roll = abs(np.degrees(np.arctan2(*(q[42:48].mean(0) - q[36:42].mean(0))[::-1])))
            score = roll + 0.2 * abs(a0)        # prefer the unrotated fit unless the face is clearly tilted
            if best is None or score < best[0]:
                best = (score, cv2.transform(q[None], cv2.invertAffineTransform(M))[0])
        if best is None:
            return None, None
        pts = best[1]
        # refine: undo remaining roll, re-fit with a box derived from the landmarks; keep only sane results
        for _ in range(2):
            eye_r, eye_l = pts[36:42].mean(0), pts[42:48].mean(0)
            ang = np.degrees(np.arctan2(eye_l[1] - eye_r[1], eye_l[0] - eye_r[0]))
            ctr = pts.mean(0)
            M = cv2.getRotationMatrix2D((float(ctr[0]), float(ctr[1])), float(ang), 1.0)
            rot = cv2.warpAffine(gray, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
            p_rot = cv2.transform(pts[None], M)[0]
            x0, y0 = p_rot.min(0); x1, y1 = p_rot.max(0)
            s_ = max(x1 - x0, y1 - y0) * REFIT_SCALE
            c_x, c_y = (x0 + x1) / 2, (y0 + y1) / 2 + s_ * REFIT_SHIFT
            q = self._fit(rot, np.array([c_x - s_ / 2, c_y - s_ / 2, s_, s_]).round().astype(int))
            if q is None:
                break
            old_ext = max(np.ptp(pts[:, 0]), np.ptp(pts[:, 1]))
            new_ext = max(np.ptp(q[:, 0]), np.ptp(q[:, 1]))
            if not (0.8 * old_ext < new_ext < 1.25 * old_ext):
                break
            pts = cv2.transform(q[None], cv2.invertAffineTransform(M))[0]
        return pts, box

    def _fit(self, gray, box):
        ok, pts = self.fm.fit(gray, np.array([box], dtype=np.int32))
        if not ok:
            return None
        return np.asarray(pts[0], np.float32).reshape(-1, 2)


def thickness(pts):
    face_w = np.linalg.norm(pts[16] - pts[0])
    return max(1, int(round(face_w / 90))), max(2, int(round(face_w / 30)))


def draw(pts, size, rgb_bg=(255, 255, 255)):
    """pts: (68,2) float in image coords; size: (w, h). Returns RGB uint8 diagram."""
    w, h = size
    img = np.full((h, w, 3), rgb_bg, np.uint8)
    p = np.round(pts).astype(np.int32)
    thin, thick = thickness(pts)
    c = lambda k: tuple(int(v) for v in COL[k])
    cv2.polylines(img, [p[0:17]], False, c("jaw"), thin, cv2.LINE_AA)
    cv2.polylines(img, [p[17:22]], False, c("brow_r"), thick, cv2.LINE_AA)
    cv2.polylines(img, [p[22:27]], False, c("brow_l"), thick, cv2.LINE_AA)
    cv2.fillPoly(img, [p[36:42]], c("eye_r"), cv2.LINE_AA)
    cv2.fillPoly(img, [p[42:48]], c("eye_l"), cv2.LINE_AA)
    cv2.fillPoly(img, [np.array([p[27], p[31], p[35]])], c("nose"), cv2.LINE_AA)
    cv2.fillPoly(img, [p[48:60]], c("mouth"), cv2.LINE_AA)
    return img


def plausible(pts):
    """Reject anatomically broken fits (eyes above nose tip above mouth, mouth inside jaw, sane proportions)."""
    er, el = pts[36:42].mean(0), pts[42:48].mean(0)
    iod = np.linalg.norm(el - er)
    if iod < 1:
        return False
    ang = np.arctan2(el[1] - er[1], el[0] - er[0])
    c, s_ = np.cos(-ang), np.sin(-ang)
    q = (pts - pts[27]) @ np.array([[c, -s_], [s_, c]]).T / iod
    eye_y, nose_y, mouth_y, chin_y = q[36:48, 1].mean(), q[33, 1], q[48:60, 1].mean(), q[8, 1]
    face_w = q[16, 0] - q[0, 0]
    return (eye_y < nose_y < mouth_y < chin_y and 1.4 < face_w < 3.2 and 0.4 < nose_y - eye_y < 1.6
            and q[0, 0] < q[48, 0] < q[54, 0] < q[16, 0] and abs(np.degrees(ang)) < 45)


def render_standard(pts, side=640, long=480):
    """Draw the diagram straight onto the standard canvas (white side x side, landmark extent long side = long),
    so line width and sharpness no longer depend on the source photo resolution."""
    x0, y0 = pts.min(0); x1, y1 = pts.max(0)
    s = long / max(x1 - x0, y1 - y0)
    q = (pts - [(x0 + x1) / 2, (y0 + y1) / 2]) * s + side / 2
    img = draw(q, (side, side))
    xs, ys = q[:, 0], q[:, 1]
    pad = max(thickness(q))
    box = (max(0, xs.min() - pad), max(0, ys.min() - pad), min(side, xs.max() + pad), min(side, ys.max() + pad))
    return img, box


def photo_to_diagram(lm, bgr):
    pts, box = lm(bgr)
    if pts is None:
        return None, None
    h, w = bgr.shape[:2]
    return draw(pts, (w, h)), pts


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--lbf")
    a = ap.parse_args()
    lm = Landmarker(a.lbf)
    a.out.mkdir(parents=True, exist_ok=True)
    files = [a.src] if a.src.is_file() else sorted(p for p in a.src.rglob("*") if p.suffix.lower() in (".jpg", ".png", ".jpeg"))
    miss = 0
    for f in files:
        bgr = cv2.imread(str(f))
        d, _ = photo_to_diagram(lm, bgr) if bgr is not None else (None, None)
        if d is None:
            miss += 1
            continue
        cv2.imwrite(str(a.out / (f.stem + ".jpg")), cv2.cvtColor(d, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95])
    print(f"done {len(files) - miss}/{len(files)} (no face: {miss})")
