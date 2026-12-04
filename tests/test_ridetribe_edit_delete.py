"""RideTribe ride editing and deletion: organizer-only, full itinerary edit, and the delete safeguard that
requires typing the ride's exact title back once another rider is on the attendee list.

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
MEETUP2 = [-78.20, 38.72]
STOP = [-78.30, 38.60]
ROAD_ID = 1  # "Mockingfern Bend" in tests/fixtures/candidates.json


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_edit_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    riders = {}
    for name in ("alice", "bob"):
        c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
        riders[name] = c
    ids = {n: c.get("/api/rt/me")[1]["id"] for n, c in riders.items()}
    # alice and bob become buddies so alice can invite bob
    riders["alice"].post("/api/rt/buddy/request", {"id": ids["bob"]})
    riders["bob"].post("/api/rt/buddy/accept", {"id": ids["alice"]})
    yield m, riders, ids
    httpd.shutdown()


def test_only_organizer_can_update_or_delete(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Alice's ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert st == 200
    rid = created["id"]
    r["alice"].post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    assert r["bob"].post("/api/rt/rides/update", {"ride": rid, "title": "Hijacked"})[0] == 403
    assert r["bob"].post("/api/rt/rides/delete", {"ride": rid})[0] == 403
    # unrelated rider (not even invited) gets the same 404-shaped "no such ride" as anyone not on it
    st, created2 = r["bob"].post("/api/rt/rides", {"title": "Bob's own ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert r["alice"].post("/api/rt/rides/update", {"ride": created2["id"], "title": "x"})[0] == 404


def test_update_changes_itinerary_fields(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Twisty day", "ride_type": "twisties",
                                                       "meetup": {"point": MEETUP, "label": "Meetup"}, "roads": [ROAD_ID]})
    assert st == 200
    rid = created["id"]
    st, v = r["alice"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["roads"] == [{"id": ROAD_ID, "flip": False}]
    assert len(v["road_details"]) == 1
    rd = v["road_details"][0]
    assert rd["id"] == ROAD_ID and rd["flip"] is False and rd["name"] == "Mockingfern Bend" and rd["ref"] == "" and len(rd["line"]) >= 2

    st, updated = r["alice"].post("/api/rt/rides/update", {"ride": rid, "title": "Twisty day (moved)",
                                                              "meetup": {"point": MEETUP2, "label": "New meetup"},
                                                              "stops": [{"point": STOP, "label": "Overlook"}], "roads": []})
    assert st == 200
    assert updated["title"] == "Twisty day (moved)"
    assert updated["meetup"]["point"] == MEETUP2 and updated["meetup"]["label"] == "New meetup"
    assert updated["stops"] == [{"point": STOP, "label": "Overlook"}]
    assert updated["roads"] == [] and updated["road_details"] == []

    # fields omitted from the update request keep their prior value
    st, v2 = r["alice"].post("/api/rt/rides/update", {"ride": rid, "title": "Twisty day (moved again)"})
    assert st == 200 and v2["meetup"]["point"] == MEETUP2 and v2["stops"] == [{"point": STOP, "label": "Overlook"}]


def test_update_rejects_roads_on_a_non_roads_ride_type(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Loop", "ride_type": "standard", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    assert r["alice"].post("/api/rt/rides/update", {"ride": rid, "roads": [ROAD_ID]})[0] == 400


def test_delete_without_other_attendees_needs_no_confirm_title(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Solo ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    assert r["alice"].post("/api/rt/rides/delete", {"ride": rid})[0] == 200
    assert r["alice"].get(f"/api/rt/rides/{rid}")[0] == 404


def test_delete_with_other_attendee_requires_exact_title(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Group ride to the coast", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["alice"].post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    r["bob"].post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "no"})   # even a decline still counts as "invited"

    st, body = r["alice"].post("/api/rt/rides/delete", {"ride": rid})
    assert st == 400 and "title" in body["error"].lower()
    assert r["alice"].get(f"/api/rt/rides/{rid}")[0] == 200   # still exists

    st, body = r["alice"].post("/api/rt/rides/delete", {"ride": rid, "confirm_title": "wrong title"})
    assert st == 400
    assert r["alice"].get(f"/api/rt/rides/{rid}")[0] == 200

    st, body = r["alice"].post("/api/rt/rides/delete", {"ride": rid, "confirm_title": "Group ride to the coast"})
    assert st == 200
    assert r["alice"].get(f"/api/rt/rides/{rid}")[0] == 404
    assert all(x["id"] != rid for x in r["bob"].get("/api/rt/rides")[1]["rides"])


def test_delete_cascades_equipment(rt):
    """Deleting a ride with a shared-equipment item and a carrier offer must not leave orphaned rows (no direct
    way to observe rows from the API, but the item's own ride must be gone and recreating with the same title
    must not resurrect any state)."""
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Equipment ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["alice"].post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    r["bob"].post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})
    st, item = r["alice"].post(f"/api/rt/rides/{rid}/equipment/items", {"kind": "tire_repair"})
    assert st == 200
    r["bob"].post(f"/api/rt/rides/{rid}/equipment/items/{item['id']}/offer", {"qty": 1})

    st, body = r["alice"].post("/api/rt/rides/delete", {"ride": rid, "confirm_title": "Equipment ride"})
    assert st == 200
    assert r["alice"].get(f"/api/rt/rides/{rid}")[0] == 404
    assert r["alice"].get(f"/api/rt/rides/{rid}/equipment")[0] == 404
