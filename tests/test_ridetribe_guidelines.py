"""Ride guidelines: a rider's own profile defaults, copied into each ride they organize and editable from
there (organizer-only), per the operator's follow-up to the weather feature.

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


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_guidelines_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    riders = {}
    for name in ("alice", "bob"):
        c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
        riders[name] = c
    ids = {n: c.get("/api/rt/me")[1]["id"] for n, c in riders.items()}
    riders["alice"].post("/api/rt/buddy/request", {"id": ids["bob"]})
    riders["bob"].post("/api/rt/buddy/accept", {"id": ids["alice"]})
    yield m, riders, ids
    httpd.shutdown()


def test_meta_exposes_presets(rt):
    m, r, ids = rt
    st, meta = r["alice"].get("/api/rt/meta")
    assert st == 200 and len(meta["guideline_presets"]) == 4
    assert all(isinstance(x, str) and x for x in meta["guideline_presets"])


def test_profile_guidelines_round_trip_and_validate(rt):
    m, r, ids = rt
    a = r["alice"]
    st, me = a.post("/api/rt/profile", {"ride_guidelines": ["Ride staggered.", "  ", "Watch for deer at dusk."]})
    assert st == 200
    # blanks are dropped; order and text preserved
    assert me["ride_guidelines"] == ["Ride staggered.", "Watch for deer at dusk."]
    st, me2 = a.get("/api/rt/me")
    assert st == 200 and me2["ride_guidelines"] == ["Ride staggered.", "Watch for deer at dusk."]

    assert a.post("/api/rt/profile", {"ride_guidelines": "not a list"})[0] == 400
    assert a.post("/api/rt/profile", {"ride_guidelines": ["x" * 141]})[0] == 400
    assert a.post("/api/rt/profile", {"ride_guidelines": ["ok"] * 21})[0] == 400
    # someone else's profile never exposes it (self-only field, like grants_given)
    st, v = r["bob"].get(f"/api/rt/riders/{ids['alice']}")
    assert st == 200 and "ride_guidelines" not in v


def test_new_ride_seeds_from_organizer_profile_and_is_then_editable(rt):
    m, r, ids = rt
    a, b = r["alice"], r["bob"]
    a.post("/api/rt/profile", {"ride_guidelines": ["Ride staggered.", "Watch for deer at dusk."]})
    st, created = a.post("/api/rt/rides", {"title": "Seeded ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert st == 200
    rid = created["id"]
    st, v = a.get(f"/api/rt/rides/{rid}")
    assert st == 200
    texts = [g["text"] for g in v["guidelines"]]
    assert texts == ["Ride staggered.", "Watch for deer at dusk."]

    # editing the ride afterward doesn't touch the organizer's saved profile defaults
    a.post("/api/rt/rides/guidelines", {"ride": rid, "text": "Tail gunner keeps an eye on the back of the group."})
    gid = next(g["id"] for g in a.get(f"/api/rt/rides/{rid}")[1]["guidelines"] if g["text"].startswith("Tail"))
    a.post("/api/rt/rides/guidelines/delete", {"ride": rid, "id": v["guidelines"][0]["id"]})
    st, v2 = a.get(f"/api/rt/rides/{rid}")
    assert st == 200 and [g["text"] for g in v2["guidelines"]] == ["Watch for deer at dusk.", "Tail gunner keeps an eye on the back of the group."]
    assert a.get("/api/rt/me")[1]["ride_guidelines"] == ["Ride staggered.", "Watch for deer at dusk."]

    # a second ride created afterward still gets the untouched profile defaults, not the first ride's edits
    st, created2 = a.post("/api/rt/rides", {"title": "Second ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    st, v3 = a.get(f"/api/rt/rides/{created2['id']}")
    assert [g["text"] for g in v3["guidelines"]] == ["Ride staggered.", "Watch for deer at dusk."]

    # any invited attendee can see the ride's guidelines, not only the organizer
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    st, vb = b.get(f"/api/rt/rides/{rid}")
    assert st == 200 and [g["text"] for g in vb["guidelines"]] == ["Watch for deer at dusk.", "Tail gunner keeps an eye on the back of the group."]


def test_only_organizer_can_edit_ride_guidelines(rt):
    m, r, ids = rt
    a, b = r["alice"], r["bob"]
    st, created = a.post("/api/rt/rides", {"title": "Alice only", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    assert b.post("/api/rt/rides/guidelines", {"ride": rid, "text": "Hijacked"})[0] == 403
    st, item = a.post("/api/rt/rides/guidelines", {"ride": rid, "text": "Alice's rule"})
    assert st == 200
    assert b.post("/api/rt/rides/guidelines/delete", {"ride": rid, "id": item["id"]})[0] == 403


def test_ride_guideline_validation_and_cap(rt):
    m, r, ids = rt
    a = r["alice"]
    st, created = a.post("/api/rt/rides", {"title": "Caps test", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    assert a.post("/api/rt/rides/guidelines", {"ride": rid, "text": "   "})[0] == 400
    assert a.post("/api/rt/rides/guidelines", {"ride": rid, "text": "x" * 141})[0] == 400
    assert a.post("/api/rt/rides/guidelines/delete", {"ride": rid, "id": 999999})[0] == 404


def test_deleting_a_ride_removes_its_guidelines(rt):
    m, r, ids = rt
    a = r["alice"]
    a.post("/api/rt/profile", {"ride_guidelines": ["Solo defaults."]})
    st, created = a.post("/api/rt/rides", {"title": "To delete", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    assert a.post("/api/rt/rides/delete", {"ride": rid})[0] == 200
    assert a.get(f"/api/rt/rides/{rid}")[0] == 404
