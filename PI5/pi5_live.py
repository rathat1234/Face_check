"""Two_Face v6 · Pi 5 live check: Pi 5 camera -> diagram + landmark score -> AI-G NPU (tcnnapp) -> final score.

Test tool for the board day. Pi 5 does the CPU part (YuNet, LBF 68 points, v6 diagram, landmark score),
sends the diagram to AI-G by scp, runs tcnnapp there by ssh, reads the class/score lines from its log,
and shows CNN, landmark, final score and the 48/73 level on the camera window.
Frames are NOT saved (face photos are test-only). Only the latest diagram is kept in /tmp and overwritten.

  python3 pi5_live.py --aig root@10.10.16.88        # default --cmd: m30 model, 640x640 PNG, tcnnapp auto exit
  #    (board check 2026-12-11: input must be a 640x640 PNG, board classes are 1 = no_stroke / 2 = stroke)
  python3 pi5_live.py --onnx ../twoface_pruned_int8_qdq.onnx      # no board: same pipeline on the Pi 5 CPU
  python3 pi5_live.py ... --no-show                                 # SSH session without a screen: print only
  python3 pi5_live.py ... --no-pts                                  # do not print the 68 landmark coordinates
  python3 pi5_live.py ... --person A                                # tag rows of the coordinate CSV (use A/B/C, not names)
  Every judgement is appended to pts_log/pts_<start time>.csv (time, person, score, level, CNN, landmark, 68 x/y).
  Only numbers are saved, never the camera photo. --no-save-pts turns the file off.
  python3 pi5_live.py ... --d3g user@10.10.16.118:~/face_check/D3-G  # also update the team dashboard
     TEMPORARY stand-in for watch.py (team D3-G part): writes status.json atomically (scp .tmp + mv) and the
     diagram (not the camera photo) to captures/live_0..9.jpg. Idle heartbeat every 5 s keeps it under the 15 s limit.

Keys: q = quit. One judgement every --interval s while a face is present (enter 2 frames / leave 5 misses)."""
import argparse, csv, json, re, shlex, subprocess, sys, threading, time
from pathlib import Path
import numpy as np, cv2
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import diagram_gen as dg, diagram_gen_yunet as dgy, diagram_v6
from pi_prepare import Presence, landmark_score
from d3g_judge import judge

def cnn_from_log(text, min_conf=0.25, offset=1):
    """tcnnapp log -> stroke/(stroke+no_stroke); best box per class, score printed in %. None if no lines.
    The board prints class 1 = no_stroke, 2 = stroke (0 is reserved for background), so offset=1."""
    hits = re.findall(r"class:\s*(\d+)\s+score:[ \t]*([0-9.eE+-]+)", text)
    if not hits: return None, {}
    best = {0: 0.0, 1: 0.0}
    for c, s in hits:
        c = int(c) - offset
        if c in best: best[c] = max(best[c], float(s) / 100.0)
    a, b = best[0], best[1]
    return (0.0 if max(a, b) < min_conf else b / max(a + b, 1e-12)), best

def as_board_input(diag_rgb):
    """Same bytes path as the training diagrams (JPEG q95) -> 640x640 image (NOT board_image.py, which pads to 1280x720)."""
    ok, b = cv2.imencode(".jpg", cv2.cvtColor(diag_rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95])
    return cv2.imdecode(b, cv2.IMREAD_COLOR)

class Board:
    def __init__(self, a):
        self.a = a; self.ssh = ["-o", "ControlMaster=auto", "-o", "ControlPath=/tmp/twoface_ssh_%r@%h",
                                "-o", "ControlPersist=120", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
        self.sess = None
        if a.onnx:
            import onnxruntime as ort
            self.sess = ort.InferenceSession(a.onnx, providers=["CPUExecutionProvider"])
        else:
            self.run(["ssh", *self.ssh, a.aig, f"mkdir -p {shlex.quote(a.remote_dir)}"])

    def run(self, cmd):
        return subprocess.run(cmd, capture_output=True, text=True, timeout=self.a.timeout)

    def score(self, png_bgr):
        if self.sess:
            x = cv2.cvtColor(png_bgr, cv2.COLOR_BGR2RGB).astype(np.float32).transpose(2, 0, 1)[None] / 255.0
            o = self.sess.run(None, {self.sess.get_inputs()[0].name: x})[0][0].reshape(6, -1)[4:6]
            i = int(o.max(0).argmax()); c0, c1 = float(o[0, i]), float(o[1, i])
            return (0.0 if max(c0, c1) < 0.25 else c1 / max(c0 + c1, 1e-12)), {0: c0, 1: c1}, ""
        local = Path("/tmp/twoface_live.png"); cv2.imwrite(str(local), png_bgr)
        rimg = f"{self.a.remote_dir}/live.png"; rlog = f"{self.a.remote_dir}/live.log"
        r = self.run(["scp", "-q", *self.ssh, str(local), f"{self.a.aig}:{rimg}"])
        if r.returncode: return None, {}, "scp 실패: " + r.stderr.strip()[-200:]
        r = self.run(["ssh", *self.ssh, self.a.aig, self.a.cmd.format(img=rimg, log=rlog)])
        c, best = cnn_from_log(r.stdout + r.stderr)
        return c, best, ("" if c is not None else "로그에 class 줄 없음: " + (r.stdout + r.stderr).strip()[-200:])

class Dash:
    """Temporary watch.py stand-in: push status.json (+ diagram jpg) to the D3-G dashboard folder."""
    def __init__(self, target, board):
        self.host, self.dir = target.split(":", 1); self.b = board; self.n = 0; self.lock = threading.Lock()
        self.b.run(["ssh", *self.b.ssh, self.host, f"mkdir -p {self.dir}/captures"])

    def push(self, st, diag_bgr=None):
        with self.lock:
            try:
                if diag_bgr is not None:
                    name = f"live_{self.n % 10}.jpg"; self.n += 1; cv2.imwrite("/tmp/twoface_dash.jpg", diag_bgr)
                    self.b.run(["scp", "-q", *self.b.ssh, "/tmp/twoface_dash.jpg", f"{self.host}:{self.dir}/captures/{name}"])
                    st["image_url"] = f"/captures/{name}"
                Path("/tmp/twoface_status.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
                r = self.b.run(["scp", "-q", *self.b.ssh, "/tmp/twoface_status.json", f"{self.host}:{self.dir}/status.json.tmp"])
                if not r.returncode: self.b.run(["ssh", *self.b.ssh, self.host, f"mv -f {self.dir}/status.json.tmp {self.dir}/status.json"])
                else: print("D3-G scp 실패:", r.stderr.strip()[-200:])
            except subprocess.TimeoutExpired:
                print("D3-G timeout")

def status(state, face, msg, score=None, latency=None, alert="미연동", aig="미확인", last_img=None):
    return {"state": state, "face_detected": face, "score": score, "blink_count": None, "dwell_sec": None,
            "latency_sec": latency, "image_url": last_img, "alert_status": alert, "message": msg,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
            "devices": {"d3g": "연결", "aig": aig, "camera": "연결", "sms": "미연동"}}

PTS_GROUPS = [("턱", 0, 17), ("눈썹", 17, 27), ("코", 27, 36), ("눈", 36, 48), ("입", 48, 68)]

def pts_text(pts):
    """68 landmark points (camera pixels) -> one line per face part. Printed to the terminal only, never saved."""
    return "\n".join(f"    {name:3s} {a:2d}-{b-1:2d}: " + " ".join(f"({x:.0f},{y:.0f})" for x, y in pts[a:b])
                     for name, a, b in PTS_GROUPS)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", type=int, default=0)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--aig", help="user@host of AI-G, e.g. root@10.10.16.88"); g.add_argument("--onnx")
    ap.add_argument("--cmd", default='(sleep 3; echo x) | tcnnapp -i file -p {img} -w 640 -h 640 -o file -P /tmp/twoface_live_out.png -W 640 -H 640 -n /home/root/twoface/twoface_quantized_m30/ > {log} 2>&1; cat {log}',
                    help="command run on AI-G; {img} {log} are filled in (default: m30 model, 640x640 input, auto exit)")
    ap.add_argument("--remote-dir", default="/tmp/twoface_live")
    ap.add_argument("--interval", type=float, default=3.0); ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument("--lbf", default=str(HERE.parent / "lbfmodel.yaml")); ap.add_argument("--no-show", action="store_true")
    ap.add_argument("--d3g", help="user@host:dir of D3-G server.py (temporary dashboard push)")
    ap.add_argument("--no-pts", action="store_true", help="do not print the 68 landmark coordinates")
    ap.add_argument("--no-save-pts", action="store_true", help="do not write the coordinate CSV")
    ap.add_argument("--pts-dir", default=str(HERE.parent / "pts_log"), help="folder for the coordinate CSV")
    ap.add_argument("--person", default="", help="pseudonym for the CSV rows, e.g. A (not a real name)")
    a = ap.parse_args()

    pts_csv = None
    if not a.no_save_pts:
        Path(a.pts_dir).mkdir(parents=True, exist_ok=True)
        pts_csv = Path(a.pts_dir) / time.strftime("pts_%Y%m%d_%H%M%S.csv")
        with open(pts_csv, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerow(["time", "person", "score", "level", "cnn", "landmark", "ms"]
                                   + [f"{c}{i}" for i in range(68) for c in ("x", "y")])
        print("좌표 기록 파일:", pts_csv)
    lm = dgy.Landmarker(a.lbf); pres = Presence(2, 5); board = Board(a)
    cap = cv2.VideoCapture(a.camera)
    if not cap.isOpened(): sys.exit(f"camera {a.camera} not opened")
    last = {"text": "waiting for face", "color": (200, 200, 200), "img": None, "face": False}
    busy = threading.Event(); t_last = 0.0
    dash = Dash(a.d3g, board) if a.d3g else None
    if dash:
        def heartbeat():   # keeps the dashboard from going 'offline' (15 s) while nobody is in front of the camera
            while True:
                time.sleep(5)
                if not last["face"] and not busy.is_set(): dash.push(status("idle", False, "얼굴 없음 · 대기 중", last_img=last["img"]))
        threading.Thread(target=heartbeat, daemon=True).start()

    def work(diag, l, pts):
        try:
            t0 = time.time(); c, best, err = board.score(as_board_input(diag)); ms = int((time.time() - t0) * 1000)
            if c is None:
                last.update(text=err, color=(0, 165, 255)); print(time.strftime("%H:%M:%S"), err)
                if dash: dash.push(status("fail", True, "AI-G 결과 없음: " + err[:80], aig="오류", last_img=last["img"]))
                return
            j = judge(c, l)
            col = {"normal": (0, 180, 0), "check": (0, 200, 255), "suspect": (0, 0, 255)}[j["level"]]
            name = {"normal": "정상", "check": "확인 권장", "suspect": "마비 의심"}[j["level"]]
            last.update(text=f"score {j['score']} {j['level']}  cnn {c:.3f} lm {l:.3f}  {ms}ms", color=col)
            if dash:
                st = status(j["state"], True, j["message"], score=j["score"], latency=round(ms / 1000, 1),
                            alert="발송 대상(미연동)" if j["level"] == "suspect" else "-", aig="NPU" if not a.onnx else "PC/CPU")
                st["level"] = j["level"]; dash.push(st, as_board_input(diag)); last["img"] = st.get("image_url")
            print(f"{time.strftime('%H:%M:%S')}  점수 {j['score']:3d}  {name:6s}  CNN {c:.3f} (c0 {best.get(0, 0):.2f} c1 {best.get(1, 0):.2f})"
                  f"  랜드마크 {l:.3f}  {ms} ms")
            if not a.no_pts: print(pts_text(pts))
            if pts_csv:
                with open(pts_csv, "a", newline="", encoding="utf-8-sig") as f:
                    csv.writer(f).writerow([time.strftime("%Y-%m-%d %H:%M:%S"), a.person, j["score"], j["level"],
                                            f"{c:.4f}", f"{l:.4f}", ms] + [f"{v:.1f}" for v in np.asarray(pts).reshape(-1)])
        except subprocess.TimeoutExpired:
            last.update(text="AI-G timeout", color=(0, 165, 255)); print("AI-G timeout")
        finally:
            busy.clear()

    while True:
        ok, bgr = cap.read()
        if not ok: time.sleep(0.05); continue
        pts, box = lm(bgr); face = pts is not None and dg.plausible(pts)
        ev = pres.update(face); now = time.time(); last["face"] = pres.inside
        if ev == "leave": last.update(text="face left", color=(200, 200, 200)); print("leave")
        if face and pres.inside and not busy.is_set() and now - t_last >= a.interval:
            diag, _ = diagram_v6.render_v6(pts); busy.set(); t_last = now
            threading.Thread(target=work, args=(diag, landmark_score(pts), pts.copy()), daemon=True).start()
        if not a.no_show:
            view = bgr.copy()
            if box is not None:
                x, y, w, h = [int(v) for v in box]; cv2.rectangle(view, (x, y), (x + w, y + h), last["color"], 2)
            if pts is not None:
                for p in pts.astype(int): cv2.circle(view, tuple(p), 1, (255, 255, 0), -1)
            cv2.putText(view, last["text"], (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, last["color"], 2)
            cv2.imshow("Two_Face live (not saved)", view)
            if cv2.waitKey(1) & 0xFF == ord("q"): break
    cap.release(); cv2.destroyAllWindows()

if __name__ == "__main__":
    main()
