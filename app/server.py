"""Switchback MVP server: serves the map UI + candidates, and builds a ride route.

Stdlib only, with one deliberate exception: `pywebpush` for RideTribe's departure-reminder push
notifications. Web Push's payload encryption and VAPID JWT signing (RFC 8291/8292) are the kind of
security-critical crypto worth not hand-rolling; everything else here stays dependency-free.

Route = start -> [chosen segment, drawn from its own OSM geometry] -> GraphHopper connector -> next segment ... -> end.
Only the connectors come from the routing engine, so the chosen roads' geometry is preserved exactly in the GPX.

  python app/server.py            # http://0.0.0.0:8940 ; GraphHopper at $SWITCHBACK_GH (default http://localhost:8989)
"""
import base64
import json
import math
import os
import re
import ssl
import sys
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
GH = os.environ.get("SWITCHBACK_GH", "http://localhost:8989")
PORT = int(os.environ.get("SWITCHBACK_PORT", "8940"))
CANDIDATES_PATH = Path(os.environ.get("SWITCHBACK_CANDIDATES", HERE / "data" / "candidates.json"))
# Set both to serve HTTPS directly (self-signed is fine; browsers only require https/localhost to allow
# navigator.geolocation at all -- which page, CA, or trust state doesn't matter to that specific gate).
TLS_CERT = os.environ.get("SWITCHBACK_TLS_CERT")
TLS_KEY = os.environ.get("SWITCHBACK_TLS_KEY")
try:
    with CANDIDATES_PATH.open() as candidates_file:
        DATA = json.load(candidates_file)
except FileNotFoundError:
    raise SystemExit(
        f"Switchback candidates file not found: {CANDIDATES_PATH}. "
        "Set SWITCHBACK_CANDIDATES to an existing candidates JSON file."
    ) from None
sys.path.insert(0, str(HERE.parent / "src"))
from store import ROAD_ID_BASE, ApiError, Store, check_password            # noqa: E402

AUTH_ON = os.environ.get("SWITCHBACK_AUTH", "on").lower() != "off"      # off = single-user mode (desktop / localhost), everyone is the owner
DATA_DIR = Path(os.environ.get("SWITCHBACK_DATA", HERE.parent / "data_private"))
RIDETRIBE_LANDING_HOST = os.environ.get("RIDETRIBE_LANDING_HOST", "").strip().lower()
SECURE_COOKIES = os.environ.get("SWITCHBACK_SECURE_COOKIES") == "1"
LEGACY_ROADS = DATA_DIR / "custom_roads.json"                           # pre-accounts hand-added roads, imported once into the first admin
STORE = Store(DATA_DIR / "switchback.db")
BY_ID = {c["id"]: c for c in DATA["candidates"]}


def import_legacy_roads(uid):
    try:
        old = json.load(open(LEGACY_ROADS))
    except Exception:
        return 0
    n = 0
    for c in old:
        for k in ("id", "manual", "shared", "mine", "added_by", "added_on", "where"):
            c.pop(k, None)
        STORE.add_road(uid, c.get("name", "My road"), c, True); n += 1
    LEGACY_ROADS.rename(LEGACY_ROADS.with_suffix(".imported"))
    return n


def owner_user():
    """Single-user mode: one admin account, created on demand, never needs a password."""
    u = STORE.one("SELECT * FROM users ORDER BY id LIMIT 1")
    if not u:
        import secrets
        uid = STORE.create_user("owner", secrets.token_urlsafe(24), "admin"); import_legacy_roads(uid); u = STORE.user(uid)
    return u


def cand_for(cid, user):
    """A base candidate, or a hand-added road the user is allowed to see."""
    if cid < ROAD_ID_BASE:
        return BY_ID[cid]
    for c in STORE.roads_for(user["id"]):
        if c["id"] == cid:
            return c
    raise ApiError(404, "That road is not available.")
ROADS = json.load(open(HERE / "data" / "roads.json")) if (HERE / "data" / "roads.json").exists() else {}
_GRAPHS = {}


def road_graph(fam):
    if fam not in _GRAPHS:
        adj, loc = {}, {}
        for w in ROADS.get(fam, []):
            for n, c in zip(w["n"], w["c"]):
                loc[n] = c
            for a, b, ca, cb in zip(w["n"], w["n"][1:], w["c"], w["c"][1:]):
                d = hav_m(ca, cb)
                adj.setdefault(a, []).append((b, d)); adj.setdefault(b, []).append((a, d))
        _GRAPHS[fam] = (adj, loc)
    return _GRAPHS[fam]


def along_road(fam, a, b, max_m=250000.0, snap_m=300.0):
    """Path (coords, metres) from a to b following only the road family's own ways, or None."""
    import heapq
    adj, loc = road_graph(fam)
    if not loc:
        return None
    near = lambda p: min(loc, key=lambda n: hav_m(loc[n], p))
    na, nb = near(a), near(b)
    if hav_m(loc[na], a) > snap_m or hav_m(loc[nb], b) > snap_m:
        return None
    dist, prev, pq = {na: 0.0}, {}, [(0.0, na)]
    while pq:
        d, n = heapq.heappop(pq)
        if n == nb:
            path = [n]
            while n in prev:
                n = prev[n]; path.append(n)
            return [loc[i] for i in path[::-1]], d
        if d > dist.get(n, 1e18) or d > max_m:
            continue
        for m, w in adj.get(n, ()):
            if d + w < dist.get(m, 1e18):
                dist[m] = d + w; prev[m] = n; heapq.heappush(pq, (d + w, m))
    return None


def hav_m(a, b):
    p1, p2 = math.radians(a[1]), math.radians(b[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[0] - a[0]) / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(h))


def gh_route(a, b, profile="car", instructions=False):
    """instructions=True also asks GraphHopper for its own turn-by-turn maneuvers (text, distance, sign, the
    point-index range each one covers) -- used only where RideTribe actually shows them (nav steps), not every
    caller, since computing them costs GraphHopper a little extra work for no benefit elsewhere."""
    body = json.dumps({"profile": profile, "points": [a, b], "points_encoded": False, "instructions": instructions}).encode()
    req = urllib.request.Request(GH + "/route", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            p = json.load(r)["paths"][0]
    except urllib.error.HTTPError as e:
        msg = json.load(e).get("message", str(e)) if e.fp else str(e)
        raise RuntimeError(msg)
    except Exception as e:
        raise RuntimeError(f"GraphHopper unreachable at {GH}: {e}")
    return p["points"]["coordinates"], p["distance"], p["time"] / 1000, (p.get("instructions") if instructions else None)


def _auto_reverse(cur, line, prof):
    """Pick whichever end of a candidate road's own line is actually closer to `cur` by real routing distance
    along the road network -- not straight-line distance -- so a ride enters from the near end instead of
    GraphHopper routing the rider past the road and back to reach the stored start point. Only used when the
    caller leaves a segment's "reverse" unset (RideTribe's road list); the main road-builder always sets it
    explicitly and is unaffected."""
    if hav_m(cur, line[0]) <= 30 or hav_m(cur, line[-1]) <= 30:
        return hav_m(cur, line[-1]) < hav_m(cur, line[0])
    try:
        _, d_fwd, _, _ = gh_route(cur, line[0], prof)
        _, d_rev, _, _ = gh_route(cur, line[-1], prof)
        return d_rev < d_fwd
    except Exception:
        return False   # routing failed; fall back to the road's stored orientation rather than erroring the whole build


def custom_candidate(name, line):
    """Measure a hand-drawn stretch with the same geometry code as the scan; speed/interruptions/traffic stay unknown."""
    from switchback import rank
    km = sum(hav_m(a, b) for a, b in zip(line, line[1:])) / 1000
    m = {"length_km": round(km, 2), "deg_per_km": 0, "turns_per_km_45": 0, "radius_p50": 0, "frac_straight": 1, "corners_30_per_km": 0,
         "longest_corner_chain": 0, "hard_per_km": 0, "hard_events": {}, "pub_junctions_per_km": 0, "pub_junctions": 0, "crossings": 0,
         "longest_clear_m": round(km * 1000), "speed_median_mph": None, "speed_known_share": 0, "speed_mph_range": None, "aadt": None, "aadt_coverage": 0}
    try:
        import numpy as np
        from switchback.discover import corner_chains
        from switchback.geometry import Params, analyze, features
        lon = np.array([p[0] for p in line]); lat = np.array([p[1] for p in line]); P = Params()
        ser, corners, straights, _w, _r = analyze(lon, lat, P, window_sizes=(1000,), stride=500)
        v = ser.s[ser.valid]; f = features(ser, corners, straights, float(v.min()), float(v.max()), P)
        num = lambda x, d=0: d if x != x else x
        m.update(deg_per_km=round(num(f["deg_per_km"])), turns_per_km_45=round(num(f["turns_per_km_45"]), 1), radius_p50=round(num(f["radius_p50"])),
                 frac_straight=round(num(f["frac_straight"], 1), 2), **corner_chains(lon, lat))
    except Exception as e:
        print("custom road metrics unavailable:", e)
    comps = rank.components(m); comps["flow"] = rank.UNKNOWN          # interruptions were not measured
    return {"family": name, "name": name, "ref": "", "highway": "manual", "state": "", "where": "", "surface": "unknown",
            "note": "", "manual": True, "metrics": m, "components": {k: round(v, 3) for k, v in comps.items()},
            "score": round(rank.score(comps, DATA["weights"]), 3), "line": [[round(a, 5), round(b, 5)] for a, b in line],
            "ext_end": None, "ext_start": None, "events": {"hard": []}}


_TRACE_CACHE = {}


def trace_leg(a, b):
    key = (round(a[0], 5), round(a[1], 5), round(b[0], 5), round(b[1], 5))      # adding a point only needs the new leg routed
    if key not in _TRACE_CACHE:
        if len(_TRACE_CACHE) > 500:
            _TRACE_CACHE.clear()
        co, d, _t, _ = gh_route(a, b, "car"); _TRACE_CACHE[key] = ([c[:2] for c in co], d)
    return _TRACE_CACHE[key]


def trace(points):
    """Follow the roads between the clicked points (plain car routing) and return the joined line."""
    line, km = [], 0.0
    for a, b in zip(points, points[1:]):
        co, d = trace_leg(a, b)
        line += co[1:] if line else co; km += d / 1000
    return line, km


def build(req, user):
    prof = "motorcycle" if req.get("connectors") == "twisty" else "car"
    start, loop = req["start"], bool(req.get("loop", True))
    end = req.get("end") or (start if loop else None)
    pts, parts, legs = [], [], []     # parts: [{kind, label, i0, i1}] index ranges into pts

    def add(kind, label, coords, dist, secs=None, idx=-1, ext=False):
        coords = [list(c[:2]) for c in coords]
        if pts and coords and hav_m(pts[-1], coords[0]) < 1.0:
            coords = coords[1:]
        i0 = len(pts); pts.extend(coords)
        parts.append({"kind": kind, "label": label, "idx": idx, "ext": ext, "secs": secs or 0, "i0": i0, "i1": len(pts) - 1, "km": round(dist / 1000, 2), "min": None if secs is None else round(secs / 60)})

    cur, prev_c = start, None
    for n, s in enumerate(req["segments"]):
        c = cand_for(s["id"], user)
        forced = s.get("reverse")
        if forced is None:
            reverse = _auto_reverse(cur, c["line"], prof)
            if s.get("flip"):   # rider's override: use the other end than auto-pick would have chosen
                reverse = not reverse
        else:
            reverse = bool(forced)
        line = c["line"][::-1] if reverse else c["line"]
        mps = (c["metrics"].get("speed_median_mph") or 35) * 0.44704 * 0.85   # tagged limit (35 mph if untagged) x 0.85
        joined = None
        if prev_c and req.get("same_road", True) and prev_c.get("family") == c.get("family") and hav_m(cur, line[0]) > 30:
            joined = along_road(c["family"], cur, line[0])      # ride the road itself between the two pieces
        if joined:
            add("along", f"along {c['name']}", joined[0], joined[1], secs=joined[1] / mps, idx=n)
        elif hav_m(cur, line[0]) > 30:
            co, d, t, _ = gh_route(cur, line[0], prof)
            add("connector", f"to {c['name']}", co, d, t, idx=n)
        d = sum(hav_m(a, b) for a, b in zip(line, line[1:]))
        add("segment", f"{c['name']} {c['ref']}".strip(), line, d, secs=d / mps, idx=n)
        cur = line[-1]
        e = (c.get("ext_start") if reverse else c.get("ext_end")) if s.get("ext") else None
        if e:       # continue along the same road (e.g. round the loop at the end of a dead-end road)
            xl = [cur] + e["line"]
            xd = sum(hav_m(a, b) for a, b in zip(xl, xl[1:]))
            add("segment", f"{c['name']} (continued)", xl, xd, secs=xd / mps, idx=n, ext=True)
            cur = xl[-1]
        prev_c = c
    if end and hav_m(cur, end) > 30:
        co, d, t, _ = gh_route(cur, end, prof)
        add("connector", "to finish", co, d, t)
    return {"points": pts, "parts": parts, "minutes": round(sum(p["secs"] for p in parts) / 60), "km": round(sum(p["km"] for p in parts), 1),
            "connector_km": round(sum(p["km"] for p in parts if p["kind"] == "connector"), 1),
            "along_km": round(sum(p["km"] for p in parts if p["kind"] == "along"), 1),
            "segment_km": round(sum(p["km"] for p in parts if p["kind"] == "segment"), 1)}


def gpx(route, name):
    o = ['<?xml version="1.0" encoding="UTF-8"?>',
         '<gpx version="1.1" creator="switchback" xmlns="http://www.topografix.com/GPX/1/1">',
         f"<metadata><name>{escape(name)}</name></metadata>"]
    pts = route["points"]
    o.append(f'<wpt lat="{pts[0][1]:.6f}" lon="{pts[0][0]:.6f}"><name>Start</name></wpt>')
    for p in route["parts"]:
        if p["kind"] == "segment" and not p.get("ext"):
            a = pts[p["i0"]]
            o.append(f'<wpt lat="{a[1]:.6f}" lon="{a[0]:.6f}"><name>{escape(p["label"])}</name><desc>{p["km"]} km chosen road</desc></wpt>')
    o.append(f"<trk><name>{escape(name)}</name>")
    # An out-and-back ride retraces its own outbound stretch; splitting into two <trkseg>s at that boundary (instead
    # of one continuous one) keeps the overlap visually distinguishable in GPX viewers that color segments separately.
    back_i0 = next((p["i0"] for p in route["parts"] if p.get("leg") == "back"), None)
    bounds = [0, back_i0, len(pts)] if back_i0 is not None else [0, len(pts)]
    for lo, hi in zip(bounds, bounds[1:]):
        o.append("<trkseg>")
        o += [f'<trkpt lat="{p[1]:.6f}" lon="{p[0]:.6f}"/>' for p in pts[lo:hi]]
        o.append("</trkseg>")
    o.append("</trk></gpx>")
    return "\n".join(o)


def ok_json(h, out, code=200, cookie=None):
    b = json.dumps(out, separators=(",", ":")).encode()
    h.send_response(code); h.send_header("Content-Type", "application/json"); h.send_header("Content-Length", str(len(b)))
    if cookie:
        h.send_header("Set-Cookie", cookie)
    h.end_headers(); h.wfile.write(b)


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(HERE), **k)

    def log_message(self, fmt, *args):      # keep tokens in invite/reset URLs out of the log
        super().log_message(fmt, *[re.sub(r"(invite|reset)=[^&\s]+", r"\1=***", x) if isinstance(x, str) else x for x in args])

    def end_headers(self):          # never let the browser reuse a stale page or data after a rebuild
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    # ---- identity
    def token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sb_session":
                return v
        return None

    def user(self):
        return STORE.user_for_session(self.token()) if AUTH_ON else owner_user()

    def need(self, admin=False):
        u = self.user()
        if not u:
            raise ApiError(401, "Please sign in.")
        if admin and u["role"] != "admin":
            raise ApiError(403, "Admins only.")
        return u

    def cookie(self, token, clear=False):
        secure = SECURE_COOKIES or self.headers.get("X-Forwarded-Proto") == "https"
        return f"sb_session={'' if clear else token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={0 if clear else 30 * 86400}{'; Secure' if secure else ''}"

    def ip(self):
        return self.client_address[0]

    # ---- routes
    def do_GET(self):
        path = self.path.split("?")[0]
        try:
            if path == "/api/state":
                u = self.user()
                st = STORE.settings()
                return ok_json(self, {"auth": AUTH_ON, "setup": AUTH_ON and STORE.user_count() == 0, "user": STORE.public_user(u) if u else None,
                                      "settings": {"server_name": st["server_name"], "share_roads_default": st["share_roads_default"] == "1"}})
            if path == "/api/candidates":
                u = self.need()
                return ok_json(self, {**DATA, "candidates": DATA["candidates"] + STORE.roads_for(u["id"])})
            if path == "/api/users":
                self.need(admin=True)
                return ok_json(self, {"users": [STORE.public_user(x, False) for x in STORE.users()],
                                      "invites": [dict(r) for r in STORE.pending_invites()], "roads": [dict(r) for r in STORE.all_roads_admin()]})
            if path.startswith("/api/invite/"):
                r = STORE.peek_token(path.rsplit("/", 1)[1], "invite")
                return ok_json(self, {"role": r["role"]})
            if path.startswith("/api/rt/") or path == "/static/ridetribe.html":
                if not RIDETRIBE:
                    return self.send_error(404)
            if path.startswith("/api/rt/"):
                from urllib.parse import parse_qs, urlsplit
                qs = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
                preview = re.fullmatch(r"/api/rt/rides/(\d+)/preview", path)
                if preview:
                    u = self.need()
                    return ok_json(self, RT.open_ride_preview(u["id"], int(preview.group(1))))
                if path.endswith("/gpx"):                                   # /api/rt/rides/<id>/gpx?personal=1
                    u = self.need()
                    try:
                        rid = int(path.split("/")[4])
                    except (ValueError, IndexError):
                        raise ApiError(400, "Bad request.")
                    b = RT.ride_gpx(u["id"], rid, qs.get("personal") == "1", qs.get("retrace") == "1").encode()
                    self.send_response(200); self.send_header("Content-Type", "application/gpx+xml")
                    self.send_header("Content-Disposition", 'attachment; filename="ridetribe-ride.gpx"')
                    self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
                if path.startswith("/api/rt/riders/") and path.endswith("/avatar"):   # /api/rt/riders/<id>/avatar
                    u = self.need()
                    try:
                        uid2 = int(path.split("/")[4])
                    except (ValueError, IndexError):
                        raise ApiError(400, "Bad request.")
                    b = RT.avatar_bytes(u["id"], uid2)
                    self.send_response(200); self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "private, max-age=86400")
                    self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
                try:
                    return ok_json(self, rt_get(self, path, qs))
                except (ValueError, KeyError, TypeError, IndexError, OverflowError):
                    raise ApiError(400, "Bad request.")
            if path.startswith("/api/reset/"):
                r = STORE.peek_token(path.rsplit("/", 1)[1], "reset")
                return ok_json(self, {"username": STORE.user(r["user_id"])["username"]})
        except ApiError as e:
            return ok_json(self, {"error": e.msg}, e.status)
        except Exception as e:
            # Mirrors do_POST's catch-all: an uncaught exception here used to crash the connection mid-response,
            # which browsers report as a bare "NetworkError" with no indication of what actually went wrong.
            return ok_json(self, {"error": str(e)}, 400)
        if path in ("/", ""):
            host = self.headers.get("Host", "").partition(":")[0].lower()
            location = "/static/index.html"
            if RIDETRIBE and RIDETRIBE_LANDING_HOST and host == RIDETRIBE_LANDING_HOST:
                location = "/static/ridetribe.html"
                _, separator, query = self.path.partition("?")
                location += separator + query
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()
            return
        if not path.startswith("/static/"):         # only the web UI is public; data and code are not
            return self.send_error(404)
        return super().do_GET()

    def do_DELETE(self):
        parts = self.path.split("/")
        if (not RIDETRIBE or len(parts) != 8 or parts[:4] != ["", "api", "rt", "rides"]
                or parts[5:7] != ["equipment", "items"]):
            return self.send_error(404)
        try:
            if self.headers.get("X-Requested-With") != "switchback":
                raise ApiError(403, "Bad request origin.")
            u = self.need()
            return ok_json(self, RT.remove_item(u["id"], int(parts[4]), int(parts[7])))
        except (ValueError, OverflowError):
            return ok_json(self, {"error": "Bad request."}, 400)
        except ApiError as e:
            return ok_json(self, {"error": e.msg}, e.status)

    def do_POST(self):
        try:
            if self.path.startswith("/api/rt/") and not RIDETRIBE:
                raise ApiError(404, "Not found.")
            if self.headers.get("X-Requested-With") != "switchback":      # cross-site forms cannot set this header
                raise ApiError(403, "Bad request origin.")
            n = int(self.headers.get("Content-Length", 0))
            if n > 2_000_000:
                raise ApiError(413, "Request too large.")
            req = json.loads(self.rfile.read(n) or b"{}")
            p = self.path
            if p == "/api/setup":
                if not AUTH_ON or STORE.user_count():
                    raise ApiError(409, "Setup is already done.")
                if not STORE.check_setup_code(req.get("code")):
                    raise ApiError(403, "Wrong setup code. Look for it in the server log.")
                uid = STORE.create_user(req.get("username", ""), req.get("password", ""), "admin")
                import_legacy_roads(uid); STORE.x("DELETE FROM settings WHERE k='setup_code'")
                return ok_json(self, {"ok": True}, cookie=self.cookie(STORE.new_session(uid)))
            if p == "/api/login":
                try:
                    u = STORE.login(req.get("username", ""), req.get("password", ""), self.ip())
                except ApiError:
                    if os.environ.get("SWITCHBACK_DEBUG_LOGIN") == "1":      # temporary: log only the SHAPE of a failed password, never its content
                        pw = str(req.get("password", "")); print(f"login debug: user={req.get('username', '')!r} pw_len={len(pw)} non_ascii={sum(ord(c) > 127 for c in pw)} "
                                                                f"edge_space={pw != pw.strip()} ip={self.ip()} ua={(self.headers.get('User-Agent') or '')[:60]!r}", flush=True)
                    raise
                return ok_json(self, {"ok": True}, cookie=self.cookie(STORE.new_session(u["id"])))
            if p == "/api/logout":
                STORE.drop_session(self.token()); return ok_json(self, {"ok": True}, cookie=self.cookie("", clear=True))
            if p == "/api/accept":
                t = STORE.peek_token(req.get("token"), "invite")
                uid = STORE.create_user(req.get("username", ""), req.get("password", ""), t["role"] or "rider"); STORE.use_token(req["token"])
                if RIDETRIBE and (t["note"] or "").startswith("buddy:") and t["note"][6:].isdigit() and STORE.user(int(t["note"][6:])):
                    RT.request_buddy(int(t["note"][6:]), uid); RT.accept_buddy(uid, int(t["note"][6:]))      # accepted a rider's invitation
                return ok_json(self, {"ok": True}, cookie=self.cookie(STORE.new_session(uid)))
            if p == "/api/reset":
                t = STORE.peek_token(req.get("token"), "reset")
                STORE.set_password(t["user_id"], req.get("password", "")); STORE.use_token(req["token"])
                return ok_json(self, {"ok": True}, cookie=self.cookie(STORE.new_session(t["user_id"])))
            if p == "/api/rt/signup":
                if not (AUTH_ON and OPEN_SIGNUP):
                    raise ApiError(403, "Sign-up is by invitation on this server.")
                uid = STORE.create_user(req.get("username", ""), req.get("password", ""), "rider")
                return ok_json(self, {"ok": True}, cookie=self.cookie(STORE.new_session(uid)))
            u = self.need()
            if p.startswith("/api/rt/"):
                return ok_json(self, rt_post(self, p, req, u))
            if p == "/api/password":
                full = STORE.user(u["id"])
                if not AUTH_ON or not check_password(req.get("old", ""), full["pw"]):
                    raise ApiError(403, "Current password is wrong.")
                STORE.set_password(u["id"], req.get("new", "")); return ok_json(self, {"ok": True}, cookie=self.cookie(STORE.new_session(u["id"])))
            if p == "/api/prefs":
                STORE.set_prefs(u["id"], req.get("prefs") or {}); return ok_json(self, {"ok": True})
            if p == "/api/route":
                return ok_json(self, build(req, u))
            if p == "/api/gpx":
                b = gpx(req["route"], req.get("name") or "Switchback ride").encode()
                self.send_response(200); self.send_header("Content-Type", "application/gpx+xml")
                self.send_header("Content-Disposition", 'attachment; filename="switchback-ride.gpx"')
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
            if p == "/api/custom/preview":
                line, km = trace(req["points"]); return ok_json(self, {"line": line, "km": round(km, 2)})
            if p == "/api/custom":
                line = req.get("line") or trace(req["points"])[0]
                name = str(req.get("name", "")).strip()[:60] or "My road"
                shared = bool(req["shared"]) if "shared" in req else STORE.setting("share_roads_default") == "1"
                return ok_json(self, {"id": STORE.add_road(u["id"], name, custom_candidate(name, line), shared)})
            if p == "/api/custom/delete":
                STORE.delete_road(req["id"], u); return ok_json(self, {"ok": True})
            if p == "/api/custom/share":
                STORE.set_road_shared(req["id"], u, bool(req.get("shared"))); return ok_json(self, {"ok": True})
            # ---- admin
            self.need(admin=True)
            if p == "/api/invite":
                t, exp = STORE.create_token("invite", u["id"], role=req.get("role", "rider"), note=req.get("note", ""))
                return ok_json(self, {"token": t, "expires": exp})
            if p == "/api/users/create":
                uid = STORE.create_user(req.get("username", ""), req.get("password", ""), req.get("role", "rider")); return ok_json(self, {"id": uid})
            if p == "/api/users/password":
                STORE.set_password(req["id"], req.get("password", "")); return ok_json(self, {"ok": True})
            if p == "/api/users/reset-link":
                t, exp = STORE.create_token("reset", u["id"], user_id=req["id"]); return ok_json(self, {"token": t, "expires": exp})
            if p == "/api/users/role":
                STORE.set_role(req["id"], req.get("role")); return ok_json(self, {"ok": True})
            if p == "/api/users/disable":
                STORE.set_disabled(req["id"], bool(req.get("disabled"))); return ok_json(self, {"ok": True})
            if p == "/api/users/delete":
                STORE.delete_user(req["id"]); return ok_json(self, {"ok": True})
            if p == "/api/settings":
                for k, v in (req.get("settings") or {}).items():
                    STORE.set_setting(k, "1" if v is True else "0" if v is False else v)
                return ok_json(self, {"ok": True})
            return self.send_error(404)
        except ApiError as e:
            ok_json(self, {"error": e.msg}, e.status)
        except Exception as e:
            ok_json(self, {"error": str(e)}, 400)


# RideTribe is OFF unless RIDETRIBE_ENABLED=1: when off, no rt_* tables are created and every RideTribe route and page is 404,
# so merging this code changes nothing for an existing Switchback install.
RIDETRIBE = os.environ.get("RIDETRIBE_ENABLED") == "1"
OPEN_SIGNUP = RIDETRIBE and os.environ.get("RIDETRIBE_OPEN_SIGNUP") == "1"         # self-service accounts; separate opt-in
RIDER_INVITES = RIDETRIBE and os.environ.get("RIDETRIBE_RIDER_INVITES") == "1"     # riders (not only admins) may mint invites; separate opt-in
RT = None
VAPID_PUBLIC_KEY = None
if RIDETRIBE:
    from ridetribe import Tribe, PushSubscriptionGone  # noqa: E402
    from py_vapid import Vapid  # noqa: E402
    from pywebpush import WebPushException, webpush  # noqa: E402
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

    # Auto-generated on first run, same spirit as the admin setup code: nothing to configure to get departure
    # reminders working. The keypair only has to be consistent with itself (it signs this server's own push
    # requests and is handed to browsers as the public half); it isn't a secret that has to match anything
    # external, so generating one locally and never rotating it is fine.
    VAPID_KEY_PATH = DATA_DIR / "vapid_private.pem"
    VAPID_CONTACT = os.environ.get("SWITCHBACK_VAPID_CONTACT", "mailto:admin@switchback.invalid")
    if not VAPID_KEY_PATH.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _v = Vapid(); _v.generate_keys(); _v.save_key(str(VAPID_KEY_PATH))
    _vapid = Vapid.from_file(str(VAPID_KEY_PATH))
    VAPID_PUBLIC_KEY = base64.urlsafe_b64encode(
        _vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)).rstrip(b"=").decode()

    def send_push(subscription, payload):
        try:
            webpush(subscription_info=subscription, data=json.dumps(payload),
                    vapid_private_key=str(VAPID_KEY_PATH), vapid_claims={"sub": VAPID_CONTACT})
        except WebPushException as e:
            if e.status_code in (404, 410):          # the push service itself confirms this subscription is dead
                raise PushSubscriptionGone(str(e)) from e
            raise

    from ridetribe import COVERAGE
    coverage = f"Ranked roads loaded for: {DATA['coverage']}." if DATA.get("states_ingested") else COVERAGE
    RT = Tribe(STORE, lambda req, user: build(req, user), lambda a, b, prof="car", instructions=False: gh_route(a, b, prof, instructions), lambda route, name: gpx(route, name),
               lambda uid=None: DATA["candidates"] + (STORE.roads_for(uid) if uid else []), send_push=send_push, coverage=coverage)
    from ridetribe_voice import RideVoice
    VOICE = RideVoice(RT, auth_enabled=AUTH_ON)


# Shared equipment routes contributed by Codex.
def rt_get(h, path, qs):
    u = h.need()
    parts = path.split("/")[3:]                                         # /api/rt/<...>
    if parts == ["talk"]:
        return VOICE.list_rooms(u["id"])
    if parts == ["me"]:
        return RT.profile_view(u["id"], u["id"])
    if len(parts) == 2 and parts[0] == "riders":
        return RT.profile_view(u["id"], int(parts[1]))
    if parts == ["discover"]:
        return {"riders": RT.discover(u["id"], qs.get("q", ""), qs.get("style"), qs.get("category"))}
    if parts == ["buddies"]:
        return {"buddies": RT.buddies(u["id"])}
    if parts == ["rides"]:
        return {"rides": RT.my_rides(u["id"])}
    if parts == ["rides", "open"]:
        return {"rides": RT.open_rides(u["id"])}
    if len(parts) == 2 and parts[0] == "rides":
        # ?route=0: skip route/forecast computation (editing only needs the saved fields, and this keeps the
        # edit form reachable even for a ride whose route currently fails to compute, e.g. a waypoint GraphHopper
        # can't route to -- otherwise there'd be no way to load the form and fix it).
        return RT.ride_view(u["id"], int(parts[1]), with_route=qs.get("route") != "0")
    if len(parts) == 3 and parts[0] == "rides" and parts[2] == "live":
        return RT.live_riders(u["id"], int(parts[1]))
    if len(parts) == 3 and parts[0] == "rides" and parts[2] == "equipment":
        return RT.equipment_view(u["id"], int(parts[1]))
    if len(parts) == 3 and parts[0] == "rides" and parts[2] == "requests":
        return {"requests": RT.join_requests(u["id"], int(parts[1]))}
    if len(parts) == 3 and parts[0] == "rides" and parts[2] == "waypoint-suggestions":
        return {"suggestions": RT.waypoint_suggestions(u["id"], int(parts[1]))}
    if parts == ["roads"]:
        return RT.suggest_roads([qs.get("lon"), qs.get("lat")], qs.get("max_km", 60))
    if parts == ["meta"]:
        from ridetribe import BIKE_CATEGORIES, GENDERS, GUIDELINE_PRESETS, ITEM_KINDS, RIDE_TYPES, STYLES
        return {"styles": STYLES, "bike_categories": BIKE_CATEGORIES, "ride_types": RIDE_TYPES, "genders": GENDERS,
                "coverage": RT.coverage, "open_signup": OPEN_SIGNUP, "item_kinds": ITEM_KINDS, "guideline_presets": GUIDELINE_PRESETS,
                "vapid_public_key": VAPID_PUBLIC_KEY}
    raise ApiError(404, "Not found.")


def rt_post(h, p, req, u):
    me = u["id"]
    parts = p.split("/")[3:]
    if len(parts) == 3 and parts[0] == "rides" and parts[2] == "live":
        return RT.update_live_fix(me, int(parts[1]), req)
    if p == "/api/rt/talk":
        return VOICE.join(me, req.get("ride"))
    if p == "/api/rt/report":
        from ridetribe_feedback import send_report
        return send_report(me, req, h.headers.get("User-Agent", ""))
    if p == "/api/rt/profile":
        return RT.set_profile(me, req)
    if p == "/api/rt/push/subscribe":
        return RT.push_subscribe(me, req.get("subscription"))
    if p == "/api/rt/push/unsubscribe":
        return RT.push_unsubscribe(me, req.get("endpoint"))
    if p == "/api/rt/avatar":
        return RT.set_avatar(me, req.get("image"))
    if p == "/api/rt/avatar/delete":
        return RT.clear_avatar(me)
    if p == "/api/rt/bikes":
        return RT.add_bike(me, req)
    if p == "/api/rt/bikes/delete":
        RT.delete_bike(me, int(req["id"])); return {"ok": True}
    if p == "/api/rt/buddy/request":
        return RT.request_buddy(me, int(req["id"]))
    if p == "/api/rt/buddy/accept":
        return RT.accept_buddy(me, int(req["id"]))
    if p == "/api/rt/buddy/remove":
        return RT.remove_buddy(me, int(req["id"]))
    if p == "/api/rt/block":
        return RT.block(me, int(req["id"]))
    if p == "/api/rt/unblock":
        return RT.unblock(me, int(req["id"]))
    if p == "/api/rt/grant":
        return RT.set_grant(me, int(req["id"]), req.get("field"), bool(req.get("on")))
    if p == "/api/rt/invite-link":
        if not RIDER_INVITES and u["role"] != "admin":
            raise ApiError(403, "Invites are admin-only on this server.")
        email = req.get("email")
        if email is not None:
            from email.errors import HeaderParseError
            from email.headerregistry import Address
            if not isinstance(email, str) or len(email) > 254 or not email.isascii():
                raise ApiError(400, "Enter a valid email address.")
            email = email.strip()
            try:
                address = Address(addr_spec=email)
                if not address.username or "." not in address.domain or address.addr_spec != email:
                    raise ValueError()
            except (ValueError, IndexError, HeaderParseError):
                raise ApiError(400, "Enter a valid email address.") from None
        note = f"buddy:{me}"
        with STORE.lock:
            if email and STORE.one(
                "SELECT COUNT(*) AS n FROM tokens WHERE kind='invite' AND created_by=? AND note=? AND created>?",
                me, note, int(time.time()) - 86400,
            )["n"] >= 10:
                raise ApiError(429, "Too many invites today. Create a link or try emailing again tomorrow.")
            token, expires = STORE.create_token("invite", me, role="rider", note=note)
        result = {"token": token, "expires": expires}
        if RIDETRIBE_LANDING_HOST:
            result["url"] = f"https://{RIDETRIBE_LANDING_HOST}/static/ridetribe.html?invite={token}"
        if email:
            result["emailed"] = False
            if "url" in result:
                from email.message import EmailMessage
                from ridetribe_mail import send_mail
                message = EmailMessage()
                message["Subject"] = "You're invited to RideTribe"
                message["To"] = email
                inviter = RT.profile_view(me, me)["display_name"]
                message.set_content(
                    f"{inviter} invited you to join RideTribe and connect as riding buddies.\n\n"
                    f"Accept your invitation: {result['url']}\n\n"
                    "This link expires in 7 days and can be used once. "
                    "If you weren't expecting an invitation, you can ignore this email."
                )
                try:
                    send_mail(message, sender=os.environ.get("RIDETRIBE_INVITE_FROM"))
                    result["emailed"] = True
                except ApiError:
                    pass  # The link is still usable if the relay could not send the message.
        return result
    if p == "/api/rt/rides":
        return RT.create_ride(me, req)
    if p == "/api/rt/rides/update":
        return RT.update_ride(me, int(req["ride"]), req)
    if p == "/api/rt/rides/delete":
        RT.delete_ride(me, int(req["ride"]), req.get("confirm_title")); return {"ok": True}
    if p == "/api/rt/rides/invite":
        return RT.invite(me, int(req["ride"]), int(req["id"]))
    if p == "/api/rt/rides/rsvp":
        return RT.rsvp(me, int(req["ride"]), req.get("rsvp"))
    if p == "/api/rt/rides/catchup":
        return RT.catchup(me, int(req["ride"]), req.get("point"))
    if p == "/api/rt/rides/join":
        return RT.request_join(me, int(req["ride"]))
    if p == "/api/rt/rides/requests/approve":
        return RT.approve_request(me, int(req["ride"]), int(req["id"]))
    if p == "/api/rt/rides/requests/decline":
        RT.decline_request(me, int(req["ride"]), int(req["id"])); return {"ok": True}
    if p == "/api/rt/rides/waypoints/suggest":
        return RT.suggest_waypoint(me, int(req["ride"]), req.get("point"), req.get("label"))
    if p == "/api/rt/rides/waypoints/approve":
        return RT.approve_waypoint_suggestion(me, int(req["ride"]), int(req["id"]))
    if p == "/api/rt/rides/waypoints/decline":
        RT.decline_waypoint_suggestion(me, int(req["ride"]), int(req["id"])); return {"ok": True}
    if p == "/api/rt/rides/guidelines":
        return RT.add_guideline(me, int(req["ride"]), req.get("text", ""))
    if p == "/api/rt/rides/guidelines/delete":
        RT.remove_guideline(me, int(req["ride"]), int(req["id"])); return {"ok": True}
    parts = p.split("/")[3:]
    if len(parts) >= 4 and parts[0] == "rides" and parts[2:4] == ["equipment", "items"]:
        rid = int(parts[1])
        if len(parts) == 4:
            return RT.add_item(me, rid, req.get("kind"), req.get("label", ""), req.get("qty_needed", 1),
                               req.get("critical", False), req.get("compat", ""))
        if len(parts) == 6:
            item_id, action = int(parts[4]), parts[5]
            if action == "offer":
                return RT.offer(me, rid, item_id, req.get("qty", 1))
            if action == "assign":
                return RT.assign(me, rid, item_id, req.get("user_id"))
            if action == "respond":
                return RT.respond(me, rid, item_id, req.get("state"))
    raise ApiError(404, "Not found.")


def cli():
    """python app/server.py reset-password USER  -> sets a random password (for a locked-out admin)."""
    if len(sys.argv) >= 3 and sys.argv[1] == "reset-password":
        import secrets
        u = STORE.one("SELECT * FROM users WHERE username=?", sys.argv[2])
        if not u:
            sys.exit(f"No user named {sys.argv[2]}")
        pw = secrets.token_urlsafe(12); STORE.set_password(u["id"], pw)
        print(f"New password for {u['username']}: {pw}"); return True
    return False


def _departure_notify_loop():
    """Runs for the life of the process, in its own daemon thread. 60s is coarse enough not to hammer
    GraphHopper (each ride+rider's travel time is computed once and cached, not on every tick -- see
    Tribe.check_departure_notifications) and fine enough that "time to go" never arrives more than a minute late."""
    import time as _time
    while True:
        _time.sleep(60)
        try:
            RT.prune_live_fixes()
            RT.check_departure_notifications()
        except Exception as e:
            print(f"departure-notify loop error: {e}", flush=True)


if __name__ == "__main__":
    if cli():
        sys.exit(0)
    if AUTH_ON and STORE.user_count() == 0:
        print(f"\n  FIRST RUN: open the app and create the admin account.\n  Setup code: {STORE.setup_code()}\n")
    elif not AUTH_ON:
        owner_user()
    if RIDETRIBE:
        import threading
        threading.Thread(target=_departure_notify_loop, daemon=True).start()
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    scheme = "http"
    if TLS_CERT and TLS_KEY:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    print(f"Switchback on {scheme}://0.0.0.0:{PORT}  (GraphHopper: {GH}, {len(BY_ID)} candidates, accounts {'on' if AUTH_ON else 'off'})", flush=True)
    httpd.serve_forever()
