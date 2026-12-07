#!/usr/bin/env python3
"""
Low-power person detection for Raspberry Pi + USB webcam.

Pipeline (energy-aware):
  1. Camera runs at low resolution / low FPS (default 320x240 @ 10 fps; this webcam stalls at 5 fps).
  2. Every frame: a very cheap motion test on an 80x60 grayscale thumbnail.
  3. The neural detector (YOLO11n, ONNX Runtime, 320 px, person class only) runs ONLY when
       - motion is detected, or
       - a person was seen recently (tracking mode, capped at --track-fps), or
       - --idle-check seconds have passed without inference (catches a person standing still).
  4. Events (person appeared / left) are logged; a snapshot is saved on appearance.

Optional: --http PORT serves a live annotated MJPEG view (only encodes while someone watches).
Run:  ~/persondet/venv/bin/python person_detect.py --http 8080
"""
import argparse
import datetime as dt
import http.server
import logging
import os
import re
import socketserver
import json
import socket
import subprocess
import threading
import time
import urllib.request
import uuid

import cv2
import numpy as np
import onnxruntime as ort

PERSON_CLASS = 0  # COCO index for "person"


# --------------------------------------------------------------------------- detector
class YoloPersonDetector:
    """YOLO11n ONNX (output 1x84xN: cx,cy,w,h + 80 class scores), person class only."""

    def __init__(self, model_path, threads=4, conf=0.45, iou=0.5):
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        inp = self.sess.get_inputs()[0]
        self.input_name = inp.name
        self.size = int(inp.shape[2])  # square input, e.g. 320
        self.conf, self.iou = conf, iou

    def _letterbox(self, img):
        h, w = img.shape[:2]
        r = self.size / max(h, w)
        nw, nh = int(round(w * r)), int(round(h * r))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.size, self.size, 3), 114, np.uint8)
        top, left = (self.size - nh) // 2, (self.size - nw) // 2
        canvas[top:top + nh, left:left + nw] = resized
        return canvas, r, left, top

    def detect(self, bgr):
        """Return list of (x1, y1, x2, y2, score) in original image pixels."""
        img, r, dx, dy = self._letterbox(bgr)
        blob = cv2.dnn.blobFromImage(img, 1 / 255.0, swapRB=True)  # 1x3xSxS float32
        out = self.sess.run(None, {self.input_name: blob})[0][0]   # 84 x N
        scores = out[4 + PERSON_CLASS]
        keep = scores > self.conf
        if not np.any(keep):
            return []
        cx, cy, w, h = out[0][keep], out[1][keep], out[2][keep], out[3][keep]
        s = scores[keep]
        x1 = (cx - w / 2 - dx) / r
        y1 = (cy - h / 2 - dy) / r
        bw, bh = w / r, h / r
        rects = np.stack([x1, y1, bw, bh], 1).tolist()
        idx = cv2.dnn.NMSBoxes(rects, s.tolist(), self.conf, self.iou)
        H, W = bgr.shape[:2]
        dets = []
        for i in np.array(idx).flatten():
            x, y, ww, hh = rects[i]
            dets.append((max(0, int(x)), max(0, int(y)),
                         min(W - 1, int(x + ww)), min(H - 1, int(y + hh)), float(s[i])))
        return dets


# --------------------------------------------------------------------------- motion gate
class MotionGate:
    """Cheap frame-difference motion test on a tiny blurred grayscale thumbnail."""

    def __init__(self, ratio=0.01, pixel_thresh=18, alpha=0.05):
        self.ratio, self.pixel_thresh, self.alpha = ratio, pixel_thresh, alpha
        self.bg = None

    def __call__(self, bgr):
        g = cv2.cvtColor(cv2.resize(bgr, (80, 60), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        g = cv2.GaussianBlur(g, (5, 5), 0).astype(np.float32)
        if self.bg is None:
            self.bg = g
            return True
        diff = cv2.absdiff(g, self.bg)
        cv2.accumulateWeighted(g, self.bg, self.alpha)  # slow background update (lighting drift)
        changed = float(np.count_nonzero(diff > self.pixel_thresh)) / diff.size
        return changed > self.ratio


# --------------------------------------------------------------------------- dashboard (live view + gallery)
EVENT_RE = re.compile(r"^kisi_\d{8}_\d{6}\.jpg$")


class LiveView:
    """HTTP dashboard: / (page), /stream (MJPEG), /api/status (JSON), /events/<file> (snapshots)."""

    def __init__(self, port, save_dir, page_path, max_events=60):
        self.jpeg, self.clients = None, 0
        self.present, self.count = False, 0
        self.lock = threading.Lock()
        view = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, ctype, body, cache=False):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                try:
                    if path == "/":
                        with open(page_path, "rb") as f:
                            self._send(200, "text/html; charset=utf-8", f.read())
                    elif path == "/stream":
                        self._stream()
                    elif path == "/api/status":
                        files = sorted((f for f in os.listdir(save_dir) if EVENT_RE.match(f)), reverse=True)
                        with view.lock:
                            st = {"present": view.present, "count": view.count, "events": files[:max_events]}
                        self._send(200, "application/json", json.dumps(st).encode())
                    elif path.startswith("/events/") and EVENT_RE.match(path[8:]):
                        with open(os.path.join(save_dir, path[8:]), "rb") as f:
                            self._send(200, "image/jpeg", f.read(), cache=True)
                    else:
                        self.send_error(404)
                except FileNotFoundError:
                    self.send_error(404)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _stream(self):
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with view.lock:
                    view.clients += 1
                try:
                    last = None
                    while True:
                        with view.lock:
                            j = view.jpeg
                        if j is not None and j is not last:
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + j + b"\r\n")
                            last = j
                        time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    with view.lock:
                        view.clients -= 1

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.server = Server(("0.0.0.0", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def watching(self):
        with self.lock:
            return self.clients > 0

    def push(self, bgr):
        ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            with self.lock:
                self.jpeg = buf.tobytes()

    def set_status(self, present, count):
        with self.lock:
            self.present, self.count = present, count


# --------------------------------------------------------------------------- telegram
def load_env(path):
    env = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class Telegram:
    """Minimal Telegram Bot API client (stdlib only). Sends run in a background thread."""

    def __init__(self, token, chat_id, log):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat_id, self.log = chat_id, log

    def _post(self, method, fields, files=None, timeout=20):
        boundary = "----persondet" + uuid.uuid4().hex
        body = bytearray()
        for k, v in fields.items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
        for k, (fname, data, ctype) in (files or {}).items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fname}\"\r\n"
                     f"Content-Type: {ctype}\r\n\r\n").encode() + data + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(self.base + method, data=bytes(body),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())

    def send_photo(self, jpeg_bytes, caption, block=False):
        def job():
            for attempt in range(3):
                try:
                    self._post("sendPhoto", {"chat_id": self.chat_id, "caption": caption},
                               {"photo": ("kisi.jpg", jpeg_bytes, "image/jpeg")})
                    self.log.info("Telegram: resim gonderildi")
                    return True
                except Exception as e:  # network down, rate limit, ...
                    self.log.warning("Telegram gonderilemedi (%d/3): %s", attempt + 1, e)
                    time.sleep(5)
            return False
        if block:
            return job()
        threading.Thread(target=job, daemon=True).start()
        return None

    def get_updates(self):
        with urllib.request.urlopen(self.base + "getUpdates", timeout=20) as r:
            return json.loads(r.read().decode())


def telegram_from_env(env_path, log):
    env = load_env(env_path)
    token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not token:
        return None, env
    return Telegram(token, chat, log), env


# --------------------------------------------------------------------------- helpers
def draw(frame, dets, motion, ran):
    for x1, y1, x2, y2, s in dets:
        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
        cv2.putText(frame, f"insan {s:.2f}", (x1, max(12, y1 - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1, cv2.LINE_AA)
    tag = f"kisi={len(dets)} hareket={'E' if motion else 'H'} yolo={'E' if ran else 'H'}"
    cv2.putText(frame, tag, (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1, cv2.LINE_AA)
    return frame


def prune_events(save_dir, keep):
    """Delete the oldest detection snapshots beyond `keep` (SD card protection)."""
    files = sorted(f for f in os.listdir(save_dir) if EVENT_RE.match(f))
    for f in files[:max(0, len(files) - keep)]:
        try:
            os.remove(os.path.join(save_dir, f))
        except OSError:
            pass


def tune_camera(dev):
    """Best-effort UVC tuning: 50 Hz mains (TR) to stop flicker false-motion; keep fixed frame rate."""
    for ctrl in ("power_line_frequency=1", "exposure_dynamic_framerate=0"):
        subprocess.run(["v4l2-ctl", "-d", dev, "-c", ctrl],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def open_camera(dev, w, h, fps):
    tune_camera(dev)
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    cap.set(cv2.CAP_PROP_FPS, fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not cap.isOpened():
        raise SystemExit(f"Kamera acilamadi: {dev}")
    return cap


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Dusuk guclu insan algilama (YOLO11n + hareket kapisi)")
    ap.add_argument("--model", default=os.path.join(here, "models", "yolo11n.onnx"))
    ap.add_argument("--camera", default="/dev/video0")
    ap.add_argument("--width", type=int, default=320)
    ap.add_argument("--height", type=int, default=240)
    ap.add_argument("--fps", type=int, default=10,
                    help="kamera FPS (10/15/20/...). Bu Logitech 046d:0824 5 fps'te kare gondermiyor.")
    ap.add_argument("--conf", type=float, default=0.45)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--motion-ratio", type=float, default=0.01, help="degisen piksel orani esigi")
    ap.add_argument("--idle-check", type=float, default=5.0, help="hareket yokken bile YOLO kontrol araligi (s)")
    ap.add_argument("--track-fps", type=float, default=2.0, help="kisi varken en fazla YOLO/s")
    ap.add_argument("--leave-after", type=float, default=3.0, help="kisi bu kadar s gorulmezse 'ayrildi'")
    ap.add_argument("--save-dir", default=os.path.join(here, "events"))
    ap.add_argument("--http", type=int, default=0, help="panel (canli goruntu + fotograflar) portu (0=kapali)")
    ap.add_argument("--keep-events", type=int, default=500, help="saklanacak en fazla algilama fotografi")
    ap.add_argument("--bench", type=int, default=0, help="N cikarim yapip ortalama sureyi yaz ve cik")
    ap.add_argument("--env", default=os.path.join(here, ".env"), help="TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID dosyasi")
    ap.add_argument("--notify-cooldown", type=float, default=60.0,
                    help="iki Telegram bildirimi arasi en az sure (s)")
    ap.add_argument("--telegram-chatid", action="store_true", help="bota yazanlarin chat id'lerini listele ve cik")
    ap.add_argument("--telegram-test", action="store_true", help="kameradan bir kare alip Telegram'a gonder ve cik")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("persondet")
    os.makedirs(args.save_dir, exist_ok=True)

    tg, _ = telegram_from_env(args.env, log)
    if args.telegram_chatid:
        if not tg:
            raise SystemExit(f"{args.env} icinde TELEGRAM_BOT_TOKEN yok")
        res = tg.get_updates()
        chats = {u["message"]["chat"]["id"]: u["message"]["chat"] for u in res.get("result", []) if "message" in u}
        if not chats:
            print("Hic mesaj yok. Telegram'da botunuza /start yazip tekrar deneyin.")
        for cid, c in chats.items():
            print(f"TELEGRAM_CHAT_ID={cid}   ({c.get('type')}: {c.get('title') or c.get('first_name', '')})")
        return
    if tg and not tg.chat_id:
        log.warning("TELEGRAM_CHAT_ID yok, bildirim kapali (--telegram-chatid ile bulun)")
        tg = None
    if not tg:
        log.info("Telegram bildirimi kapali (%s ayarlanmamis)", args.env)

    det = YoloPersonDetector(args.model, args.threads, args.conf)
    cap = open_camera(args.camera, args.width, args.height, args.fps)
    ok, frame = cap.read()
    if not ok:
        raise SystemExit("Kameradan kare okunamadi")
    log.info("Kamera %dx%d, model girdi %d px, %d thread", frame.shape[1], frame.shape[0], det.size, args.threads)

    if args.telegram_test:
        if not tg:
            raise SystemExit("Telegram ayarli degil (.env: TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID)")
        for _ in range(5):  # let auto-exposure settle
            cap.read()
        ok, frame = cap.read()
        dets = det.detect(frame)
        ok, buf = cv2.imencode(".jpg", draw(frame.copy(), dets, True, True), [cv2.IMWRITE_JPEG_QUALITY, 85])
        sent = tg.send_photo(buf.tobytes(), f"Test mesaji ({socket.gethostname()}): karede {len(dets)} kisi",
                             block=True)
        raise SystemExit(0 if sent else 1)

    if args.bench:
        det.detect(frame)  # warm-up
        t0 = time.perf_counter()
        for _ in range(args.bench):
            ok, frame = cap.read()
            dets = det.detect(frame)
        ms = (time.perf_counter() - t0) / args.bench * 1000
        log.info("Bench: %d kare, ortalama %.1f ms/kare (kamera okuma dahil), son karede %d kisi",
                 args.bench, ms, len(dets))
        cv2.imwrite(os.path.join(args.save_dir, "bench.jpg"), draw(frame.copy(), dets, True, True))
        return

    view = LiveView(args.http, args.save_dir, os.path.join(here, "dashboard.html")) if args.http else None
    if view:
        log.info("Panel: http://localhost:%d/  (agdan: http://<pi-ip>:%d/)", args.http, args.http)

    gate = MotionGate(ratio=args.motion_ratio)
    last_infer, last_seen, present = 0.0, 0.0, False
    last_notify = -1e9
    dets = []
    n_frames = n_infer = 0
    infer_time = 0.0
    stat_t = time.monotonic()

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                log.warning("Kare okunamadi, kamera yeniden aciliyor")
                cap.release()
                time.sleep(1)
                cap = open_camera(args.camera, args.width, args.height, args.fps)
                continue
            n_frames += 1
            now = time.monotonic()
            motion = gate(frame)

            tracking = present and (now - last_infer) >= 1.0 / args.track_fps
            run = (motion and (now - last_infer) >= 1.0 / args.track_fps) or tracking \
                or (now - last_infer) >= args.idle_check
            if run:
                t0 = time.perf_counter()
                dets = det.detect(frame)
                infer_time += time.perf_counter() - t0
                n_infer += 1
                last_infer = now
                if dets:
                    last_seen = now
                    if not present:
                        present = True
                        best = max(d[4] for d in dets)
                        stamp = dt.datetime.now()
                        fn = os.path.join(args.save_dir, stamp.strftime("kisi_%Y%m%d_%H%M%S.jpg"))
                        annotated = draw(frame.copy(), dets, motion, True)
                        cv2.imwrite(fn, annotated)
                        log.info("KISI ALGILANDI: %d kisi (en iyi skor %.2f) -> %s", len(dets), best, fn)
                        prune_events(args.save_dir, args.keep_events)
                        if tg and now - last_notify >= args.notify_cooldown:
                            last_notify = now
                            ok_j, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 85])
                            if ok_j:
                                tg.send_photo(buf.tobytes(),
                                              f"Insan algilandi: {len(dets)} kisi (skor {best:.2f})\n"
                                              f"{stamp:%d.%m.%Y %H:%M:%S} - {socket.gethostname()}")

            if present and now - last_seen > args.leave_after:
                present = False
                dets = []
                log.info("Kisi ayrildi")

            if view:
                view.set_status(present, len(dets) if present else 0)
            if view and view.watching():
                view.push(draw(frame.copy(), dets if present else [], motion, run))

            if now - stat_t >= 60:
                avg = infer_time / n_infer * 1000 if n_infer else 0
                log.info("Son 60 s: %d kare, %d YOLO (%.0f%%), ort. %.0f ms/YOLO",
                         n_frames, n_infer, 100 * n_infer / max(1, n_frames), avg)
                n_frames = n_infer = 0
                infer_time = 0.0
                stat_t = now
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()


if __name__ == "__main__":
    main()
