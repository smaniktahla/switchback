"""Shared equipment API coverage using the RideTribe fixture and its fake_gh stub.

Author: Codex.
"""

import pytest

from test_ridetribe import Client, HOME_B, MEETUP, PW, rt  # noqa: F401


@pytest.fixture(scope="module")
def group(rt):
    server, riders, ids = rt
    a = riders["alice"]
    erin = Client(a.port)
    assert erin.post("/api/rt/signup", {"username": "erin", "password": PW})[0] == 200
    riders["erin"] = erin
    ids["erin"] = erin.get("/api/rt/me")[1]["id"]
    for name in ("bob", "carol", "dave", "erin"):
        assert a.post("/api/rt/buddy/request", {"id": ids[name]})[0] == 200
        assert riders[name].post("/api/rt/buddy/accept", {"id": ids["alice"]})[0] == 200
    assert riders["bob"].post("/api/rt/profile", {"display_name": "Bob", "home": {"point": HOME_B}})[0] == 200
    assert riders["bob"].post("/api/rt/bikes", {"category": "naked", "make_model": "MT-09"})[0] == 200
    return server, riders, ids


@pytest.fixture
def ride(group):
    _, riders, ids = group
    a = riders["alice"]
    status, body = a.post("/api/rt/rides", {"ride_type": "scenic", "meetup": {"point": MEETUP}})
    assert status == 200
    rid = body["id"]
    for name in ("bob", "carol", "dave"):
        assert a.post("/api/rt/rides/invite", {"ride": rid, "id": ids[name]})[0] == 200
        assert riders[name].post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})[0] == 200
    return rid, f"/api/rt/rides/{rid}/equipment"


def add(client, path, kind, **fields):
    status, body = client.post(f"{path}/items", {"kind": kind, **fields})
    assert status == 200
    return f"{path}/items/{body['id']}", body["id"]


def items(client, path):
    status, body = client.get(path)
    assert status == 200
    return {item["kind"]: item for item in body["items"]}


def confirm(client, item):
    assert client.post(f"{item}/offer")[0] == 200
    assert client.post(f"{item}/respond", {"state": "confirmed"})[0] == 200


def assert_private(value):
    if isinstance(value, dict):
        assert not value.keys() & {"home", "lat", "lon", "user_id", "user_ids", "make_model", "organizer", "point"}
        for child in value.values():
            assert_private(child)
    elif isinstance(value, list):
        for child in value:
            assert_private(child)


def test_checklist_coverage_and_privacy(group, ride):
    _, riders, ids = group
    a, b, c, d = (riders[name] for name in ("alice", "bob", "carol", "dave"))
    rid, path = ride
    inflator, _ = add(a, path, "inflator", compat="Schrader")
    first_aid, _ = add(a, path, "first_aid", critical=True)
    tools, _ = add(a, path, "tools")
    for client, item in ((d, inflator), (c, inflator), (c, first_aid), (b, first_aid)):
        confirm(client, item)
    assert a.post(f"{tools}/assign", {"user_id": ids["bob"]})[0] == 200
    assert c.post(f"{tools}/offer", {"qty": 2})[0] == 200

    status, body = a.get(path)
    assert status == 200
    assert_private(body)
    view = {item["kind"]: item for item in body["items"]}
    assert view["inflator"]["status"] == "redundant"
    assert view["inflator"]["compat"] == "Schrader"
    assert view["inflator"]["carriers"] == [
        {"display_name": "carol", "state": "confirmed", "qty": 1},
        {"display_name": "dave", "state": "confirmed", "qty": 1},
    ]
    assert view["first_aid"]["status"] == "backup"
    assert view["first_aid"]["covered_qty"] == 2
    assert view["tools"]["status"] == "gap"
    assert view["tools"]["covered_qty"] == 0
    assert view["tools"]["unconfirmed_qty"] == 3

    assert c.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "maybe"})[0] == 200
    assert items(a, path)["inflator"]["status"] == "ok"
    assert c.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})[0] == 200
    assert items(a, path)["inflator"]["status"] == "redundant"
    assert c.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "no"})[0] == 200
    updated = items(a, path)
    assert updated["inflator"]["status"] == "ok"
    assert updated["first_aid"]["status"] == "ok"
    assert updated["tools"]["unconfirmed_qty"] == 1
    assert all(carrier["display_name"] != "carol" for item in updated.values() for carrier in item["carriers"])
    assert c.post(f"{tools}/offer")[0] == 400
    assert a.post(f"{tools}/assign", {"user_id": ids["carol"]})[0] == 404


def test_access_and_responses_are_ride_and_rider_scoped(group, ride):
    _, riders, ids = group
    a, b, c, e = (riders[name] for name in ("alice", "bob", "carol", "erin"))
    _, path = ride
    item, item_id = add(a, path, "water")
    assert e.get(path)[0] == 404
    for endpoint in (f"{path}/items", f"{item}/offer", f"{item}/assign", f"{item}/respond"):
        assert e.post(endpoint)[0] == 404
    assert e.call("DELETE", item)[0] == 404
    assert b.post(f"{path}/items", {"kind": "water"})[0] == 403
    assert b.call("DELETE", item)[0] == 403
    assert b.post(f"{item}/assign", {"user_id": ids["carol"]})[0] == 403
    assert a.call("DELETE", item, csrf=False)[0] == 403
    assert a.post(f"{item}/assign", {"user_id": ids["bob"]})[0] == 200
    assert c.post(f"{item}/respond", {"user_id": ids["bob"], "state": "confirmed"})[0] == 404
    assert items(a, path)["water"]["carriers"] == [{"display_name": "Bob", "state": "assigned", "qty": 1}]
    assert b.post(f"{item}/respond", {"state": "offered"})[0] == 400
    for state in ("declined", "unavailable", "confirmed"):
        assert b.post(f"{item}/respond", {"state": state})[0] == 200
        assert items(a, path)["water"]["carriers"][0]["state"] == state
    status, other = a.post("/api/rt/rides", {"ride_type": "scenic", "meetup": {"point": MEETUP}})
    assert status == 200
    wrong_ride = f"/api/rt/rides/{other['id']}/equipment/items/{item_id}"
    assert a.post(f"{wrong_ride}/offer")[0] == 404
    assert a.call("DELETE", wrong_ride)[0] == 404


def test_block_disable_leave_and_remove(group, ride):
    server, riders, ids = group
    a, b, c, d, e = (riders[name] for name in ("alice", "bob", "carol", "dave", "erin"))
    rid, path = ride
    item, item_id = add(a, path, "charging")
    assert a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["erin"]})[0] == 200
    assert e.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})[0] == 200
    for client in (b, c, d, e):
        confirm(client, item)
    try:
        server.STORE.set_disabled(ids["dave"], True)
        assert items(a, path)["charging"]["covered_qty"] == 3
    finally:
        server.STORE.set_disabled(ids["dave"], False)
        assert d.post("/api/login", {"username": "dave", "password": PW})[0] == 200
    assert a.post("/api/rt/block", {"id": ids["erin"]})[0] == 200
    assert e.get(path)[0] == 404
    for attendee in (a, b, c):
        assert items(attendee, path)["charging"]["covered_qty"] == 3
        assert all(carrier["display_name"] != "erin" for carrier in items(attendee, path)["charging"]["carriers"])
    assert not server.STORE.one("SELECT 1 FROM rt_item_carriers WHERE item_id=? AND user_id=?", item_id, ids["erin"])

    # This revision has no separate leave endpoint. Exercise removal of an attendee row directly.
    server.STORE.x("DELETE FROM rt_attendees WHERE ride_id=? AND user_id=?", rid, ids["carol"])
    assert c.get(path)[0] == 404
    assert not server.STORE.one("SELECT 1 FROM rt_item_carriers WHERE item_id=? AND user_id=?", item_id, ids["carol"])
    assert a.call("DELETE", item)[0] == 200
    assert not items(a, path)
    assert not server.STORE.q("SELECT * FROM rt_item_carriers WHERE item_id=?", item_id)
    assert a.post("/api/rt/unblock", {"id": ids["erin"]})[0] == 200


def test_item_validation(group, ride):
    _, riders, _ = group
    _, path = ride
    a = riders["alice"]
    for body in (
        {"kind": "unknown"}, {"kind": "custom", "label": "  "}, {"kind": "tools", "label": "x" * 61},
        {"kind": "water", "qty_needed": 0}, {"kind": "water", "qty_needed": 11}, {"kind": "water", "qty_needed": 1.5},
    ):
        assert a.post(f"{path}/items", body)[0] == 400
    item, _ = add(a, path, "custom", label="Spare straps", qty_needed=10)
    assert a.post(f"{item}/offer", {"qty": 0})[0] == 400
    assert items(a, path)["custom"]["qty_needed"] == 10
