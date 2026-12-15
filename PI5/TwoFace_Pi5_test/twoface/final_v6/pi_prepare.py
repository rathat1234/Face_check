"""Two_Face v6 · Pi 5 side (CPU): webcam -> face event -> v6 diagram + landmark score -> MQTT.

Follows the class edge-monitoring design: look at every frame cheaply on the CPU, turn presence into events
(enter after 2 face frames in a row, leave after 5 misses), and only send events. AI-G is called per event.

  python pi_prepare.py --camera 0 --broker 10.10.16.118 --prefix team3 --cam cam1
  python pi_prepare.py --images a.jpg b.jpg --out events          # offline check, no MQTT (writes json + jpg)

Event payload (topic {prefix}/{cam}/event, QoS 1, not retained), JSON:
  event_id, cam, kind (enter / check), time, landmark_score (0-1),
  diagram_jpg (base64, 640x640 v6 diagram = AI-G input), photo_jpg (base64 raw frame, optional --send-photo)
Status (topic {prefix}/{cam}/status, QoS 1, retained, every 5 s): online, fps, infer_ms; last will = offline.
While a face stays, a 'check' event is sent every --interval s so the judgement keeps updating."""
import argparse, base64, json, sys, time
from pathlib import Path
import numpy as np, cv2
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import diagram_gen as dg, diagram_gen_yunet as dgy, diagram_v6
from lm_features import features
P = json.loads((HERE / "params_v6.json").read_text(encoding="utf-8"))

def landmark_score(pts):
    L = P["landmark"]; x = (features(pts) - np.array(L["mean"])) / np.array(L["scale"])
    return float(1 / (1 + np.exp(-(x @ np.array(L["coef"]) + L["intercept"]))))

def jpg_b64(img_bgr, q=95):   # same JPEG quality as the training diagrams
    ok, b = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, q]); return base64.b64encode(b.tobytes()).decode()

class Presence:
    """Class rule: enter after `enter` face frames in a row, leave after `leave` misses in a row."""
    def __init__(self, enter=2, leave=5): self.enter, self.leave, self.inside, self.hit, self.miss = enter, leave, False, 0, 0
    def update(self, face):
        if face: self.hit += 1; self.miss = 0
        else: self.miss += 1; self.hit = 0
        if not self.inside and self.hit >= self.enter: self.inside = True; return "enter"
        if self.inside and self.miss >= self.leave: self.inside = False; return "leave"
        return None

def frames(a):
    if a.images:
        for p in a.images:
            im = cv2.imread(p)
            if im is not None: yield Path(p).stem, im
    else:
        cap = cv2.VideoCapture(a.camera); n = 0
        while True:
            ok, im = cap.read()
            if not ok: time.sleep(0.05); continue
            n += 1; yield f"f{n:06d}", im

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", type=int, default=0); ap.add_argument("--images", nargs="*")
    ap.add_argument("--broker"); ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--prefix", default="team3"); ap.add_argument("--cam", default="cam1")
    ap.add_argument("--interval", type=float, default=5.0); ap.add_argument("--send-photo", action="store_true")
    ap.add_argument("--lbf", default=str(HERE.parent / "lbfmodel.yaml")); ap.add_argument("--out", default="events")
    a = ap.parse_args()
    lm = dgy.Landmarker(a.lbf); pres = Presence(1 if a.images else 2, 5)   # offline images: each photo counts
    cli = None
    if a.broker:
        import paho.mqtt.client as mqtt
        cli = mqtt.Client(); st = f"{a.prefix}/{a.cam}/status"
        cli.will_set(st, json.dumps({"online": False}), qos=1, retain=True)
        cli.connect(a.broker, a.port); cli.loop_start()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    last_check = last_status = 0.0; t_prev = time.time(); fps = 0.0
    for fid, bgr in frames(a):
        t0 = time.time(); pts, box = lm(bgr)
        face = pts is not None and dg.plausible(pts)
        kind = pres.update(face); now = time.time()
        if face and pres.inside and kind is None and (a.images or now - last_check >= a.interval): kind = "check"
        if kind in ("enter", "check") and face:
            diag, _ = diagram_v6.render_v6(pts); l = landmark_score(pts)
            ev = {"event_id": f"{a.cam}:{int(now * 1000)}:{kind}", "cam": a.cam, "kind": kind, "frame": fid,
                  "time": time.strftime("%Y-%m-%d %H:%M:%S"), "landmark_score": round(l, 4),
                  "diagram_jpg": jpg_b64(cv2.cvtColor(diag, cv2.COLOR_RGB2BGR))}
            if a.send_photo: ev["photo_jpg"] = jpg_b64(bgr)                    # raw frame, nothing drawn on it
            if cli: cli.publish(f"{a.prefix}/{a.cam}/event", json.dumps(ev), qos=1)
            else:
                (out / f"{fid}.json").write_text(json.dumps(ev), encoding="utf-8")
                cv2.imwrite(str(out / f"{fid}_diagram.jpg"), cv2.cvtColor(diag, cv2.COLOR_RGB2BGR))
            last_check = now; print(kind, fid, "landmark", round(l, 3))
        elif kind == "leave":
            if cli: cli.publish(f"{a.prefix}/{a.cam}/event", json.dumps({"event_id": f"{a.cam}:{int(now*1000)}:leave", "cam": a.cam, "kind": "leave", "time": time.strftime("%Y-%m-%d %H:%M:%S")}), qos=1)
            print("leave", fid)
        dt = time.time() - t_prev; t_prev = time.time(); fps = 0.9 * fps + 0.1 * (1 / max(dt, 1e-3))
        if cli and now - last_status >= 5:
            cli.publish(f"{a.prefix}/{a.cam}/status", json.dumps({"online": True, "fps": round(fps, 1), "infer_ms": int((time.time() - t0) * 1000)}), qos=1, retain=True)
            last_status = now

if __name__ == "__main__":
    main()
