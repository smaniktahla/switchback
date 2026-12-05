""""Time to go!" departure-reminder push notifications. A rider who's RSVP'd yes to a ride with a departure
time gets exactly one push, timed to their own home-to-meetup travel time plus their own buffer, counted back
from the ride's depart_at -- never before that moment, never twice, and never at all without a push
subscription or a home set.

Author: Claude (Claude Code on AI1). GraphHopper is stubbed with straight lines, same as test_ridetribe.py.
send_push is stubbed too: real Web Push delivery (VAPID signing, payload encryption, actual browser push
subscriptions) isn't exercised here, only the scheduling logic that decides when and to whom to call it.
"""
import calendar
import importlib.util
import math
import os
import sys
import tempfile
import threading
import time as time_mod
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_accounts import Client  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app"
PW = "correct horse battery"
HOME = [-77.10, 38.90]
MEETUP = [-78.10, 38.70]
DEPART_AT = "2026-12-10T09:00:00Z"
DEPART_EPOCH = calendar.timegm(time_mod.strptime(DEPART_AT, "%Y-%m-%dT%H:%M:%SZ"))  # computed independently, not copied


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None  # 20 m/s ~ 72 km/h


def _subscription(n=1):
    return {"endpoint": f"https://push.example/ep{n}", "keys": {"p256dh": f"p256dh{n}", "auth": f"auth{n}"}}


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_push_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    yield m, port
    httpd.shutdown()


def _client(port, name):
    c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
    return c


def test_meta_exposes_a_vapid_public_key(rt):
    m, port = rt
    a = _client(port, "metacheck")
    st, meta = a.get("/api/rt/meta")
    assert st == 200 and isinstance(meta["vapid_public_key"], str) and len(meta["vapid_public_key"]) > 20


def test_push_subscribe_validates_shape_and_round_trips(rt):
    m, port = rt
    a = _client(port, "subcheck")
    assert a.post("/api/rt/push/subscribe", {"subscription": {"endpoint": "", "keys": {}}})[0] == 400
    assert a.post("/api/rt/push/subscribe", {"subscription": {"endpoint": "https://push.example/x", "keys": {"p256dh": "k"}}})[0] == 400
    st, _ = a.post("/api/rt/push/subscribe", {"subscription": _subscription(1)})
    assert st == 200
    st, me = a.get("/api/rt/me")
    assert st == 200 and me["push_subscribed"] is True
    st, _ = a.post("/api/rt/push/unsubscribe", {"endpoint": _subscription(1)["endpoint"]})
    assert st == 200
    st, me2 = a.get("/api/rt/me")
    assert me2["push_subscribed"] is False


def test_notification_fires_once_at_the_right_time_not_before(rt):
    m, port = rt
    a = _client(port, "tick1")
    a.post("/api/rt/profile", {"home": {"point": HOME, "label": "Home"}})
    a.post("/api/rt/push/subscribe", {"subscription": _subscription(2)})
    st, ride = a.post("/api/rt/rides", {"title": "Tick ride", "meetup": {"point": MEETUP, "label": "Meetup"}, "depart_at": DEPART_AT})
    assert st == 200; rid = ride["id"]

    sent = []
    m.RT.send_push = lambda sub, payload: sent.append((sub, payload))

    travel_secs = math.hypot(MEETUP[0] - HOME[0], MEETUP[1] - HOME[1]) * 100000 / 20
    buffer_secs = 10 * 60  # DEFAULT_DEPARTURE_BUFFER_MIN
    notify_at = DEPART_EPOCH - travel_secs - buffer_secs

    m.RT.check_departure_notifications(now_epoch=int(notify_at) - 60)   # a minute early: not yet
    assert sent == []
    row = m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid)
    assert row is not None and row["sent_at"] is None   # cached, but not due yet

    m.RT.check_departure_notifications(now_epoch=int(notify_at) + 1)    # now it's due
    assert len(sent) == 1
    assert sent[0][0]["endpoint"] == _subscription(2)["endpoint"]
    assert "Tick ride" in sent[0][1]["body"]

    m.RT.check_departure_notifications(now_epoch=int(notify_at) + 120)  # a later tick: never sent twice
    assert len(sent) == 1


def test_no_notification_without_home_or_without_a_subscription(rt):
    m, port = rt
    a = _client(port, "nohome")
    b = _client(port, "nosub")
    b.post("/api/rt/profile", {"home": {"point": HOME, "label": "Home"}})
    st, ride = a.post("/api/rt/rides", {"title": "No home ride", "meetup": {"point": MEETUP, "label": "Meetup"}, "depart_at": DEPART_AT})
    rid = ride["id"]
    bid = b.get("/api/rt/me")[1]["id"]
    a.post("/api/rt/buddy/request", {"id": bid}); b.post("/api/rt/buddy/accept", {"id": a.get("/api/rt/me")[1]["id"]})
    a.post("/api/rt/rides/invite", {"ride": rid, "id": bid})
    b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})

    sent = []
    m.RT.send_push = lambda sub, payload: sent.append((sub, payload))
    m.RT.check_departure_notifications(now_epoch=int(DEPART_EPOCH) - 60)   # well past any reasonable notify_at, still before departure
    assert sent == []   # organizer (a) has no home; b has a home but never subscribed to push
    assert m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=? AND user_id=?", rid, bid) is not None


def test_rsvp_away_from_yes_clears_the_pending_notification(rt):
    m, port = rt
    a = _client(port, "rsvpclear")
    a.post("/api/rt/profile", {"home": {"point": HOME, "label": "Home"}})
    a.post("/api/rt/push/subscribe", {"subscription": _subscription(3)})
    st, ride = a.post("/api/rt/rides", {"title": "RSVP ride", "meetup": {"point": MEETUP, "label": "Meetup"}, "depart_at": DEPART_AT})
    rid = ride["id"]

    m.RT.check_departure_notifications(now_epoch=int(DEPART_EPOCH) - 7200)   # not due, but caches a row
    assert m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid) is not None

    a.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "maybe"})
    assert m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid) is None

    sent = []
    m.RT.send_push = lambda sub, payload: sent.append((sub, payload))
    m.RT.check_departure_notifications(now_epoch=DEPART_EPOCH)   # organizer is "maybe" now -- no push owed
    assert sent == []


def test_ride_timing_change_invalidates_the_cached_notification(rt):
    m, port = rt
    a = _client(port, "timingchange")
    a.post("/api/rt/profile", {"home": {"point": HOME, "label": "Home"}})
    a.post("/api/rt/push/subscribe", {"subscription": _subscription(4)})
    st, ride = a.post("/api/rt/rides", {"title": "Timing ride", "meetup": {"point": MEETUP, "label": "Meetup"}, "depart_at": DEPART_AT})
    rid = ride["id"]
    m.RT.check_departure_notifications(now_epoch=int(DEPART_EPOCH) - 7200)
    before = m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid)
    assert before is not None

    a.post("/api/rt/rides/update", {"ride": rid, "depart_at": "2026-12-11T09:00:00Z"})
    assert m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid) is None


def test_profile_home_change_invalidates_pending_notifications_across_rides(rt):
    m, port = rt
    a = _client(port, "homechange")
    a.post("/api/rt/profile", {"home": {"point": HOME, "label": "Home"}})
    a.post("/api/rt/push/subscribe", {"subscription": _subscription(5)})
    st, ride = a.post("/api/rt/rides", {"title": "Home change ride", "meetup": {"point": MEETUP, "label": "Meetup"}, "depart_at": DEPART_AT})
    rid = ride["id"]
    m.RT.check_departure_notifications(now_epoch=int(DEPART_EPOCH) - 7200)
    assert m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid) is not None

    a.post("/api/rt/profile", {"home": {"point": [-77.50, 39.00], "label": "New home"}})
    assert m.RT.s.one("SELECT * FROM rt_departure_notify WHERE ride_id=?", rid) is None
