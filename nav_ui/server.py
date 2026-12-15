#!/usr/bin/env python3
"""A->B mission UI for a Pixhawk (ArduCopter) on the Pi's UART.

One process owns the serial port. A reader thread keeps live telemetry;
HTTP endpoints let the browser plan B, upload a takeoff->B->land/RTL
mission and read it back. Arming and starting the flight stay with the
pilot on the RC transmitter: nothing here arms or changes flight mode.
"""
import os
os.environ.setdefault("MAVLINK20", "1")

import collections, json, math, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pymavlink import mavutil

DEV = os.environ.get("NAV_DEV", "/dev/serial0")
BAUD = int(os.environ.get("NAV_BAUD", "921600"))
PORT = int(os.environ.get("NAV_PORT", "8090"))
MAX_DIST_KM = float(os.environ.get("NAV_MAX_DIST_KM", "5"))
ALT_MIN, ALT_MAX = 5.0, 120.0
SPD_MIN, SPD_MAX = 1.0, 15.0
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
M = mavutil.mavlink
FRAME_REL = M.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT


def haversine(lat1, lon1, lat2, lon2):
    R = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    d = 2 * R * math.asin(math.sqrt(a))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return d, (math.degrees(math.atan2(y, x)) + 360) % 360


class Link:
    def __init__(self):
        self.lock = threading.Lock()
        self.m = None
        self.log = collections.deque(maxlen=40)
        self.st = dict(connected=False, mode=None, armed=False, vtype=None,
                       fix=0, sats=0, hdop=None, lat=None, lon=None, rel_alt=None,
                       hdg=None, gs=None, volt=None, batt=None, home=None,
                       wp_seq=None, ekf_flags=None)
        self.last_hb = self.last_att = self.last_req = self.last_send_hb = 0.0
        self.verified = None  # last read-back mission

    def note(self, text):
        self.log.appendleft([time.strftime("%H:%M:%S"), text])

    def tgt(self):
        return (self.m.target_system or 1), (self.m.target_component or 1)

    def request_streams(self):
        ts, tc = self.tgt()
        self.m.mav.request_data_stream_send(ts, tc, M.MAV_DATA_STREAM_ALL, 10, 1)
        self.m.mav.command_long_send(ts, tc, M.MAV_CMD_REQUEST_MESSAGE, 0,
                                     M.MAVLINK_MSG_ID_HOME_POSITION, 0, 0, 0, 0, 0, 0)

    def handle(self, msg):
        t = msg.get_type()
        s = self.st
        if t == "HEARTBEAT":
            if msg.get_srcComponent() != 1 or msg.type == M.MAV_TYPE_GCS:
                return
            if not s["connected"]:
                self.note("Pixhawk bağlandı")
            self.last_hb = time.time()
            s.update(connected=True, mode=mavutil.mode_string_v10(msg),
                     armed=bool(msg.base_mode & M.MAV_MODE_FLAG_SAFETY_ARMED), vtype=msg.type)
        elif t == "GPS_RAW_INT":
            s.update(fix=msg.fix_type, sats=msg.satellites_visible,
                     hdop=None if msg.eph == 65535 else msg.eph / 100)
        elif t == "GLOBAL_POSITION_INT":
            ok = msg.lat != 0 or msg.lon != 0
            s.update(lat=msg.lat / 1e7 if ok else None, lon=msg.lon / 1e7 if ok else None,
                     rel_alt=msg.relative_alt / 1000,
                     hdg=None if msg.hdg == 65535 else msg.hdg / 100)
        elif t == "VFR_HUD":
            s["gs"] = msg.groundspeed
        elif t == "SYS_STATUS":
            s.update(volt=msg.voltage_battery / 1000,
                     batt=None if msg.battery_remaining < 0 else msg.battery_remaining)
        elif t == "ATTITUDE":
            self.last_att = time.time()
        elif t == "HOME_POSITION":
            s["home"] = [msg.latitude / 1e7, msg.longitude / 1e7]
        elif t == "MISSION_CURRENT":
            s["wp_seq"] = msg.seq
        elif t == "EKF_STATUS_REPORT":
            s["ekf_flags"] = msg.flags
        elif t == "STATUSTEXT":
            self.note("FC: " + msg.text)

    def run(self):
        while True:
            try:
                if self.m is None:
                    self.m = mavutil.mavlink_connection(DEV, baud=BAUD, source_system=255,
                                                        source_component=190)
                with self.lock:
                    msg = self.m.recv_match(blocking=True, timeout=0.2)
                if msg:
                    self.handle(msg)
                now = time.time()
                if now - self.last_send_hb > 1:
                    self.m.mav.heartbeat_send(M.MAV_TYPE_GCS, M.MAV_AUTOPILOT_INVALID, 0, 0, 0)
                    self.last_send_hb = now
                if self.st["connected"] and now - self.last_hb > 3:
                    self.st["connected"] = False
                    self.note("Pixhawk bağlantısı koptu")
                if self.last_hb and now - self.last_att > 3 and now - self.last_req > 3:
                    self.request_streams()
                    self.last_req = now
            except Exception as e:
                self.note(f"Seri hata: {e}")
                self.st["connected"] = False
                try:
                    self.m.close()
                except Exception:
                    pass
                self.m = None
                time.sleep(2)

    # ---- mission protocol (caller holds no lock; we take it) ----
    def _wait(self, types, timeout):
        end = time.time() + timeout
        while time.time() < end:
            msg = self.m.recv_match(blocking=True, timeout=0.3)
            if not msg:
                continue
            if msg.get_type() in types:
                return msg
            self.handle(msg)
        return None

    def upload(self, items):
        with self.lock:
            ts, tc = self.tgt()
            for attempt in range(3):
                self.m.mav.mission_count_send(ts, tc, len(items), 0)
                sent = set()
                while True:
                    msg = self._wait({"MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"}, 3)
                    if msg is None:
                        break  # retry
                    if msg.get_type() == "MISSION_ACK":
                        if msg.type == M.MAV_MISSION_ACCEPTED and len(sent) == len(items):
                            return
                        if msg.type == M.MAV_MISSION_ACCEPTED:
                            continue  # stale ack from an earlier transaction
                        name = M.enums["MAV_MISSION_RESULT"][msg.type].name
                        raise RuntimeError(f"Pixhawk görevi reddetti: {name}")
                    seq = msg.seq
                    if seq >= len(items):
                        continue
                    it = items[seq]
                    self.m.mav.mission_item_int_send(ts, tc, seq, it["frame"], it["cmd"], 0, 1,
                                                     *it["p"], it["x"], it["y"], it["z"], 0)
                    sent.add(seq)
            raise RuntimeError("Görev yükleme zaman aşımı (3 deneme)")

    def readback(self):
        with self.lock:
            ts, tc = self.tgt()
            self.m.mav.mission_request_list_send(ts, tc, 0)
            c = self._wait({"MISSION_COUNT"}, 3)
            if c is None:
                raise RuntimeError("Görev sayısı okunamadı")
            out = []
            for i in range(c.count):
                for _ in range(3):
                    self.m.mav.mission_request_int_send(ts, tc, i, 0)
                    it = self._wait({"MISSION_ITEM_INT"}, 2)
                    if it is not None and it.seq == i:
                        break
                else:
                    raise RuntimeError(f"Görev öğesi {i} okunamadı")
                out.append(dict(seq=i, cmd=it.command, frame=it.frame,
                                p=[it.param1, it.param2, it.param3, it.param4],
                                x=it.x, y=it.y, z=it.z))
            self.m.mav.mission_ack_send(ts, tc, M.MAV_MISSION_ACCEPTED, 0)
            return out


LINK = Link()
CMD_NAMES = {M.MAV_CMD_NAV_WAYPOINT: "WAYPOINT", M.MAV_CMD_NAV_TAKEOFF: "TAKEOFF",
             M.MAV_CMD_DO_CHANGE_SPEED: "CHANGE_SPEED", M.MAV_CMD_NAV_LAND: "LAND",
             M.MAV_CMD_NAV_RETURN_TO_LAUNCH: "RTL"}


def build_mission(alat, alon, blat, blon, alt, speed, end):
    ai, bi = (int(round(alat * 1e7)), int(round(alon * 1e7))), (int(round(blat * 1e7)), int(round(blon * 1e7)))
    z4 = (0, 0, 0, 0)
    items = [
        dict(frame=M.MAV_FRAME_GLOBAL, cmd=M.MAV_CMD_NAV_WAYPOINT, p=z4, x=ai[0], y=ai[1], z=0),  # home slot
        dict(frame=FRAME_REL, cmd=M.MAV_CMD_NAV_TAKEOFF, p=z4, x=ai[0], y=ai[1], z=alt),
        dict(frame=FRAME_REL, cmd=M.MAV_CMD_DO_CHANGE_SPEED, p=(1, speed, -1, 0), x=0, y=0, z=0),
        dict(frame=FRAME_REL, cmd=M.MAV_CMD_NAV_WAYPOINT, p=z4, x=bi[0], y=bi[1], z=alt),
    ]
    if end == "rtl":
        items.append(dict(frame=FRAME_REL, cmd=M.MAV_CMD_NAV_RETURN_TO_LAUNCH, p=z4, x=0, y=0, z=0))
    else:
        items.append(dict(frame=FRAME_REL, cmd=M.MAV_CMD_NAV_LAND, p=z4, x=bi[0], y=bi[1], z=0))
    return items


def same(a, b):
    if a["cmd"] != b["cmd"]:
        return False
    if a["cmd"] == M.MAV_CMD_DO_CHANGE_SPEED:
        return abs(a["p"][1] - b["p"][1]) < 0.01
    if a["cmd"] == M.MAV_CMD_NAV_RETURN_TO_LAUNCH:
        return True
    if a["cmd"] == M.MAV_CMD_NAV_TAKEOFF:
        return abs(a["z"] - b["z"]) < 0.1
    return abs(a["x"] - b["x"]) <= 1 and abs(a["y"] - b["y"]) <= 1 and abs(a["z"] - b["z"]) < 0.1


def checks():
    s = LINK.st
    return [
        ["Pixhawk bağlı", s["connected"]],
        ["Motorlar disarm", s["connected"] and not s["armed"]],
        ["GPS 3D fix", s["fix"] >= 3],
        ["Uydu ≥ 8", s["sats"] >= 8],
        ["Konum (A) mevcut", s["lat"] is not None],
    ]


def do_upload(req):
    try:
        blat, blon = float(req["lat"]), float(req["lon"])
        alt, speed = float(req.get("alt", 20)), float(req.get("speed", 5))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Geçersiz koordinat/yükseklik/hız")
    end = "rtl" if req.get("end") == "rtl" else "land"
    if not (-90 <= blat <= 90 and -180 <= blon <= 180):
        raise ValueError("Koordinat aralık dışı")
    if not (ALT_MIN <= alt <= ALT_MAX):
        raise ValueError(f"Yükseklik {ALT_MIN:.0f}–{ALT_MAX:.0f} m olmalı")
    if not (SPD_MIN <= speed <= SPD_MAX):
        raise ValueError(f"Hız {SPD_MIN:.0f}–{SPD_MAX:.0f} m/s olmalı")
    failed = [n for n, ok in checks() if not ok]
    if failed:
        raise ValueError("Ön kontrol başarısız: " + ", ".join(failed))
    alat, alon = LINK.st["lat"], LINK.st["lon"]
    dist, brg = haversine(alat, alon, blat, blon)
    if dist > MAX_DIST_KM * 1000:
        raise ValueError(f"Mesafe {dist/1000:.2f} km, sınır {MAX_DIST_KM:.1f} km")
    if not req.get("confirm"):
        raise ValueError("Onay verilmedi")
    items = build_mission(alat, alon, blat, blon, alt, speed, end)
    LINK.upload(items)
    back = LINK.readback()
    ok = len(back) == len(items) and all(same(a, b) for a, b in zip(items[1:], back[1:]))
    LINK.verified = dict(ok=ok, items=[dict(it, name=CMD_NAMES.get(it["cmd"], str(it["cmd"])),
                                            lat=it["x"] / 1e7, lon=it["y"] / 1e7) for it in back],
                         dist=dist, brg=brg, alt=alt, speed=speed, end=end, t=time.strftime("%H:%M:%S"))
    LINK.note(f"Görev yüklendi: {dist:.0f} m, {brg:.0f}°, {alt:.0f} m, {end.upper()} — doğrulama {'TAMAM' if ok else 'UYUŞMAZLIK'}")
    if not ok:
        raise RuntimeError("Geri okunan görev gönderilenle uyuşmuyor")
    return LINK.verified


def do_readback():
    back = LINK.readback()
    LINK.verified = dict(ok=None, items=[dict(it, name=CMD_NAMES.get(it["cmd"], str(it["cmd"])),
                                              lat=it["x"] / 1e7, lon=it["y"] / 1e7) for it in back],
                         t=time.strftime("%H:%M:%S"))
    return LINK.verified


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/state":
            return self.send(200, dict(st=LINK.st, checks=checks(), log=list(LINK.log),
                                       mission=LINK.verified, max_km=MAX_DIST_KM,
                                       limits=dict(alt=[ALT_MIN, ALT_MAX], spd=[SPD_MIN, SPD_MAX])))
        if self.path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        self.send(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/upload":
                return self.send(200, do_upload(req))
            if self.path == "/api/readback":
                return self.send(200, do_readback())
            self.send(404, {"error": "not found"})
        except Exception as e:
            LINK.note(f"Hata: {e}")
            self.send(400, {"error": str(e)})


if __name__ == "__main__":
    threading.Thread(target=LINK.run, daemon=True).start()
    print(f"nav_ui on :{PORT}  ({DEV} @ {BAUD})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
