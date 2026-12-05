"""RideTribe: group ride orchestration on top of Switchback accounts, roads and routing.

Author: Claude (Claude Code on AI2). Spec: smaniktahla/design-specs issue #23 (Motorcycle Group Ride Orchestration / RideTribe).
Contributors: Codex (shared equipment).

Privacy model (enforced here, on every read and export, never only in the UI):
  * Profiles are public to signed-in users only if discoverable: display name, username, ride styles, distance range and
    motorcycle CATEGORIES. Never locations. Exact make/model and home are private by default.
  * Buddies are mutual (request + accept). Being a buddy grants nothing by itself.
  * Grants are directional and per field: owner -> grantee for "home" or "bike_models". Only accepted buddies can hold
    grants; removing or blocking a buddy revokes both directions.
  * A ride is visible to its organizer and invited riders only. Every viewer gets the same group itinerary
    (meetup, stops, chosen roads, destination). Personal approach/return legs are computed for the viewer only, from the
    viewer's own home, and never include anyone else's home. GPX export follows the same rule.
  * Deliberate, narrow exception: every attendee who has RSVP'd "yes" and has a home set shows a `travel_minutes`
    figure (their own home-to-meetup travel time) to every OTHER rider on the ride -- requested by the organizer
    specifically so a group can see who has a long commute. Only the derived minutes leave the server; the home
    location itself is never included for anyone but the viewer, same as everywhere else in this file.
  * Blocking hides each user from the other everywhere (404, not 403, so existence is not confirmed).
"""
import base64
import io
import json
import math
import time
from datetime import datetime

from PIL import Image

from store import ApiError
from switchback import weather

STYLES = ["twisties", "touring", "scenic", "adventure", "social"]          # proposed taxonomy, extensible
BIKE_CATEGORIES = ["sport", "cruiser", "adv", "dirt", "touring", "sport-touring", "naked", "dual-sport", "other"]
RIDE_TYPES = {   # honest capabilities: only twisties uses Switchback's ranked road data; the rest route point-to-point
    "twisties": {"label": "Twisties", "roads": True, "connectors": "twisty"},
    "standard": {"label": "Point to point", "roads": False, "connectors": "fast"},
    "touring": {"label": "Long-distance / touring", "roads": False, "connectors": "fast", "note": "Routed point to point; no touring-specific data yet."},
    "scenic": {"label": "Relaxed scenic", "roads": False, "connectors": "fast", "note": "No scenic data yet; routed point to point."},
    "adventure": {"label": "Adventure / off-road", "roads": False, "connectors": "fast", "note": "No off-road data; routed on paved roads only."},
}
GRANT_FIELDS = ("home", "bike_models", "gender")
MAX_YEARS_RIDING = 80
EARLIEST_RIDING_YEAR = 1900
GENDERS = ("male", "female", "non-binary", "prefer not to say")
AVATAR_MAX_DECODED_BYTES = 1_000_000   # client resizes before upload; this is just a backstop, kept well under
                                        # do_POST's 2MB request-body cap once base64-encoded (~4/3 larger) plus JSON overhead
AVATAR_DIM = 512
RSVP = ("invited", "yes", "maybe", "no")
ITEM_KINDS = ("inflator", "tire_repair", "first_aid", "tools", "jump_starter", "snacks", "water", "charging", "custom")
CARRIER_STATES = ("offered", "assigned", "confirmed", "declined", "unavailable")
COVERAGE = "Twisty-road discovery covers selected VA/MD/WV roads within about 110 miles of Washington, DC. Not nationwide."
GUIDELINE_PRESETS = (   # suggestions, not instructions; organizer picks what actually applies to a given ride
    "Ride staggered for better following distance and sightlines.",
    "Experienced riders with comms take point and tail, keeping an eye on less experienced riders.",
    "Signal upcoming turns and exits early, especially for anyone without comms.",
    "Pass back hand signals for hazards — police, debris, animals, anything unexpected in the road.",
)
MAX_GUIDELINES = 20
MAX_GUIDELINE_LEN = 140
VISIBILITIES = ("private", "open")
MAX_RIDE_SLOTS = 200
MAX_STOPS = 16   # pairs take two slots each, so this is a bit higher than the old plain-waypoint cap of 10
DEFAULT_DEPARTURE_BUFFER_MIN = 10   # "leave your own travel time, plus this much to spare" -- a rider's own default, editable
MIN_DEPARTURE_BUFFER_MIN, MAX_DEPARTURE_BUFFER_MIN = 0, 180
DEPARTURE_NOTIFY_LOOKAHEAD_SECS = 24 * 3600   # how far into the future the scheduler bothers looking for rides at all
LIVE_FIX_TTL = 90
LIVE_FIX_INTERVAL = 8
LIVE_ETA_INTERVAL = 60
MAX_SUGGESTIONS = 20
MAX_SUGGESTION_LABEL = 60


def _pt(v, what):
    """Validate a [lon, lat] point."""
    try:
        lon, lat = float(v[0]), float(v[1])
    except Exception:
        raise ApiError(400, f"{what} must be [lon, lat].")
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ApiError(400, f"{what} is out of range.")
    return [round(lon, 6), round(lat, 6)]


def _normalize_roads(raw):
    """A chosen road is {"id", "flip"}: flip asks build() to use the road's other end as the entry point than
    its own auto-pick (nearest end by real routing distance) would choose. Also accepts a plain list of ids --
    both a simpler client payload and the shape every ride stored before this existed -- defaulting flip=False."""
    out = []
    for x in (raw or []):
        out.append({"id": int(x["id"]), "flip": bool(x.get("flip"))} if isinstance(x, dict) else {"id": int(x), "flip": False})
    return out[:12]


def _validate_stop(s, what, road_ids):
    """A plain waypoint is {point, label}. A twisty road dropped in as a waypoint pair instead carries
    road_id/road_end ("start" or "end"), and its point must be that exact candidate's own stored endpoint --
    never an arbitrary dragged point -- so the preserved geometry always matches what's actually drawn."""
    road_id = s.get("road_id")
    if road_id is None:
        return {"point": _pt(s.get("point"), what), "label": str(s.get("label", what))[:60]}
    road_id = int(road_id)
    road_end = s.get("road_end")
    if road_end not in ("start", "end"):
        raise ApiError(400, f"{what}: road_end must be 'start' or 'end'.")
    if road_id not in road_ids:
        raise ApiError(400, "Unknown road.")
    return {"point": _pt(s.get("point"), what), "label": str(s.get("label", what))[:60], "road_id": road_id, "road_end": road_end}


def _validate_road_pairs(stops):
    """Every road_id must appear exactly twice, adjacent to each other, once as "start" and once as "end" --
    the two pins of one locked pair. The frontend never lets them separate; this guards a direct API call."""
    i = 0
    while i < len(stops):
        rid = stops[i].get("road_id")
        if rid is None:
            i += 1
            continue
        if i + 1 >= len(stops) or stops[i + 1].get("road_id") != rid:
            raise ApiError(400, "A twisty-road waypoint pair must stay adjacent.")
        if {stops[i]["road_end"], stops[i + 1]["road_end"]} != {"start", "end"}:
            raise ApiError(400, "A twisty-road waypoint pair needs one start and one end.")
        i += 2


def _reverse_stop_blocks(stops):
    """For an out-and-back return leg: the same stops, visited in the opposite order, each twisty-road pair also
    ridden in the opposite direction. A pair stays a unit (its own two entries swap places, which is what flips
    its direction -- the routing code only ever looks at the FIRST entry of a pair to decide which end to enter
    from); a plain waypoint just moves."""
    blocks, i = [], 0
    while i < len(stops):
        if stops[i].get("road_id") is not None:
            blocks.append([stops[i + 1], stops[i]])
            i += 2
        else:
            blocks.append([stops[i]])
            i += 1
    out = []
    for block in reversed(blocks):
        out.extend(block)
    return out


def _hav_km(a, b):
    la1, la2 = math.radians(a[1]), math.radians(b[1]); dl = math.radians(b[0] - a[0]); dp = la2 - la1
    h = math.sin(dp / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _nav_instructions(co, raw):
    """Normalize GraphHopper's own turn-by-turn maneuvers (real streets, real turns) into the shape the Ride
    tab wants: each one carries its own short stretch of the route's coordinates, so the client never has to
    re-derive point ranges from a separate interval index. `raw` is None when the caller didn't ask for them.

    Every leg here (the approach, each connector, the return) is its own independent GraphHopper call, and
    GraphHopper always appends a zero-distance "Arrive at destination" (sign 4) to the end of each one -- not
    just the whole ride's actual end. Concatenated across several legs that reads as having "arrived" several
    times over, so it's dropped here rather than shown as a real step; the next leg's own first maneuver (or,
    for the last leg, simply running out of steps) already says the same thing without the noise."""
    if not raw:
        return []
    return [{"text": i["text"], "km": round(i["distance"] / 1000, 3), "sign": i["sign"],
             "points": [c[:2] for c in co[i["interval"][0]:i["interval"][1] + 1]]} for i in raw if i["sign"] != 4]


def _parse_depart_at(s):
    """ISO 8601 -> UNIX epoch seconds (UTC). Naive timestamps are treated as UTC, not local time."""
    if s is None:
        return None
    if not isinstance(s, str) or len(s) > 40:
        raise ApiError(400, "Departure time must be an ISO 8601 timestamp.")
    try:
        import datetime
        s2 = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.datetime.fromisoformat(s2)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except Exception:
        raise ApiError(400, "Departure time must be an ISO 8601 timestamp, e.g. 2026-12-10T09:00:00Z.")


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _route_forecast_points(route, depart_at_epoch):
    """One (label, point, eta_epoch) per leg of `route` (its own departure time), plus the final point,
    using the "secs" each leg already carries from routing. No sample is invented for a leg with no timing."""
    if depart_at_epoch is None:
        return []
    out, cum = [], 0.0
    parts = route.get("parts") or []
    pts = route.get("points") or []
    for part in parts:
        if part.get("i0") is None or part["i0"] >= len(pts):
            continue
        out.append((part.get("label", part.get("kind", "leg")), pts[part["i0"]], depart_at_epoch + cum))
        cum += part.get("secs") or 0
    if pts:
        out.append(("end", pts[-1], depart_at_epoch + cum))
    return out


def _sample_forecasts(points):
    """points: [(label, [lon, lat], eta_epoch)] -> forecast samples, one call per point, no interpolation across legs."""
    out = []
    for label, pt, eta in points:
        f = weather.forecast(pt[1], pt[0], eta)
        out.append({"label": label, "point": pt, "eta": _iso(eta), **f})
    return out


class PushSubscriptionGone(Exception):
    """Raised by the injected `send_push` callable when the push service itself confirms (HTTP 404/410) that a
    subscription is dead -- distinct from a transient failure, so the caller deletes it rather than retrying."""


class Tribe:
    def __init__(self, store, build, gh_route, gpx, candidates, send_push=None, coverage=COVERAGE):
        self.live_fixes = {}
        self.coverage = coverage
        self.s, self.build, self.gh_route, self.gpx, self.cands, self.send_push = store, build, gh_route, gpx, candidates, send_push
        store.db.executescript("""
            CREATE TABLE IF NOT EXISTS rt_profiles(user_id INTEGER PRIMARY KEY, display_name TEXT NOT NULL DEFAULT '',
                discoverable INTEGER NOT NULL DEFAULT 1, styles TEXT NOT NULL DEFAULT '[]', dist_min_km INTEGER, dist_max_km INTEGER,
                home TEXT, updated INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS rt_bikes(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, category TEXT NOT NULL,
                make_model TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS rt_buddies(lo INTEGER NOT NULL, hi INTEGER NOT NULL, status TEXT NOT NULL, requested_by INTEGER NOT NULL,
                created INTEGER NOT NULL, PRIMARY KEY(lo, hi));
            CREATE TABLE IF NOT EXISTS rt_blocks(blocker INTEGER NOT NULL, blocked INTEGER NOT NULL, PRIMARY KEY(blocker, blocked));
            CREATE TABLE IF NOT EXISTS rt_grants(owner INTEGER NOT NULL, grantee INTEGER NOT NULL, field TEXT NOT NULL, created INTEGER NOT NULL,
                PRIMARY KEY(owner, grantee, field));
            CREATE TABLE IF NOT EXISTS rt_rides(id INTEGER PRIMARY KEY AUTOINCREMENT, organizer INTEGER NOT NULL, title TEXT NOT NULL,
                ride_type TEXT NOT NULL, ride_date TEXT NOT NULL DEFAULT '', meetup TEXT NOT NULL, stops TEXT NOT NULL DEFAULT '[]',
                roads TEXT NOT NULL DEFAULT '[]', destination TEXT, created INTEGER NOT NULL, out_and_back INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS rt_attendees(ride_id INTEGER NOT NULL, user_id INTEGER NOT NULL, rsvp TEXT NOT NULL, updated INTEGER NOT NULL,
                PRIMARY KEY(ride_id, user_id));
            CREATE TABLE IF NOT EXISTS rt_ride_items(id INTEGER PRIMARY KEY AUTOINCREMENT, ride_id INTEGER NOT NULL,
                kind TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', qty_needed INTEGER NOT NULL DEFAULT 1,
                critical INTEGER NOT NULL DEFAULT 0, compat TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS rt_ride_items_ride ON rt_ride_items(ride_id);
            CREATE TABLE IF NOT EXISTS rt_item_carriers(item_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                state TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 1, updated INTEGER NOT NULL, PRIMARY KEY(item_id, user_id));
            CREATE TABLE IF NOT EXISTS rt_ride_guidelines(id INTEGER PRIMARY KEY AUTOINCREMENT, ride_id INTEGER NOT NULL,
                text TEXT NOT NULL, created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS rt_ride_guidelines_ride ON rt_ride_guidelines(ride_id);
            CREATE TABLE IF NOT EXISTS rt_ride_requests(ride_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                created INTEGER NOT NULL, PRIMARY KEY(ride_id, user_id));
            CREATE TABLE IF NOT EXISTS rt_waypoint_suggestions(id INTEGER PRIMARY KEY AUTOINCREMENT, ride_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL, point TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS rt_waypoint_suggestions_ride ON rt_waypoint_suggestions(ride_id);
            CREATE TABLE IF NOT EXISTS rt_push_subscriptions(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                endpoint TEXT NOT NULL UNIQUE, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS rt_push_subscriptions_user ON rt_push_subscriptions(user_id);
            -- One row per (ride, rider) who'll get a "time to go" push: notify_at is computed once (their own
            -- home-to-meetup travel time plus their own buffer, back from the ride's departure time) and cached,
            -- not recomputed every scheduler tick; sent_at stays NULL until the moment actually arrives and the
            -- push goes out, so a rider is never notified twice for the same ride.
            CREATE TABLE IF NOT EXISTS rt_departure_notify(ride_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                notify_at INTEGER NOT NULL, sent_at INTEGER, PRIMARY KEY(ride_id, user_id));

            CREATE TRIGGER IF NOT EXISTS rt_item_removed AFTER DELETE ON rt_ride_items BEGIN
                DELETE FROM rt_item_carriers WHERE item_id=OLD.id;
            END;
            CREATE TRIGGER IF NOT EXISTS rt_attendee_left AFTER DELETE ON rt_attendees BEGIN
                DELETE FROM rt_item_carriers WHERE user_id=OLD.user_id
                    AND item_id IN (SELECT id FROM rt_ride_items WHERE ride_id=OLD.ride_id);
            END;
            CREATE TRIGGER IF NOT EXISTS rt_attendee_declined AFTER UPDATE OF rsvp ON rt_attendees
            WHEN NEW.rsvp='no' BEGIN
                DELETE FROM rt_item_carriers WHERE user_id=NEW.user_id
                    AND item_id IN (SELECT id FROM rt_ride_items WHERE ride_id=NEW.ride_id);
            END;
        """)
        # Migration for installs created before weather/depart_at (weather-intelligence.md): add the column if missing.
        if "depart_at" not in {r["name"] for r in store.db.execute("PRAGMA table_info(rt_rides)")}:
            store.db.execute("ALTER TABLE rt_rides ADD COLUMN depart_at TEXT")
        if "ride_guidelines" not in {r["name"] for r in store.db.execute("PRAGMA table_info(rt_profiles)")}:
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN ride_guidelines TEXT NOT NULL DEFAULT '[]'")
        rt_rides_cols = {r["name"] for r in store.db.execute("PRAGMA table_info(rt_rides)")}
        if "description" not in rt_rides_cols:
            store.db.execute("ALTER TABLE rt_rides ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        if "visibility" not in rt_rides_cols:
            store.db.execute("ALTER TABLE rt_rides ADD COLUMN visibility TEXT NOT NULL DEFAULT 'private'")
        if "max_riders" not in rt_rides_cols:
            store.db.execute("ALTER TABLE rt_rides ADD COLUMN max_riders INTEGER")
        if "require_approval" not in rt_rides_cols:
            store.db.execute("ALTER TABLE rt_rides ADD COLUMN require_approval INTEGER NOT NULL DEFAULT 0")
        if "out_and_back" not in rt_rides_cols:
            store.db.execute("ALTER TABLE rt_rides ADD COLUMN out_and_back INTEGER NOT NULL DEFAULT 0")
        rt_profiles_cols = {r["name"] for r in store.db.execute("PRAGMA table_info(rt_profiles)")}
        if "years_riding" not in rt_profiles_cols:
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN years_riding INTEGER")
        if "riding_start_year" not in rt_profiles_cols:
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN riding_start_year INTEGER")
        if "show_years_riding" not in rt_profiles_cols:
            # NULL preserves the visibility of older profiles with an entered years-riding value.
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN show_years_riding INTEGER")
        if "gender" not in rt_profiles_cols:
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN gender TEXT NOT NULL DEFAULT ''")
        if "avatar" not in rt_profiles_cols:
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN avatar BLOB")
        if "avatar_updated" not in rt_profiles_cols:
            store.db.execute("ALTER TABLE rt_profiles ADD COLUMN avatar_updated INTEGER")
        if "departure_buffer_min" not in rt_profiles_cols:
            store.db.execute(f"ALTER TABLE rt_profiles ADD COLUMN departure_buffer_min INTEGER NOT NULL DEFAULT {DEFAULT_DEPARTURE_BUFFER_MIN}")

    # ---------------------------------------------------------------- relationships
    def blocked(self, a, b):
        return bool(self.s.one("SELECT 1 FROM rt_blocks WHERE (blocker=? AND blocked=?) OR (blocker=? AND blocked=?)", a, b, b, a))

    def buddy_status(self, a, b):
        r = self.s.one("SELECT status, requested_by FROM rt_buddies WHERE lo=? AND hi=?", min(a, b), max(a, b))
        if not r:
            return "none"
        if r["status"] == "accepted":
            return "buddy"
        return "requested" if r["requested_by"] == a else "pending"     # requested = I asked; pending = they asked me

    def granted(self, owner, grantee, field):
        return owner == grantee or bool(self.s.one("SELECT 1 FROM rt_grants WHERE owner=? AND grantee=? AND field=?", owner, grantee, field))

    def _visible_user(self, viewer, uid):
        u = self.s.user(uid)
        if not u or u["disabled"] or self.blocked(viewer, uid):
            raise ApiError(404, "No such rider.")
        return u

    # ---------------------------------------------------------------- profiles
    def _prof(self, uid):
        r = self.s.one("SELECT * FROM rt_profiles WHERE user_id=?", uid)
        return dict(r) if r else {"user_id": uid, "display_name": "", "discoverable": 0, "styles": "[]", "dist_min_km": None, "dist_max_km": None,
                                   "home": None, "ride_guidelines": "[]", "years_riding": None, "gender": "", "avatar": None, "avatar_updated": None,
                                   "departure_buffer_min": DEFAULT_DEPARTURE_BUFFER_MIN, "riding_start_year": None,
                                   "show_years_riding": None, "new": True}

    def profile_view(self, viewer, uid):
        """What `viewer` may see of `uid`. The single place that decides field visibility."""
        u = self._visible_user(viewer, uid)
        p = self._prof(uid); me = viewer == uid; rel = "self" if me else self.buddy_status(viewer, uid)
        if (not me and not p["discoverable"] and rel != "buddy" and not self._share_ride(viewer, uid)
                and not self._organizer_of_pending_request(viewer, uid)):
            raise ApiError(404, "No such rider.")
        bikes = [dict(r) for r in self.s.q("SELECT id, category, make_model FROM rt_bikes WHERE user_id=? ORDER BY id", uid)]
        show_models = me or (rel == "buddy" and self.granted(uid, viewer, "bike_models"))
        out = {"id": uid, "username": u["username"], "display_name": p["display_name"] or u["username"], "styles": json.loads(p["styles"]),
               "dist_min_km": p["dist_min_km"], "dist_max_km": p["dist_max_km"], "relationship": rel,
               "bikes": [{"id": b["id"], "category": b["category"], **({"make_model": b["make_model"]} if show_models and b["make_model"] else {})} for b in bikes]}
        start_year = p["riding_start_year"]
        show_years = p["show_years_riding"]
        if show_years is None:
            show_years = p["years_riding"] is not None
        if me or show_years:
            out["years_riding"] = time.gmtime().tm_year - start_year if start_year is not None else p["years_riding"]
        if p["avatar_updated"]:
            out["avatar_updated"] = p["avatar_updated"]
        if p["home"] and (me or (rel == "buddy" and self.granted(uid, viewer, "home"))):
            out["home"] = json.loads(p["home"])
        if p["gender"] and (me or (rel == "buddy" and self.granted(uid, viewer, "gender"))):
            out["gender"] = p["gender"]
        if me:
            out["riding_start_year"] = start_year
            out["show_years_riding"] = bool(show_years)
            out["onboarding_pending"] = bool(p.get("new"))
            out["discoverable"] = bool(p["discoverable"])
            out["grants_given"] = [dict(r) for r in self.s.q("SELECT grantee, field FROM rt_grants WHERE owner=? ORDER BY grantee, field", uid)]
            out["ride_guidelines"] = json.loads(p["ride_guidelines"])
            out["departure_buffer_min"] = p["departure_buffer_min"]
            out["push_subscribed"] = bool(self.s.one("SELECT 1 FROM rt_push_subscriptions WHERE user_id=?", uid))
        return out

    def _validate_guidelines(self, lst):
        if not isinstance(lst, list):
            raise ApiError(400, "Ride guidelines must be a list of text.")
        out = []
        for g in lst:
            g = str(g).strip()
            if not g:
                continue
            if len(g) > MAX_GUIDELINE_LEN:
                raise ApiError(400, f"Each guideline is at most {MAX_GUIDELINE_LEN} characters.")
            out.append(g)
        if len(out) > MAX_GUIDELINES:
            raise ApiError(400, f"At most {MAX_GUIDELINES} guidelines.")
        return out

    def set_profile(self, uid, req):
        p = self._prof(uid)
        name = str(req.get("display_name", p["display_name"]) or "").strip()[:40]
        styles = req.get("styles", json.loads(p["styles"]))
        if not isinstance(styles, list) or any(s not in STYLES for s in styles):
            raise ApiError(400, f"Ride styles must be from {STYLES}.")
        dmin, dmax = req.get("dist_min_km", p["dist_min_km"]), req.get("dist_max_km", p["dist_max_km"])
        for d in (dmin, dmax):
            if d is not None and (not isinstance(d, int) or not 0 <= d <= 2000):
                raise ApiError(400, "Distances are whole km between 0 and 2000.")
        if dmin is not None and dmax is not None and dmin > dmax:
            raise ApiError(400, "Minimum distance is larger than maximum.")
        years_riding = req.get("years_riding", p["years_riding"])
        if years_riding is not None and (type(years_riding) is not int or not 0 <= years_riding <= MAX_YEARS_RIDING):
            raise ApiError(400, f"Years riding must be a whole number from 0 to {MAX_YEARS_RIDING}.")
        start_year = req.get("riding_start_year", p["riding_start_year"])
        current_year = time.gmtime().tm_year
        if start_year is not None and (type(start_year) is not int or not EARLIEST_RIDING_YEAR <= start_year <= current_year):
            raise ApiError(400, f"Enter a start year between {EARLIEST_RIDING_YEAR} and {current_year}.")
        show_years = req.get("show_years_riding", p["show_years_riding"])
        if "show_years_riding" in req and type(show_years) is not bool:
            raise ApiError(400, "Choose whether to share your years riding.")
        if "riding_start_year" in req:
            if show_years is None:
                show_years = p["years_riding"] is not None
            years_riding = None
        gender = str(req.get("gender", p["gender"]) or "").strip()
        if gender and gender not in GENDERS:
            raise ApiError(400, f"Gender must be one of {GENDERS}, or left blank.")
        home = p["home"]
        home_changed = False
        if "home" in req:
            new_home = None if req["home"] is None else json.dumps({"point": _pt(req["home"].get("point"), "Home"), "label": str(req["home"].get("label", "Home"))[:60]})
            home_changed = new_home != home
            home = new_home
        disc = int(bool(req.get("discoverable", 1 if p.get("new") else p["discoverable"])))   # opt-in: saving a RideTribe profile makes you discoverable unless you say no
        guidelines = self._validate_guidelines(req.get("ride_guidelines", json.loads(p["ride_guidelines"])))
        buffer_min = req.get("departure_buffer_min", p["departure_buffer_min"])
        if type(buffer_min) is not int or not MIN_DEPARTURE_BUFFER_MIN <= buffer_min <= MAX_DEPARTURE_BUFFER_MIN:
            raise ApiError(400, f"Departure buffer must be a whole number of minutes from {MIN_DEPARTURE_BUFFER_MIN} to {MAX_DEPARTURE_BUFFER_MIN}.")
        self.s.x("""INSERT INTO rt_profiles(user_id, display_name, discoverable, styles, dist_min_km, dist_max_km, home, ride_guidelines,
                    years_riding, riding_start_year, show_years_riding, gender, departure_buffer_min, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name, discoverable=excluded.discoverable, styles=excluded.styles,
                    dist_min_km=excluded.dist_min_km, dist_max_km=excluded.dist_max_km, home=excluded.home, ride_guidelines=excluded.ride_guidelines,
                    years_riding=excluded.years_riding, riding_start_year=excluded.riding_start_year, show_years_riding=excluded.show_years_riding,
                    gender=excluded.gender, departure_buffer_min=excluded.departure_buffer_min, updated=excluded.updated""",
                 uid, name, disc, json.dumps(sorted(set(styles))), dmin, dmax, home, json.dumps(guidelines),
                 years_riding, start_year, show_years, gender, buffer_min, int(time.time()))
        if home_changed:
            # Their travel time from home changed (or they cleared/set it); drop any not-yet-sent departure
            # reminder so it gets recomputed from the new home next time the scheduler looks. A reminder already
            # sent stays sent -- nothing to undo there.
            self.s.x("DELETE FROM rt_departure_notify WHERE user_id=? AND sent_at IS NULL", uid)
        return self.profile_view(uid, uid)

    # ---------------------------------------------------------------- push notifications ("time to go!")
    def push_subscribe(self, uid, sub):
        endpoint = str((sub or {}).get("endpoint") or "")
        keys = (sub or {}).get("keys") or {}
        p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
        if not endpoint or not p256dh or not auth:
            raise ApiError(400, "Invalid push subscription.")
        self.s.x("""INSERT INTO rt_push_subscriptions(user_id, endpoint, p256dh, auth, created) VALUES(?,?,?,?,?)
                    ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, p256dh=excluded.p256dh, auth=excluded.auth""",
                 uid, endpoint, p256dh, auth, int(time.time()))
        return {"ok": True}

    def push_unsubscribe(self, uid, endpoint):
        self.s.x("DELETE FROM rt_push_subscriptions WHERE user_id=? AND endpoint=?", uid, str(endpoint or ""))
        return {"ok": True}

    def check_departure_notifications(self, now_epoch=None):
        """Called periodically (every ~60s) by a background thread in server.py, never anything else. For each
        rider who's RSVP'd yes to a ride with a departure time, computes once -- and caches, rather than
        recomputing every tick -- the moment they need to leave home: their own travel time back from the
        ride's depart_at, minus their own buffer. Sends a push the first time that moment arrives; never twice
        for the same ride+rider. A ride or profile change that could affect the computed moment (depart_at,
        meetup, home) invalidates the cached row elsewhere (update_ride, set_profile), so this never has to
        guess whether a cached notify_at is still accurate -- an invalidated row is simply absent and gets
        recomputed in-place here."""
        if not self.send_push:
            return
        now = now_epoch if now_epoch is not None else int(time.time())
        rides = self.s.q("SELECT * FROM rt_rides WHERE depart_at IS NOT NULL")
        for r in rides:
            depart_epoch = _parse_depart_at(r["depart_at"])
            if depart_epoch is None or depart_epoch <= now or depart_epoch > now + DEPARTURE_NOTIFY_LOOKAHEAD_SECS:
                continue
            meetup = json.loads(r["meetup"])["point"]
            for a in self.s.q("SELECT user_id FROM rt_attendees WHERE ride_id=? AND rsvp='yes'", r["id"]):
                uid = a["user_id"]
                row = self.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=? AND user_id=?", r["id"], uid)
                if row and row["sent_at"] is not None:
                    continue
                if not row:
                    p = self._prof(uid)
                    if not p["home"]:
                        continue
                    home = json.loads(p["home"])["point"]
                    _, _, secs, _ = self.gh_route(home, meetup, "car")
                    notify_at = depart_epoch - secs - p["departure_buffer_min"] * 60
                    self.s.x("INSERT OR REPLACE INTO rt_departure_notify(ride_id, user_id, notify_at, sent_at) VALUES(?,?,?,NULL)", r["id"], uid, notify_at)
                    row = {"notify_at": notify_at}
                if now >= row["notify_at"]:
                    self._send_departure_push(uid, r)
                    self.s.x("UPDATE rt_departure_notify SET sent_at=? WHERE ride_id=? AND user_id=?", now, r["id"], uid)

    def _send_departure_push(self, uid, ride_row):
        subs = self.s.q("SELECT * FROM rt_push_subscriptions WHERE user_id=?", uid)
        if not subs:
            return
        payload = {"title": "Time to go!", "body": f"Leave now for “{ride_row['title']}” to arrive on time.", "url": "/static/ridetribe.html"}
        for sub in subs:
            try:
                self.send_push({"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}, payload)
            except PushSubscriptionGone:
                self.s.x("DELETE FROM rt_push_subscriptions WHERE id=?", sub["id"])
            except Exception as e:
                print(f"departure push failed for user {uid}: {e}", flush=True)

    def set_avatar(self, uid, image):
        if not isinstance(image, str) or not image:
            raise ApiError(400, "No image given.")
        if image.strip().startswith("data:") and "," in image:
            image = image.split(",", 1)[1]
        try:
            raw = base64.b64decode(image, validate=True)
        except Exception:
            raise ApiError(400, "Invalid image data.")
        if len(raw) > AVATAR_MAX_DECODED_BYTES:
            raise ApiError(400, "Image is too large.")
        try:
            img = Image.open(io.BytesIO(raw))
            img.load()
        except Exception:
            raise ApiError(400, "That doesn't look like an image.")
        img = img.convert("RGB")
        img.thumbnail((AVATAR_DIM, AVATAR_DIM))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=85)   # re-encoding (not passing exif=) strips any embedded metadata, e.g. a phone's GPS tag
        p = self._prof(uid)
        self.s.x("""INSERT INTO rt_profiles(user_id, display_name, discoverable, styles, dist_min_km, dist_max_km, home, ride_guidelines,
                    years_riding, gender, avatar, avatar_updated, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET avatar=excluded.avatar, avatar_updated=excluded.avatar_updated, updated=excluded.updated""",
                 uid, p["display_name"], p["discoverable"], p["styles"], p["dist_min_km"], p["dist_max_km"], p["home"], p["ride_guidelines"],
                 p["years_riding"], p["gender"], out.getvalue(), int(time.time()), int(time.time()))
        return {"ok": True}

    def clear_avatar(self, uid):
        self.s.x("UPDATE rt_profiles SET avatar=NULL, avatar_updated=NULL WHERE user_id=?", uid)
        return {"ok": True}

    def avatar_bytes(self, viewer, uid):
        self.profile_view(viewer, uid)   # same visibility rule as the rest of the profile; raises 404 if not visible
        row = self.s.one("SELECT avatar FROM rt_profiles WHERE user_id=?", uid)
        if not row or not row["avatar"]:
            raise ApiError(404, "No avatar.")
        return row["avatar"]

    def add_bike(self, uid, req):
        cat = req.get("category")
        if cat not in BIKE_CATEGORIES:
            raise ApiError(400, f"Category must be one of {BIKE_CATEGORIES}.")
        if self.s.one("SELECT COUNT(*) c FROM rt_bikes WHERE user_id=?", uid)["c"] >= 10:
            raise ApiError(400, "Ten bikes is the limit.")
        cur = self.s.x("INSERT INTO rt_bikes(user_id, category, make_model, created) VALUES(?,?,?,?)", uid, cat, str(req.get("make_model", "")).strip()[:60], int(time.time()))
        return {"id": cur.lastrowid}

    def delete_bike(self, uid, bid):
        self.s.x("DELETE FROM rt_bikes WHERE id=? AND user_id=?", bid, uid)

    # ---------------------------------------------------------------- discovery
    def discover(self, viewer, q="", style=None, category=None):
        q = (q or "").strip().lower()[:40]
        rows = self.s.q("""SELECT u.id FROM users u JOIN rt_profiles p ON p.user_id=u.id
                           WHERE u.disabled=0 AND u.id<>? AND p.discoverable=1
                             AND (?='' OR lower(u.username) LIKE ? OR lower(COALESCE(p.display_name,'')) LIKE ?)
                           ORDER BY u.username LIMIT 200""", viewer, q, f"%{q}%", f"%{q}%")
        out = []
        for r in rows:
            if self.blocked(viewer, r["id"]):
                continue
            v = self.profile_view(viewer, r["id"])
            v.pop("home", None)                    # discovery never carries a location, even when granted
            for b in v["bikes"]:
                b.pop("make_model", None)
            if style and style not in v["styles"]:
                continue
            if category and category not in {b["category"] for b in v["bikes"]}:
                continue
            out.append(v)
        return out

    # ---------------------------------------------------------------- buddies, blocks, grants
    def request_buddy(self, a, b):
        if a == b:
            raise ApiError(400, "That is you.")
        self._visible_user(a, b)
        lo, hi = min(a, b), max(a, b); st = self.buddy_status(a, b)
        if st == "buddy":
            return {"status": "buddy"}
        if st == "pending":                      # they already asked: requesting back accepts
            return self.accept_buddy(a, b)
        self.s.x("INSERT OR IGNORE INTO rt_buddies(lo, hi, status, requested_by, created) VALUES(?,?,?,?,?)", lo, hi, "pending", a, int(time.time()))
        return {"status": "requested"}

    def accept_buddy(self, a, b):
        if self.buddy_status(a, b) != "pending":
            raise ApiError(404, "No request from that rider.")
        self.s.x("UPDATE rt_buddies SET status='accepted' WHERE lo=? AND hi=?", min(a, b), max(a, b))
        return {"status": "buddy"}

    def remove_buddy(self, a, b):
        with self.s.lock:
            self.s.x("DELETE FROM rt_buddies WHERE lo=? AND hi=?", min(a, b), max(a, b))
            self.s.x("DELETE FROM rt_grants WHERE (owner=? AND grantee=?) OR (owner=? AND grantee=?)", a, b, b, a)
        return {"status": "none"}

    def block(self, a, b):
        if a == b:
            raise ApiError(400, "That is you.")
        with self.s.lock:
            self.remove_buddy(a, b)
            self.s.x("INSERT OR IGNORE INTO rt_blocks(blocker, blocked) VALUES(?,?)", a, b)
            self.s.x("""DELETE FROM rt_attendees
                        WHERE (user_id=? AND ride_id IN (SELECT id FROM rt_rides WHERE organizer=?))
                           OR (user_id=? AND ride_id IN (SELECT id FROM rt_rides WHERE organizer=?))""", b, a, a, b)
            self.s.x("""DELETE FROM rt_ride_requests
                        WHERE (user_id=? AND ride_id IN (SELECT id FROM rt_rides WHERE organizer=?))
                           OR (user_id=? AND ride_id IN (SELECT id FROM rt_rides WHERE organizer=?))""", b, a, a, b)
        return {"status": "blocked"}

    def unblock(self, a, b):
        self.s.x("DELETE FROM rt_blocks WHERE blocker=? AND blocked=?", a, b)
        return {"status": "none"}

    def buddies(self, uid):
        rows = self.s.q("SELECT lo, hi FROM rt_buddies WHERE lo=? OR hi=?", uid, uid)
        out = []
        for r in rows:
            other = r["hi"] if r["lo"] == uid else r["lo"]
            if not self.blocked(uid, other):
                out.append(self.profile_view(uid, other))
        return out

    def set_grant(self, owner, grantee, field, on):
        if field not in GRANT_FIELDS:
            raise ApiError(400, f"Field must be one of {GRANT_FIELDS}.")
        if on:
            if self.buddy_status(owner, grantee) != "buddy":
                raise ApiError(403, "You can only share with an accepted buddy.")
            self.s.x("INSERT OR IGNORE INTO rt_grants(owner, grantee, field, created) VALUES(?,?,?,?)", owner, grantee, field, int(time.time()))
        else:
            self.s.x("DELETE FROM rt_grants WHERE owner=? AND grantee=? AND field=?", owner, grantee, field)
        return {"ok": True}

    # ---------------------------------------------------------------- rides
    def _share_ride(self, a, b):
        return bool(self.s.one("""SELECT 1 FROM rt_attendees x JOIN rt_attendees y ON x.ride_id=y.ride_id WHERE x.user_id=? AND y.user_id=?""", a, b))

    def _organizer_of_pending_request(self, organizer, requester):
        """True once `requester` has asked to join a ride `organizer` runs. Requesting to join is itself a signal
        of consent to be seen by that organizer for that decision, so it's a narrow, one-directional exception to
        the normal discoverable/buddy visibility gate -- never a general grant, and never visible to anyone else."""
        return bool(self.s.one("""SELECT 1 FROM rt_ride_requests q JOIN rt_rides r ON r.id=q.ride_id
                                  WHERE r.organizer=? AND q.user_id=?""", organizer, requester))

    def _ride(self, viewer, rid):
        """Visible if you're on it, or it's open to any registered rider and its organizer hasn't blocked you
        (or you them). Not invited, and not open, looks identical to not existing."""
        r = self.s.one("SELECT * FROM rt_rides WHERE id=?", rid)
        if not r:
            raise ApiError(404, "No such ride.")
        if self.s.one("SELECT 1 FROM rt_attendees WHERE ride_id=? AND user_id=?", rid, viewer):
            return r
        if r["visibility"] == "open" and not self.blocked(viewer, r["organizer"]):
            return r
        raise ApiError(404, "No such ride.")

    def _slots(self, rid, max_riders):
        filled = self.s.one("SELECT COUNT(*) c FROM rt_attendees WHERE ride_id=? AND rsvp<>'no'", rid)["c"]
        return {"filled": filled, "max": max_riders, "available": None if max_riders is None else max(0, max_riders - filled)}

    def suggest_roads(self, near, max_km=60, limit=15):
        near = _pt(near, "Near"); out = []
        for c in self.cands():
            km = _hav_km(near, c["line"][0])
            if km <= float(max_km):
                out.append({"id": c["id"], "name": c["name"], "ref": c.get("ref", ""), "score": c.get("score"), "km_away": round(km, 1),
                            "length_km": c.get("metrics", {}).get("length_km"), "where": c.get("where", ""), "line": c["line"]})
        out.sort(key=lambda x: -(x["score"] or 0))
        return {"roads": out[:limit], "coverage": self.coverage}

    def _validate_ride_fields(self, uid, req, existing=None):
        """Shared by create and update. With `existing` (the current rt_rides row), a field missing from `req`
        keeps its current value; a field present as null clears it (where that is valid, e.g. destination)."""
        has = lambda k: k in req
        get = lambda k, d: req[k] if has(k) else d
        rtype = get("ride_type", existing["ride_type"] if existing else "twisties")
        if rtype not in RIDE_TYPES:
            raise ApiError(400, f"Ride type must be one of {list(RIDE_TYPES)}.")
        title = str(get("title", existing["title"] if existing else "")).strip()[:80] or "Group ride"
        description = get("description", existing["description"] if existing else "")
        if not isinstance(description, str) or len(description.strip()) > 1000:
            raise ApiError(400, "Ride description must be text up to 1,000 characters.")
        description = description.strip()
        meetup_in = get("meetup", json.loads(existing["meetup"]) if existing else None)
        if not meetup_in:
            raise ApiError(400, "Meetup is required.")
        meetup = {"point": _pt(meetup_in.get("point"), "Meetup"), "label": str(meetup_in.get("label", "Meetup"))[:60]}
        ids = {c["id"] for c in self.cands(uid)}
        stops_in = get("stops", json.loads(existing["stops"]) if existing else [])
        stops = [_validate_stop(s, "Stop", ids) for s in (stops_in or [])][:MAX_STOPS]
        _validate_road_pairs(stops)
        dest_in = get("destination", json.loads(existing["destination"]) if existing and existing["destination"] else None)
        if dest_in and dest_in.get("road_id") is not None:
            raise ApiError(400, "A twisty-road waypoint pair can't be the destination; finish on a plain stop instead.")
        dest = {"point": _pt(dest_in.get("point"), "Destination"), "label": str(dest_in.get("label", "Destination"))[:60]} if dest_in else None
        roads = _normalize_roads(get("roads", json.loads(existing["roads"]) if existing else []))
        if roads and not RIDE_TYPES[rtype]["roads"]:
            raise ApiError(400, f"{RIDE_TYPES[rtype]['label']} rides do not use chosen roads.")
        if any(e["id"] not in ids for e in roads):
            raise ApiError(400, "Unknown road.")
        depart_at = _parse_depart_at(get("depart_at", existing["depart_at"] if existing else None))
        ride_date = str(get("date", existing["ride_date"] if existing else ""))[:20]
        visibility = get("visibility", existing["visibility"] if existing else "private")
        if visibility not in VISIBILITIES:
            raise ApiError(400, f"Visibility must be one of {VISIBILITIES}.")
        max_riders = get("max_riders", existing["max_riders"] if existing else None)
        if max_riders is not None and (type(max_riders) is not int or not 1 <= max_riders <= MAX_RIDE_SLOTS):
            raise ApiError(400, f"Max riders must be a whole number from 1 to {MAX_RIDE_SLOTS}.")
        require_approval = bool(get("require_approval", bool(existing["require_approval"]) if existing else False))
        out_and_back = bool(get("out_and_back", bool(existing["out_and_back"]) if existing else False))
        if out_and_back and roads:
            raise ApiError(400, "Out-and-back retraces the waypoint list, not the roads checkbox list; it isn't available with chosen roads.")
        return {"title": title, "description": description, "ride_type": rtype, "ride_date": ride_date, "meetup": meetup, "stops": stops,
                "destination": dest, "roads": roads, "depart_at": depart_at, "visibility": visibility,
                "max_riders": max_riders, "require_approval": require_approval, "out_and_back": out_and_back}

    def create_ride(self, uid, req):
        f = self._validate_ride_fields(uid, req)
        with self.s.lock:
            cur = self.s.x("""INSERT INTO rt_rides(organizer, title, description, ride_type, ride_date, meetup, stops, roads, destination, created, depart_at,
                              visibility, max_riders, require_approval, out_and_back) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           uid, f["title"], f["description"], f["ride_type"], f["ride_date"], json.dumps(f["meetup"]), json.dumps(f["stops"]), json.dumps(f["roads"]),
                           json.dumps(f["destination"]) if f["destination"] else None, int(time.time()),
                           _iso(f["depart_at"]) if f["depart_at"] is not None else None,
                           f["visibility"], f["max_riders"], int(f["require_approval"]), int(f["out_and_back"]))
            self.s.x("INSERT INTO rt_attendees(ride_id, user_id, rsvp, updated) VALUES(?,?,?,?)", cur.lastrowid, uid, "yes", int(time.time()))
            for g in json.loads(self._prof(uid)["ride_guidelines"]):   # seed from the organizer's own defaults; editable per ride from here on
                self.s.x("INSERT INTO rt_ride_guidelines(ride_id, text, created) VALUES(?,?,?)", cur.lastrowid, g, int(time.time()))
        return {"id": cur.lastrowid}

    def _organizer_ride(self, viewer, rid):
        r = self._ride(viewer, rid)
        if r["organizer"] != viewer:
            raise ApiError(403, "Only the organizer can do this.")
        return r

    def suggest_waypoint(self, viewer, rid, point, label):
        """Any attendee who RSVP'd yes or maybe (not just invited, not just able to see an open ride) can propose
        a waypoint; it goes into a pending queue the organizer reviews, never straight into the real itinerary."""
        with self.s.lock:
            self._ride(viewer, rid)
            row = self.s.one("SELECT rsvp FROM rt_attendees WHERE ride_id=? AND user_id=?", rid, viewer)
            if not row or row["rsvp"] not in ("yes", "maybe"):
                raise ApiError(403, "RSVP yes or maybe to suggest a waypoint.")
            if self.s.one("SELECT COUNT(*) c FROM rt_waypoint_suggestions WHERE ride_id=?", rid)["c"] >= MAX_SUGGESTIONS:
                raise ApiError(400, f"At most {MAX_SUGGESTIONS} pending suggestions per ride.")
            pt = _pt(point, "Waypoint")
            label = str(label or "Suggested stop").strip()[:MAX_SUGGESTION_LABEL]
            cur = self.s.x("INSERT INTO rt_waypoint_suggestions(ride_id, user_id, point, label, created) VALUES(?,?,?,?,?)",
                           rid, viewer, json.dumps(pt), label, int(time.time()))
            return {"id": cur.lastrowid}

    def waypoint_suggestions(self, viewer, rid):
        self._organizer_ride(viewer, rid)
        rows = self.s.q("""SELECT s.id, s.point, s.label, COALESCE(NULLIF(p.display_name, ''), u.username) AS suggested_by
                           FROM rt_waypoint_suggestions s JOIN users u ON u.id=s.user_id
                           LEFT JOIN rt_profiles p ON p.user_id=s.user_id
                           WHERE s.ride_id=? ORDER BY s.created""", rid)
        return [{"id": r["id"], "point": json.loads(r["point"]), "label": r["label"], "suggested_by": r["suggested_by"]} for r in rows]

    def approve_waypoint_suggestion(self, viewer, rid, suggestion_id):
        with self.s.lock:
            r = self._organizer_ride(viewer, rid)
            row = self.s.one("SELECT * FROM rt_waypoint_suggestions WHERE id=? AND ride_id=?", suggestion_id, rid)
            if not row:
                raise ApiError(404, "No such suggestion.")
            stops = json.loads(r["stops"])
            if len(stops) >= MAX_STOPS:
                raise ApiError(400, f"At most {MAX_STOPS} waypoints per ride; remove one before approving this.")
            stops.append({"point": json.loads(row["point"]), "label": row["label"]})
            self.s.x("UPDATE rt_rides SET stops=? WHERE id=?", json.dumps(stops), rid)
            self.s.x("DELETE FROM rt_waypoint_suggestions WHERE id=?", suggestion_id)
        return self.ride_view(viewer, rid)

    def decline_waypoint_suggestion(self, viewer, rid, suggestion_id):
        with self.s.lock:
            self._organizer_ride(viewer, rid)
            self.s.x("DELETE FROM rt_waypoint_suggestions WHERE id=? AND ride_id=?", suggestion_id, rid)
        return {"ok": True}

    def update_ride(self, viewer, rid, req):
        """Full itinerary edit: title, type, date, departure time, meetup, waypoints, destination, roads.
        Attendees and their RSVPs are untouched; this MVP sends no notification of what changed."""
        with self.s.lock:
            r = self._organizer_ride(viewer, rid)
            f = self._validate_ride_fields(viewer, req, existing=r)
            depart_at = _iso(f["depart_at"]) if f["depart_at"] is not None else None
            timing_changed = depart_at != r["depart_at"] or json.dumps(f["meetup"]) != r["meetup"]
            self.s.x("""UPDATE rt_rides SET title=?, description=?, ride_type=?, ride_date=?, meetup=?, stops=?, roads=?, destination=?, depart_at=?,
                        visibility=?, max_riders=?, require_approval=?, out_and_back=? WHERE id=?""",
                     f["title"], f["description"], f["ride_type"], f["ride_date"], json.dumps(f["meetup"]), json.dumps(f["stops"]), json.dumps(f["roads"]),
                     json.dumps(f["destination"]) if f["destination"] else None, depart_at,
                     f["visibility"], f["max_riders"], int(f["require_approval"]), int(f["out_and_back"]), rid)
            if timing_changed:
                # Whatever "time to go" moment was cached no longer reflects this ride; drop it all (sent or not)
                # so a pushed-back departure doesn't leave someone falsely marked as already notified.
                self.s.x("DELETE FROM rt_departure_notify WHERE ride_id=?", rid)
        return self.ride_view(viewer, rid)

    def delete_ride(self, viewer, rid, confirm_title=None):
        """Organizer only. Once anyone besides the organizer is on the attendee list (any RSVP state, including a
        decline), deleting requires typing the ride's exact title back, so an accidental tap can't silently cancel
        a ride other riders are already counting on. There is no notification of the deletion in this MVP."""
        with self.s.lock:
            r = self._organizer_ride(viewer, rid)
            others = self.s.one("SELECT COUNT(*) c FROM rt_attendees WHERE ride_id=? AND user_id<>?", rid, viewer)["c"]
            if others and (not confirm_title or confirm_title.strip() != r["title"]):
                raise ApiError(400, "Other riders are invited to this ride. Type the exact ride title to confirm deleting it.")
            self.s.x("DELETE FROM rt_ride_items WHERE ride_id=?", rid)   # trigger cascades rt_item_carriers
            self.s.x("DELETE FROM rt_ride_guidelines WHERE ride_id=?", rid)
            self.s.x("DELETE FROM rt_ride_requests WHERE ride_id=?", rid)
            self.s.x("DELETE FROM rt_waypoint_suggestions WHERE ride_id=?", rid)
            self.s.x("DELETE FROM rt_departure_notify WHERE ride_id=?", rid)
            self.s.x("DELETE FROM rt_attendees WHERE ride_id=?", rid)
            self.s.x("DELETE FROM rt_rides WHERE id=?", rid)
            self.live_fixes = {key: fix for key, fix in self.live_fixes.items() if key[0] != rid}
        return {"ok": True}

    def guidelines_view(self, viewer, rid):
        self._ride(viewer, rid)
        return [dict(r) for r in self.s.q("SELECT id, text FROM rt_ride_guidelines WHERE ride_id=? ORDER BY id", rid)]

    def add_guideline(self, viewer, rid, text):
        with self.s.lock:
            self._organizer_ride(viewer, rid)
            text = str(text).strip()
            if not text:
                raise ApiError(400, "A guideline needs text.")
            if len(text) > MAX_GUIDELINE_LEN:
                raise ApiError(400, f"Each guideline is at most {MAX_GUIDELINE_LEN} characters.")
            if self.s.one("SELECT COUNT(*) c FROM rt_ride_guidelines WHERE ride_id=?", rid)["c"] >= MAX_GUIDELINES:
                raise ApiError(400, f"At most {MAX_GUIDELINES} guidelines per ride.")
            cur = self.s.x("INSERT INTO rt_ride_guidelines(ride_id, text, created) VALUES(?,?,?)", rid, text, int(time.time()))
            return {"id": cur.lastrowid}

    def remove_guideline(self, viewer, rid, gid):
        with self.s.lock:
            self._organizer_ride(viewer, rid)
            if not self.s.one("SELECT 1 FROM rt_ride_guidelines WHERE ride_id=? AND id=?", rid, gid):
                raise ApiError(404, "No such guideline.")
            self.s.x("DELETE FROM rt_ride_guidelines WHERE id=?", gid)
        return {"ok": True}

    def invite(self, uid, rid, invitee):
        r = self._ride(uid, rid)
        if r["organizer"] != uid:
            raise ApiError(403, "Only the organizer invites.")
        with self.s.lock:
            if self.buddy_status(uid, invitee) != "buddy":
                raise ApiError(403, "Invite buddies only.")
            self.s.x("INSERT OR IGNORE INTO rt_attendees(ride_id, user_id, rsvp, updated) VALUES(?,?,?,?)", rid, invitee, "invited", int(time.time()))
            self.s.x("DELETE FROM rt_ride_requests WHERE ride_id=? AND user_id=?", rid, invitee)   # a direct invite supersedes any pending join request
        return {"ok": True}

    def rsvp(self, uid, rid, answer):
        self._ride(uid, rid)
        if answer not in ("yes", "maybe", "no"):
            raise ApiError(400, "RSVP is yes, maybe or no.")
        with self.s.lock:
            self.s.x("UPDATE rt_attendees SET rsvp=?, updated=? WHERE ride_id=? AND user_id=?", answer, int(time.time()), rid, uid)
            if answer != "yes":
                # No longer a confirmed rider -- no "time to go" reminder is owed for this ride anymore. If they
                # RSVP yes again later, the scheduler just recomputes it fresh next tick.
                self.s.x("DELETE FROM rt_departure_notify WHERE ride_id=? AND user_id=?", rid, uid)
                self.live_fixes.pop((rid, uid), None)
        return {"ok": True}

    # ---------------------------------------------------------------- open rides: discovery, join, approval
    def open_rides(self, viewer):
        rows = self.s.q("""SELECT r.*, COALESCE(NULLIF(p.display_name, ''), u.username) AS organizer_name
                           FROM rt_rides r JOIN users u ON u.id=r.organizer LEFT JOIN rt_profiles p ON p.user_id=r.organizer
                           WHERE r.visibility='open' AND u.disabled=0 AND NOT EXISTS (
                               SELECT 1 FROM rt_blocks b WHERE (b.blocker=? AND b.blocked=r.organizer) OR (b.blocked=? AND b.blocker=r.organizer))
                           ORDER BY r.ride_date, r.id""", viewer, viewer)
        out = []
        for r in rows:
            mine = bool(self.s.one("SELECT 1 FROM rt_attendees WHERE ride_id=? AND user_id=?", r["id"], viewer))
            pending = bool(self.s.one("SELECT 1 FROM rt_ride_requests WHERE ride_id=? AND user_id=?", r["id"], viewer))
            try:
                profile = self.profile_view(viewer, r["organizer"])
            except ApiError as error:
                if error.status != 404:
                    raise
                profile = {}
            out.append({"id": r["id"], "title": r["title"], "description": r["description"], "ride_type": r["ride_type"], "date": r["ride_date"],
                        "depart_at": r["depart_at"], "organizer_name": r["organizer_name"],
                        "organizer_years_riding": profile.get("years_riding"),
                        "organizer_styles": profile.get("styles", []),
                        "organizer_bike_categories": list(dict.fromkeys(bike["category"] for bike in profile.get("bikes", []))),
                        "organizer_avatar_url": (f"/api/rt/riders/{r['organizer']}/avatar?v={profile['avatar_updated']}"
                                                 if profile.get("avatar_updated") else None),
                        "meetup_label": json.loads(r["meetup"])["label"],
                        "require_approval": bool(r["require_approval"]), "slots": self._slots(r["id"], r["max_riders"]),
                        "mine": mine, "pending": pending})
        return out

    def open_ride_preview(self, viewer, rid):
        r = self._ride(viewer, rid)
        if r["visibility"] != "open":
            raise ApiError(404, "No such open ride.")
        organizer = self._visible_user(viewer, r["organizer"])
        return {"points": self._group_route(r, organizer)["points"]}

    def request_join(self, viewer, rid):
        """Self-join (or self-request, if the organizer requires approval) an open ride. Never usable on a private
        one -- that still only works through an explicit invite."""
        with self.s.lock:
            r = self.s.one("SELECT * FROM rt_rides WHERE id=?", rid)
            if not r or r["visibility"] != "open" or self.blocked(viewer, r["organizer"]):
                raise ApiError(404, "No such ride.")
            if self.s.one("SELECT 1 FROM rt_attendees WHERE ride_id=? AND user_id=?", rid, viewer):
                raise ApiError(400, "You're already on this ride.")
            if self._slots(rid, r["max_riders"])["available"] == 0:
                raise ApiError(400, "This ride is full.")
            if r["require_approval"]:
                self.s.x("INSERT OR IGNORE INTO rt_ride_requests(ride_id, user_id, created) VALUES(?,?,?)", rid, viewer, int(time.time()))
                return {"status": "pending"}
            self.s.x("INSERT INTO rt_attendees(ride_id, user_id, rsvp, updated) VALUES(?,?,?,?)", rid, viewer, "yes", int(time.time()))
            return {"status": "joined"}

    def join_requests(self, viewer, rid):
        """Organizer only. Each pending requester's profile, exactly as that rider's own privacy settings show it
        to this organizer (alias-first unless they're discoverable, a buddy, or already share another ride) --
        the same rules as anywhere else a rider's profile is viewed, never a special unmasked view."""
        self._organizer_ride(viewer, rid)
        out = []
        for row in self.s.q("SELECT user_id FROM rt_ride_requests WHERE ride_id=? ORDER BY created", rid):
            try:
                out.append(self.profile_view(viewer, row["user_id"]))
            except ApiError:
                continue   # the requester became invisible (disabled, or blocked since requesting)
        return out

    def approve_request(self, viewer, rid, user_id):
        with self.s.lock:
            r = self._organizer_ride(viewer, rid)
            if not self.s.one("SELECT 1 FROM rt_ride_requests WHERE ride_id=? AND user_id=?", rid, user_id):
                raise ApiError(404, "No such request.")
            if self._slots(rid, r["max_riders"])["available"] == 0:
                raise ApiError(400, "This ride is full.")
            self.s.x("DELETE FROM rt_ride_requests WHERE ride_id=? AND user_id=?", rid, user_id)
            self.s.x("INSERT OR IGNORE INTO rt_attendees(ride_id, user_id, rsvp, updated) VALUES(?,?,?,?)", rid, user_id, "yes", int(time.time()))
        return {"ok": True}

    def decline_request(self, viewer, rid, user_id):
        with self.s.lock:
            self._organizer_ride(viewer, rid)
            self.s.x("DELETE FROM rt_ride_requests WHERE ride_id=? AND user_id=?", rid, user_id)
        return {"ok": True}

    def prune_live_fixes(self):
        with self.s.lock:
            now = time.monotonic()
            self.live_fixes = {key: fix for key, fix in self.live_fixes.items()
                               if now - fix["updated"] < LIVE_FIX_TTL}

    def _live_ride(self, uid, rid):
        ride = self._ride(uid, rid)
        if ride["ride_date"] == datetime.now().date().isoformat():
            organizer = self.s.user(ride["organizer"])
            if organizer and not organizer["disabled"] and not self.blocked(uid, ride["organizer"]):
                riders = [r for r in self._visible_attendees(uid, rid)
                          if r["user_id"] == ride["organizer"] or r["rsvp"] == "yes"]
                if any(r["user_id"] == uid for r in riders):
                    return ride, riders
        raise ApiError(404, "Live locations are available on ride day to confirmed riders.")

    def live_riders(self, uid, rid):
        with self.s.lock:
            ride, riders = self._live_ride(uid, rid)
            self.prune_live_fixes()
            meetup = json.loads(ride["meetup"])
            positions = []
            for rider in riders:
                fix = self.live_fixes.get((rid, rider["user_id"]))
                if fix and not self.blocked(rider["user_id"], ride["organizer"]):
                    positions.append({"id": rider["user_id"], "name": rider["display_name"],
                                      "point": fix["point"], "eta": fix["eta"] if fix["target"] == meetup["point"] else None})
            return {"riders": positions, "meetup": meetup["label"]}

    def update_live_fix(self, uid, rid, req):
        key = (rid, uid)
        session = req.get("session")
        if not isinstance(session, str) or len(session) != 36:
            raise ApiError(400, "Invalid sharing session.")
        with self.s.lock:
            self.prune_live_fixes()
            fix = self.live_fixes.get(key)
            if req.get("stop") is True:
                if fix and fix["session"] == session:
                    self.live_fixes.pop(key)
                return {"ok": True}
            ride, _ = self._live_ride(uid, rid)
            point = req.get("point")
            if not isinstance(point, list) or len(point) != 2 or any(type(v) not in (int, float) for v in point):
                raise ApiError(400, "Your location must be [lon, lat].")
            point = _pt(point, "Your location")
            now = time.monotonic()
            if fix and now - fix["updated"] < LIVE_FIX_INTERVAL:
                return {"ok": True}
            target = json.loads(ride["meetup"])["point"]
            if not fix or fix["target"] != target:
                fix = {"eta": None, "target": target, "eta_checked": None}
                self.live_fixes[key] = fix
            fix.update(session=session, point=point, updated=now)
            if fix["eta_checked"] is not None and now - fix["eta_checked"] < LIVE_ETA_INTERVAL:
                return {"ok": True}
            fix["eta_checked"] = now

        # Routing can be slow. Publish the GPS fix first and release the store lock before calling GraphHopper.
        sampled_at = time.time()
        eta = None
        try:
            _, _, seconds, _ = self.gh_route(point, target, "car")
            eta = round(sampled_at + seconds)
        except RuntimeError:
            pass
        with self.s.lock:
            if self.live_fixes.get(key) is fix and fix["eta_checked"] == now:
                fix["eta"] = eta
        return {"ok": True}

    def catchup(self, uid, rid, point):
        """A rider running late: driving distance/time from THEIR OWN current location to each of this ride's points, in
        order (meetup, then stops, then destination if set). No tracking of anyone else, nothing stored: the point comes in
        with this one request and the rider picks which stop to head for themselves. Never guesses where the group is now."""
        r = self._ride(uid, rid)
        from_pt = _pt(point, "Your location")
        meetup = json.loads(r["meetup"]); stops = json.loads(r["stops"]); dest = json.loads(r["destination"]) if r["destination"] else None
        targets = [meetup] + stops + ([dest] if dest else [])
        options = []
        for t in targets:
            co, d, secs, _ = self.gh_route(from_pt, t["point"], "car")
            options.append({"label": t["label"], "point": t["point"], "km": round(d / 1000, 1), "minutes": round(secs / 60), "line": [c[:2] for c in co]})
        return {"options": options}

    def my_rides(self, uid):
        rows = self.s.q("""SELECT r.id, r.title, r.ride_type, r.ride_date, r.organizer, a.rsvp FROM rt_rides r JOIN rt_attendees a ON a.ride_id=r.id
                           WHERE a.user_id=? ORDER BY r.ride_date, r.id""", uid)
        return [dict(r) for r in rows]

    def _group_route(self, r, user):
        meetup = json.loads(r["meetup"]); dest = json.loads(r["destination"]) if r["destination"] else None
        stops = json.loads(r["stops"]); roads = _normalize_roads(json.loads(r["roads"])); rt = RIDE_TYPES[r["ride_type"]]
        end = (dest or meetup)["point"]
        if roads:
            req = {"start": meetup["point"], "end": end, "loop": dest is None,
                   "segments": [{"id": e["id"], "flip": e["flip"]} for e in roads], "connectors": rt["connectors"]}
            route = self.build(req, user)
        else:
            by_id = {c["id"]: c for c in self.cands(user["id"])}
            pts, km, secs_total, parts = [meetup["point"]], 0.0, 0.0, []

            def route_through(targets, leg):
                nonlocal km, secs_total
                i = 0
                while i < len(targets):
                    s = targets[i]
                    c = by_id.get(s.get("road_id")) if s.get("road_id") is not None else None
                    if c:   # the entry pin of a locked twisty-road waypoint pair; targets[i+1] is its exit pin
                        line = c["line"] if s["road_end"] == "start" else c["line"][::-1]
                        mps = (c["metrics"].get("speed_median_mph") or 35) * 0.44704 * 0.85
                        i0 = len(pts) - 1
                        co, d, secs, instr = self.gh_route(pts[-1], line[0], "car", instructions=True)
                        pts.extend(p[:2] for p in co[1:]); km += d / 1000; secs_total += secs
                        parts.append({"kind": "connector", "label": s["label"], "i0": i0, "i1": len(pts) - 1, "km": round(d / 1000, 2), "secs": secs, "ext": False, "leg": leg,
                                      "instructions": _nav_instructions(co, instr)})
                        i0 = len(pts) - 1
                        seg_km = sum(_hav_km(a, b) for a, b in zip(line, line[1:]))
                        seg_secs = (seg_km * 1000) / mps if mps else 0
                        pts.extend(p[:2] for p in line[1:]); km += seg_km; secs_total += seg_secs
                        parts.append({"kind": "segment", "label": f"{c['name']} {c.get('ref', '')}".strip(), "i0": i0, "i1": len(pts) - 1,
                                      "km": round(seg_km, 2), "secs": seg_secs, "ext": False, "leg": leg})
                        i += 2
                        continue
                    i0 = len(pts) - 1
                    co, d, secs, instr = self.gh_route(pts[-1], s["point"], "car", instructions=True)
                    pts.extend(p[:2] for p in co[1:]); km += d / 1000; secs_total += secs
                    parts.append({"kind": "connector", "label": s["label"], "i0": i0, "i1": len(pts) - 1, "km": round(d / 1000, 2), "secs": secs, "ext": False, "leg": leg,
                                  "instructions": _nav_instructions(co, instr)})
                    i += 1

            route_through(stops + ([dest] if dest else []), "out")
            if r["out_and_back"] and (stops or dest):
                route_through(_reverse_stop_blocks(stops) + [{"point": meetup["point"], "label": meetup["label"]}], "back")
            route = {"points": pts, "parts": parts, "km": round(km, 1), "minutes": round(secs_total / 60)}
        return route

    def _visible_attendees(self, viewer, rid):
        return self.s.q("""SELECT a.user_id, a.rsvp, COALESCE(NULLIF(p.display_name, ''), u.username) AS display_name
                           FROM rt_attendees a JOIN users u ON u.id=a.user_id
                           LEFT JOIN rt_profiles p ON p.user_id=a.user_id
                           WHERE a.ride_id=? AND u.disabled=0 AND (a.user_id=? OR NOT EXISTS (
                               SELECT 1 FROM rt_blocks b WHERE (b.blocker=? AND b.blocked=a.user_id)
                                   OR (b.blocked=? AND b.blocker=a.user_id)))
                           ORDER BY a.user_id""", rid, viewer, viewer, viewer)

    def ride_view(self, viewer, rid, with_route=True):
        r = self._ride(viewer, rid)
        meetup = json.loads(r["meetup"])
        attendees = []
        for a in self._visible_attendees(viewer, rid):
            try:
                v = self.profile_view(viewer, a["user_id"])    # a non-discoverable, non-buddy rider is invisible to a
            except ApiError:                                   # prospective (not-yet-joined) viewer of an open ride; skip rather than 404 the whole page
                continue
            v.pop("home", None)      # a ride never exposes anyone's home
            entry = {**{k: v[k] for k in ("id", "username", "display_name", "bikes")}, "rsvp": a["rsvp"]}
            if a["rsvp"] == "yes":
                # Everyone on the ride sees how long each confirmed rider's own commute is -- never their home,
                # only the derived minutes -- so the group can see who's cutting it close. Requested by Salil
                # specifically for this: "that visibility pressure might help some of my chronically tardy friends."
                home_json = self._prof(a["user_id"])["home"]
                if home_json:
                    _, _, secs, _ = self.gh_route(json.loads(home_json)["point"], meetup["point"], "car")
                    entry["travel_minutes"] = round(secs / 60)
            attendees.append(entry)
        mine = bool(self.s.one("SELECT 1 FROM rt_attendees WHERE ride_id=? AND user_id=?", rid, viewer))
        pending = bool(self.s.one("SELECT 1 FROM rt_ride_requests WHERE ride_id=? AND user_id=?", rid, viewer))
        depart_at_epoch = _parse_depart_at(r["depart_at"]) if r["depart_at"] else None
        deferred = ["fuel stops"]
        if depart_at_epoch is None:
            deferred.append("timed-route weather (set a departure time on the ride to enable)")
        roads = _normalize_roads(json.loads(r["roads"]))
        stops = json.loads(r["stops"])
        by_id = {c["id"]: c for c in self.cands(r["organizer"])}   # roads were validated against the ORGANIZER's candidates at save time
        road_details = [{"id": e["id"], "flip": e["flip"], "name": by_id[e["id"]]["name"], "ref": by_id[e["id"]].get("ref", ""), "line": by_id[e["id"]]["line"]}
                         for e in roads if e["id"] in by_id]
        # Geometry for any twisty-road waypoint pair in stops, so the edit form can redraw the preserved line and
        # offer "swap start/end" without a second round trip -- keyed by road_id since a stop isn't a candidate id.
        stop_road_ids = {s["road_id"] for s in stops if s.get("road_id") is not None}
        stop_roads = {str(rid_): {"name": by_id[rid_]["name"], "ref": by_id[rid_].get("ref", ""), "line": by_id[rid_]["line"]}
                      for rid_ in stop_road_ids if rid_ in by_id}
        out = {"id": r["id"], "title": r["title"], "description": r["description"], "ride_type": r["ride_type"], "ride_type_note": RIDE_TYPES[r["ride_type"]].get("note"),
               "date": r["ride_date"], "depart_at": r["depart_at"], "organizer": r["organizer"], "meetup": meetup, "stops": stops,
               "roads": roads, "road_details": road_details, "stop_roads": stop_roads, "destination": json.loads(r["destination"]) if r["destination"] else None,
               "attendees": attendees, "coverage": self.coverage, "deferred": deferred, "guidelines": self.guidelines_view(viewer, rid),
               "visibility": r["visibility"], "require_approval": bool(r["require_approval"]), "slots": self._slots(rid, r["max_riders"]),
               "out_and_back": bool(r["out_and_back"]), "mine": mine, "pending": pending}
        if with_route:
            u = self.s.user(r["organizer"])
            route = self._group_route(r, u)
            if depart_at_epoch is not None:
                route["forecast"] = _sample_forecasts(_route_forecast_points(route, depart_at_epoch))
            out["group_route"] = route
            group_secs = sum(p.get("secs") or 0 for p in route.get("parts") or [])
            out["my_legs"] = self.my_legs(viewer, r, group_route_secs=group_secs, depart_at_epoch=depart_at_epoch)
        return out

    # ---------------------------------------------------------------- shared equipment
    def _equipment_item(self, rid, item_id):
        if not self.s.one("SELECT 1 FROM rt_ride_items WHERE ride_id=? AND id=?", rid, item_id):
            raise ApiError(404, "No such equipment item.")

    def _equipment_organizer(self, viewer, rid):
        if self._ride(viewer, rid)["organizer"] != viewer:
            raise ApiError(403, "Only the organizer manages the checklist.")

    def add_item(self, viewer, rid, kind, label="", qty_needed=1, critical=False, compat=""):
        with self.s.lock:
            self._equipment_organizer(viewer, rid)
            if kind not in ITEM_KINDS:
                raise ApiError(400, "Unknown equipment kind.")
            if not isinstance(label, str) or len(label) > 60:
                raise ApiError(400, "Equipment labels must be at most 60 characters.")
            label = label.strip()
            if kind == "custom" and not label:
                raise ApiError(400, "Custom equipment needs a label.")
            if type(qty_needed) is not int or not 1 <= qty_needed <= 10:
                raise ApiError(400, "Quantity needed must be a whole number from 1 to 10.")
            if not isinstance(compat, str):
                raise ApiError(400, "Compatibility must be text.")
            if type(critical) is not bool and not (type(critical) is int and critical in (0, 1)):
                raise ApiError(400, "Critical must be true or false.")
            cur = self.s.x("""INSERT INTO rt_ride_items(ride_id, kind, label, qty_needed, critical, compat, created)
                              VALUES(?,?,?,?,?,?,?)""", rid, kind, label, qty_needed, int(critical), compat.strip(), int(time.time()))
            return {"id": cur.lastrowid}

    def remove_item(self, viewer, rid, item_id):
        with self.s.lock:
            self._equipment_organizer(viewer, rid)
            self._equipment_item(rid, item_id)
            self.s.x("DELETE FROM rt_ride_items WHERE id=?", item_id)
        return {"ok": True}

    def _set_carrier(self, item_id, user_id, state, qty):
        self.s.x("""INSERT INTO rt_item_carriers(item_id, user_id, state, qty, updated) VALUES(?,?,?,?,?)
                    ON CONFLICT(item_id, user_id) DO UPDATE SET state=excluded.state,
                        qty=excluded.qty, updated=excluded.updated""", item_id, user_id, state, qty, int(time.time()))
        return {"ok": True}

    def offer(self, viewer, rid, item_id, qty=1):
        with self.s.lock:
            self._ride(viewer, rid)
            self._equipment_item(rid, item_id)
            attendee = self.s.one("SELECT rsvp FROM rt_attendees WHERE ride_id=? AND user_id=?", rid, viewer)
            if not attendee or attendee["rsvp"] == "no":   # _ride() also allows a non-member preview of an open ride
                raise ApiError(400, "Join the ride before offering equipment.")
            if type(qty) is not int or not 1 <= qty <= 2**63 - 1:
                raise ApiError(400, "Offer quantity must be a positive whole number.")
            return self._set_carrier(item_id, viewer, "offered", qty)

    def assign(self, viewer, rid, item_id, user_id):
        with self.s.lock:
            self._equipment_organizer(viewer, rid)
            self._equipment_item(rid, item_id)
            if type(user_id) is not int or not any(
                a["user_id"] == user_id and a["rsvp"] != "no" for a in self._visible_attendees(viewer, rid)
            ):
                raise ApiError(404, "No eligible rider.")
            return self._set_carrier(item_id, user_id, "assigned", 1)

    def respond(self, viewer, rid, item_id, state):
        with self.s.lock:
            self._ride(viewer, rid)
            self._equipment_item(rid, item_id)
            if state not in CARRIER_STATES[2:]:
                raise ApiError(400, "Response must be confirmed, declined or unavailable.")
            cur = self.s.x("UPDATE rt_item_carriers SET state=?, updated=? WHERE item_id=? AND user_id=?",
                           state, int(time.time()), item_id, viewer)
            if not cur.rowcount:
                raise ApiError(404, "You have no offer or assignment for this item.")
        return {"ok": True}

    def equipment_view(self, viewer, rid):
        with self.s.lock:
            self._ride(viewer, rid)
            attendees = self._visible_attendees(viewer, rid)
            items = self.s.q("SELECT id, kind, label, qty_needed, critical, compat FROM rt_ride_items WHERE ride_id=? ORDER BY id", rid)
            rows = self.s.q("""SELECT c.* FROM rt_item_carriers c JOIN rt_ride_items i ON i.id=c.item_id
                               WHERE i.ride_id=?""", rid)
        carriers = {(c["item_id"], c["user_id"]): c for c in rows}
        out = []
        for row in items:
            item = dict(row)
            item["critical"] = bool(item["critical"])
            item["carriers"] = []
            item["my_state"] = None
            covered = unconfirmed = 0
            for a in attendees:
                c = carriers.get((item["id"], a["user_id"]))
                if not c:
                    continue
                state, qty = c["state"], c["qty"]
                item["carriers"].append({"display_name": a["display_name"], "state": state, "qty": qty})
                if a["user_id"] == viewer:
                    item["my_state"] = state
                if state == "confirmed" and a["rsvp"] == "yes":
                    covered += qty
                if state in ("offered", "assigned"):
                    unconfirmed += qty
            if covered < item["qty_needed"]:
                status = "gap"
            elif covered == item["qty_needed"]:
                status = "ok"
            else:
                status = "backup" if item["critical"] else "redundant"
            out.append(dict(item, covered_qty=covered, unconfirmed_qty=unconfirmed, status=status))
        return {"items": out}

    def my_legs(self, viewer, r, group_route_secs=None, depart_at_epoch=None):
        """Approach and return legs from the VIEWER's own home only. Nobody else's home is ever read here.
        Weather samples the approach departure, meetup arrival, ride-end departure and home arrival, when the
        ride has a departure time; `group_route_secs` is the shared route's own duration, needed to know when
        the return leg starts (it is never guessed from distance alone).

        For a loop ride (no separate destination), also includes `return_retrace`: the approach leg reversed,
        for a rider who'd rather ride home the way they came than take the most direct route back. A ride with
        its own destination has no single obvious "way we came" from an arbitrary endpoint, so it isn't offered."""
        p = self._prof(viewer)
        if not p["home"]:
            return {"note": "Set a home in your profile to get your own approach and return legs."}
        home = json.loads(p["home"])["point"]; meetup = json.loads(r["meetup"])["point"]
        is_loop = not r["destination"]
        end = (json.loads(r["destination"]) if r["destination"] else json.loads(r["meetup"]))["point"]
        a_co, a_d, a_secs, a_instr = self.gh_route(home, meetup, "car", instructions=True)
        b_co, b_d, b_secs, b_instr = self.gh_route(end, home, "car", instructions=True)
        out = {"approach": {"points": [c[:2] for c in a_co], "km": round(a_d / 1000, 1), "minutes": round(a_secs / 60), "instructions": _nav_instructions(a_co, a_instr)},
               "return": {"points": [c[:2] for c in b_co], "km": round(b_d / 1000, 1), "minutes": round(b_secs / 60), "instructions": _nav_instructions(b_co, b_instr)}}
        if is_loop:
            # The exact reverse of the approach's own road, not a fresh route -- GraphHopper's turn-by-turn text for
            # one direction doesn't reliably apply to the other (one-way streets, which side a turn is on), so this
            # leg gets no per-turn instructions; the Ride tab falls back to its single "ride home" step for it.
            out["return_retrace"] = {"points": [c[:2] for c in reversed(a_co)], "km": round(a_d / 1000, 1), "minutes": round(a_secs / 60), "instructions": []}
        if depart_at_epoch is not None:
            leaves_home_at = depart_at_epoch - a_secs
            out["approach"]["forecast"] = _sample_forecasts([("leaves home", home, leaves_home_at), ("arrives at meetup", meetup, depart_at_epoch)])
            if group_route_secs is not None:
                ride_ends_at = depart_at_epoch + group_route_secs
                out["return"]["forecast"] = _sample_forecasts([("leaves group", end, ride_ends_at), ("arrives home", home, ride_ends_at + b_secs)])
                if is_loop:
                    out["return_retrace"]["forecast"] = _sample_forecasts([("leaves group", end, ride_ends_at), ("arrives home", home, ride_ends_at + a_secs)])
        return out

    def ride_gpx(self, viewer, rid, personal, retrace=False):
        r = self._ride(viewer, rid)
        route = self._group_route(r, self.s.user(r["organizer"]))
        if personal:
            legs = self.my_legs(viewer, r)
            if "approach" in legs:
                ap = legs["approach"]["points"]
                ret = legs["return_retrace"] if retrace and "return_retrace" in legs else legs["return"]
                rt = ret["points"]
                n0 = len(ap)
                pts = ap + route["points"] + rt
                parts = [{"kind": "connector", "label": "your approach", "i0": 0, "i1": n0 - 1, "km": legs["approach"]["km"], "ext": False}]
                parts += [dict(p, i0=p["i0"] + n0, i1=p["i1"] + n0) for p in route["parts"]]
                parts.append({"kind": "connector", "label": "your return", "i0": len(pts) - len(rt), "i1": len(pts) - 1, "km": ret["km"], "ext": False})
                route = {"points": pts, "parts": parts}
        return self.gpx(route, r["title"])
