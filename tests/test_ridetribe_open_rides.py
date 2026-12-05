"""Open rides: visible to any registered (signed-in) rider, not just buddies/invitees -- "hey I'm organizing a
ride, if anyone's interested they can join" -- with a slot cap and an optional organizer-approval step. A private
ride (the default) behaves exactly as before: invite-only, invisible to anyone not on it.

Author: Claude (Claude Code on AI1). GraphHopper is stubbed with straight lines, same as test_ridetribe.py.
"""
import base64
import io
import importlib.util
import math
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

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
    spec = importlib.util.spec_from_file_location("server_rt_open_rides_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    riders = {}
    for name in ("alice", "bob", "carol", "dave"):
        c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
        riders[name] = c
    ids = {n: c.get("/api/rt/me")[1]["id"] for n, c in riders.items()}
    yield m, riders, ids
    httpd.shutdown()


def test_open_ride_card_shows_visible_organizer_and_group_route(rt):
    _, riders, _ = rt
    organizer, viewer = riders["alice"], riders["bob"]
    photo = io.BytesIO()
    Image.new("RGB", (12, 12), "red").save(photo, "JPEG")
    assert organizer.post("/api/rt/avatar", {"image": base64.b64encode(photo.getvalue()).decode()})[0] == 200
    assert organizer.post("/api/rt/profile", {"years_riding": 12, "discoverable": True, "styles": ["scenic"]})[0] == 200
    assert organizer.post("/api/rt/bikes", {"category": "touring", "make_model": "Private model"})[0] == 200
    assert organizer.post("/api/rt/bikes", {"category": "touring"})[0] == 200
    status, created = organizer.post("/api/rt/rides", {
        "title": "Preview test", "ride_type": "standard", "visibility": "open", "date": "2030-01-02",
        "depart_at": "2030-01-02T15:00:00Z", "meetup": {"point": MEETUP, "label": "Meetup"},
        "destination": {"point": [-77.2, 38.6], "label": "Destination"},
    })
    assert status == 200
    rid = created["id"]

    def listing_row():
        return next(r for r in viewer.get("/api/rt/rides/open")[1]["rides"] if r["id"] == rid)

    row = listing_row()
    assert row["date"] == "2030-01-02"
    assert row["depart_at"] == "2030-01-02T15:00:00Z"
    assert row["organizer_years_riding"] == 12
    assert row["organizer_styles"] == ["scenic"]
    assert row["organizer_bike_categories"] == ["touring"]
    assert "Private model" not in str(row)
    assert viewer.get(row["organizer_avatar_url"])[0] == 200
    preview = f"/api/rt/rides/{rid}/preview"
    status, geometry = viewer.get(preview)
    assert status == 200
    assert geometry == {"points": [MEETUP, [-77.2, 38.6]]}
    assert Client(viewer.port).get(preview)[0] == 401

    organizer.post("/api/rt/profile", {"discoverable": False})
    row = listing_row()
    assert row["organizer_avatar_url"] is None
    assert row["organizer_years_riding"] is None
    assert row["organizer_styles"] == []
    assert row["organizer_bike_categories"] == []


def test_private_ride_invisible_to_a_stranger(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Private ride", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    assert r["bob"].get(f"/api/rt/rides/{rid}")[0] == 404
    assert r["bob"].get(f"/api/rt/rides/{rid}/preview")[0] == 404
    assert r["bob"].post("/api/rt/rides/join", {"ride": rid})[0] == 404
    # not in the open-rides listing either
    assert rid not in [x["id"] for x in r["bob"].get("/api/rt/rides/open")[1]["rides"]]


def test_ride_description_follows_ride_visibility_and_can_be_edited(rt):
    _, riders, _ = rt
    organizer, viewer = riders["alice"], riders["bob"]
    description = "Ride out to Shenandoah.\nLunch in Culpeper, then head back."
    status, created = organizer.post("/api/rt/rides", {
        "title": "Lunch ride", "description": description,
        "meetup": {"point": MEETUP, "label": "Meetup"},
    })
    assert status == 200
    rid = created["id"]
    url = f"/api/rt/rides/{rid}?route=0"
    assert viewer.get(url)[0] == 404

    def listing():
        return {ride["id"]: ride for ride in viewer.get("/api/rt/rides/open")[1]["rides"]}

    assert rid not in listing()
    update = "/api/rt/rides/update"
    assert organizer.post(update, {"ride": rid, "visibility": "open"})[0] == 200
    assert listing()[rid]["description"] == description
    assert viewer.get(url)[1]["description"] == description
    assert organizer.post(update, {"ride": rid, "description": "x" * 1001})[0] == 400
    assert organizer.post(update, {"ride": rid, "description": "Meet at noon."})[0] == 200
    assert listing()[rid]["description"] == "Meet at noon."
    assert organizer.post(update, {"ride": rid, "description": ""})[0] == 200
    assert viewer.get(url)[1]["description"] == ""


def test_open_ride_visible_and_self_joinable_without_approval(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Open twisties", "visibility": "open", "max_riders": 2,
                                                       "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert st == 200
    rid = created["id"]
    st, listing = r["bob"].get("/api/rt/rides/open")
    assert st == 200
    row = next(x for x in listing["rides"] if x["id"] == rid)
    assert row["title"] == "Open twisties" and row["slots"] == {"filled": 1, "max": 2, "available": 1} and not row["mine"]

    st, v = r["bob"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["mine"] is False and v["slots"]["available"] == 1

    st, res = r["bob"].post("/api/rt/rides/join", {"ride": rid})
    assert st == 200 and res["status"] == "joined"
    st, v2 = r["bob"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v2["mine"] is True and v2["slots"] == {"filled": 2, "max": 2, "available": 0}

    # already on it
    assert r["bob"].post("/api/rt/rides/join", {"ride": rid})[0] == 400
    # full now
    assert r["carol"].post("/api/rt/rides/join", {"ride": rid})[0] == 400


def test_open_ride_with_approval_goes_to_a_pending_request(rt):
    """Uses dave, a total stranger to alice (no buddy relationship, no shared ride, not discoverable) --
    the exact case that must still surface in the organizer's requests list."""
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Curated ride", "visibility": "open", "require_approval": True,
                                                       "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    assert r["alice"].get("/api/rt/riders/" + str(ids["dave"]))[0] == 404   # not discoverable, confirms dave is a real stranger
    st, res = r["dave"].post("/api/rt/rides/join", {"ride": rid})
    assert st == 200 and res["status"] == "pending"
    st, v = r["dave"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["mine"] is False and v["pending"] is True
    # not added as an attendee yet
    assert all(a["id"] != ids["dave"] for a in v["attendees"])

    # only the organizer can see/act on requests
    assert r["dave"].get(f"/api/rt/rides/{rid}/requests")[0] == 403
    st, reqs = r["alice"].get(f"/api/rt/rides/{rid}/requests")
    assert st == 200 and len(reqs["requests"]) == 1 and reqs["requests"][0]["id"] == ids["dave"]
    # the pending-request exception is one-directional and organizer-only: a third rider still can't see dave
    assert r["bob"].get("/api/rt/riders/" + str(ids["dave"]))[0] == 404
    # the exception is one-directional: it doesn't make the organizer (alice) visible to the requester (dave)
    assert r["dave"].get("/api/rt/riders/" + str(ids["alice"]))[0] == 404

    st, v2 = r["alice"].post("/api/rt/rides/requests/approve", {"ride": rid, "id": ids["dave"]})
    assert st == 200 and v2 == {"ok": True}
    st, v3 = r["dave"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v3["mine"] is True and v3["pending"] is False
    assert r["alice"].get(f"/api/rt/rides/{rid}/requests")[1]["requests"] == []


def test_declined_request_is_not_added_and_can_be_retried(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Curated ride 2", "visibility": "open", "require_approval": True,
                                                       "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["carol"].post("/api/rt/rides/join", {"ride": rid})
    st, res = r["alice"].post("/api/rt/rides/requests/decline", {"ride": rid, "id": ids["carol"]})
    assert st == 200
    st, v = r["carol"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["mine"] is False and v["pending"] is False
    # can ask again later
    st, res2 = r["carol"].post("/api/rt/rides/join", {"ride": rid})
    assert st == 200 and res2["status"] == "pending"


def test_slot_cap_enforced_at_approval_time_too(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Tight ride", "visibility": "open", "require_approval": True,
                                                       "max_riders": 2, "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["bob"].post("/api/rt/rides/join", {"ride": rid})
    r["carol"].post("/api/rt/rides/join", {"ride": rid})
    r["alice"].post("/api/rt/rides/requests/approve", {"ride": rid, "id": ids["bob"]})   # fills the 2nd (of 2) slots
    assert r["alice"].post("/api/rt/rides/requests/approve", {"ride": rid, "id": ids["carol"]})[0] == 400


def test_blocked_rider_cannot_see_or_join(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Blockable ride", "visibility": "open", "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["alice"].post("/api/rt/block", {"id": ids["dave"]})
    assert r["dave"].get(f"/api/rt/rides/{rid}")[0] == 404
    assert r["dave"].post("/api/rt/rides/join", {"ride": rid})[0] == 404
    assert rid not in [x["id"] for x in r["dave"].get("/api/rt/rides/open")[1]["rides"]]


def test_invite_supersedes_a_pending_request(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Buddy supersede", "visibility": "open", "require_approval": True,
                                                       "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["alice"].post("/api/rt/buddy/request", {"id": ids["bob"]})
    r["bob"].post("/api/rt/buddy/accept", {"id": ids["alice"]})
    r["bob"].post("/api/rt/rides/join", {"ride": rid})
    assert len(r["alice"].get(f"/api/rt/rides/{rid}/requests")[1]["requests"]) == 1
    r["alice"].post("/api/rt/rides/invite", {"ride": rid, "id": ids["bob"]})
    assert r["alice"].get(f"/api/rt/rides/{rid}/requests")[1]["requests"] == []
    st, v = r["bob"].get(f"/api/rt/rides/{rid}")
    assert st == 200 and v["mine"] is True


def test_deleting_a_ride_clears_its_pending_requests(rt):
    m, r, ids = rt
    st, created = r["alice"].post("/api/rt/rides", {"title": "Deletable open ride", "visibility": "open", "require_approval": True,
                                                       "meetup": {"point": MEETUP, "label": "Meetup"}})
    rid = created["id"]
    r["bob"].post("/api/rt/rides/join", {"ride": rid})
    assert r["alice"].post("/api/rt/rides/delete", {"ride": rid})[0] == 200
    assert r["bob"].get(f"/api/rt/rides/{rid}")[0] == 404
