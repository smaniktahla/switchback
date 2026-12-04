"""Any attendee who's RSVP'd yes or maybe can suggest a waypoint; it sits in a pending queue only the organizer
can see and act on, and never touches the real itinerary until approved.

Author: Claude (Claude Code on AI1). GraphHopper is stubbed with straight lines, same as test_ridetribe.py.
"""
import importlib.util
import math
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_accounts import Client  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app"
PW = "correct horse battery"
MEETUP = [-78.10, 38.70]
SUGGESTED = [-78.20, 38.75]


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_wp_suggestions_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    riders = {}
    for name in ("alice", "bob", "carol"):
        c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
        riders[name] = c
    ids = {n: c.get("/api/rt/me")[1]["id"] for n, c in riders.items()}
    riders["alice"].post("/api/rt/buddy/request", {"id": ids["bob"]})
    riders["bob"].post("/api/rt/buddy/accept", {"id": ids["alice"]})
    riders["alice"].post("/api/rt/buddy/request", {"id": ids["carol"]})
    riders["carol"].post("/api/rt/buddy/accept", {"id": ids["alice"]})
    yield m, riders, ids
    httpd.shutdown()


def _new_ride(a, title="Suggestable ride"):
    st, created = a.post("/api/rt/rides", {"title": title, "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert st == 200
    return created["id"]


def test_only_yes_or_maybe_attendees_can_suggest(rt):
    m, r, ids = rt
    a, b, c = r["alice"], r["bob"], r["carol"]
    rid = _new_ride(a)
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["carol"]})
    # bob never responded (still "invited") -- can't suggest
    assert b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "Lunch stop"})[0] == 403
    b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "maybe"})
    st, res = b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "Lunch stop"})
    assert st == 200
    # carol declined -- can't suggest either
    c.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "no"})
    assert c.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "x"})[0] == 403
    # a stranger entirely can't either (private ride, not even visible)
    st, created2 = c.post("/api/rt/rides", {"title": "Carol's own", "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert a.post("/api/rt/rides/waypoints/suggest", {"ride": created2["id"], "point": SUGGESTED, "label": "x"})[0] == 404


def test_suggestion_does_not_touch_the_real_itinerary_until_approved(rt):
    m, r, ids = rt
    a, b = r["alice"], r["bob"]
    rid = _new_ride(a)
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})
    b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "Overlook"})
    st, v = a.get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["stops"] == []   # not added yet

    # only the organizer can see or act on the queue
    assert b.get(f"/api/rt/rides/{rid}/waypoint-suggestions")[0] == 403
    st, body = a.get(f"/api/rt/rides/{rid}/waypoint-suggestions")
    assert st == 200 and len(body["suggestions"]) == 1
    sug = body["suggestions"][0]
    assert sug["label"] == "Overlook" and sug["point"] == SUGGESTED and sug["suggested_by"] == "bob"

    st, v2 = a.post("/api/rt/rides/waypoints/approve", {"ride": rid, "id": sug["id"]})
    assert st == 200
    assert v2["stops"] == [{"point": SUGGESTED, "label": "Overlook"}]
    assert a.get(f"/api/rt/rides/{rid}/waypoint-suggestions")[1]["suggestions"] == []


def test_declining_drops_it_without_touching_stops(rt):
    m, r, ids = rt
    a, b = r["alice"], r["bob"]
    rid = _new_ride(a)
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})
    st, res = b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "Nah"})
    assert a.post("/api/rt/rides/waypoints/decline", {"ride": rid, "id": res["id"]})[0] == 200
    st, v = a.get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["stops"] == []
    assert a.get(f"/api/rt/rides/{rid}/waypoint-suggestions")[1]["suggestions"] == []


def test_suggestion_cap_per_ride(rt):
    m, r, ids = rt
    a, b = r["alice"], r["bob"]
    rid = _new_ride(a)
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})
    for i in range(20):
        st, _ = b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": f"Stop {i}"})
        assert st == 200
    assert b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "One too many"})[0] == 400


def test_deleting_a_ride_clears_its_suggestions(rt):
    m, r, ids = rt
    a, b = r["alice"], r["bob"]
    rid = _new_ride(a, "To delete")
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})
    b.post("/api/rt/rides/waypoints/suggest", {"ride": rid, "point": SUGGESTED, "label": "x"})
    assert a.post("/api/rt/rides/delete", {"ride": rid, "confirm_title": "To delete"})[0] == 200
