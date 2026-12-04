"""A twisty road dropped into the ordinary waypoint list as a locked pair (one "start" pin, one "end" pin,
always adjacent) for any ride type, not just "twisties" -- the route travels the road's own preserved geometry
between the pair instead of a plain point-to-point connector.

Fixture road id 1 ("Mockingfern Bend") has line [[-78.36,38.58],[-78.37,38.59],[-78.39,38.57]].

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
ROAD_ID = 1
LINE_START = [-78.36, 38.58]
LINE_END = [-78.39, 38.57]
MEETUP = [-78.10, 38.70]
STOP = [-78.50, 38.90]


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_road_pairs_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    alice = Client(port); st, _ = alice.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    yield m, alice
    httpd.shutdown()


def pair(road_end_first="start", label="Mockingfern Bend"):
    a, b = (LINE_START, LINE_END) if road_end_first == "start" else (LINE_END, LINE_START)
    return [{"point": a, "label": f"{label} (start)", "road_id": ROAD_ID, "road_end": road_end_first},
            {"point": b, "label": f"{label} (end)", "road_id": ROAD_ID, "road_end": "end" if road_end_first == "start" else "start"}]


def test_pair_preserves_the_roads_own_geometry_in_order(rt):
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "Pair test", "ride_type": "standard",
                                             "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": pair("start")})
    assert st == 200
    rid = created["id"]
    st, v = a.get(f"/api/rt/rides/{rid}")
    assert st == 200
    parts = v["group_route"]["parts"]
    assert [p["kind"] for p in parts] == ["connector", "segment"]
    seg = parts[1]
    seg_pts = v["group_route"]["points"][seg["i0"]:seg["i1"] + 1]
    # the preserved line, start to end, including its interior vertex -- not a straight 2-point shortcut
    assert len(seg_pts) == 3
    assert abs(seg_pts[0][0] - LINE_START[0]) < 1e-6 and abs(seg_pts[-1][0] - LINE_END[0]) < 1e-6


def test_pair_reversed_order_reverses_travel_direction(rt):
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "Pair reversed", "ride_type": "standard",
                                             "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": pair("end")})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{created['id']}")
    assert st == 200
    seg = next(p for p in v["group_route"]["parts"] if p["kind"] == "segment")
    seg_pts = v["group_route"]["points"][seg["i0"]:seg["i1"] + 1]
    assert abs(seg_pts[0][0] - LINE_END[0]) < 1e-6 and abs(seg_pts[-1][0] - LINE_START[0]) < 1e-6


def test_pair_can_sit_between_other_plain_stops(rt):
    m, a = rt
    stops = [{"point": STOP, "label": "Overlook"}] + pair("start") + [{"point": [-78.05, 38.75], "label": "Gas"}]
    st, created = a.post("/api/rt/rides", {"title": "Mixed", "ride_type": "standard",
                                             "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{created['id']}")
    assert st == 200
    kinds = [p["kind"] for p in v["group_route"]["parts"]]
    assert kinds == ["connector", "connector", "segment", "connector"]


def test_pair_must_be_adjacent_with_one_start_one_end(rt):
    m, a = rt
    separated = [pair("start")[0], {"point": STOP, "label": "Overlook"}, pair("start")[1]]
    assert a.post("/api/rt/rides", {"title": "Bad", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": separated})[0] == 400

    both_start = [{"point": LINE_START, "label": "a", "road_id": ROAD_ID, "road_end": "start"},
                  {"point": LINE_END, "label": "b", "road_id": ROAD_ID, "road_end": "start"}]
    assert a.post("/api/rt/rides", {"title": "Bad2", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": both_start})[0] == 400

    bad_id = [{"point": LINE_START, "label": "a", "road_id": 999999, "road_end": "start"},
              {"point": LINE_END, "label": "b", "road_id": 999999, "road_end": "end"}]
    assert a.post("/api/rt/rides", {"title": "Bad3", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": bad_id})[0] == 400


def test_pair_cannot_be_the_destination(rt):
    m, a = rt
    st, body = a.post("/api/rt/rides", {"title": "Bad dest", "meetup": {"point": MEETUP, "label": "Meetup"},
                                          "destination": {"point": LINE_END, "label": "end", "road_id": ROAD_ID, "road_end": "end"}})
    assert st == 400


def test_update_can_add_and_remove_a_pair(rt):
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "Edit me", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": []})
    rid = created["id"]
    st, v = a.post("/api/rt/rides/update", {"ride": rid, "stops": pair("start")})
    assert st == 200 and len(v["stops"]) == 2 and v["stops"][0]["road_id"] == ROAD_ID
    st, v2 = a.post("/api/rt/rides/update", {"ride": rid, "stops": []})
    assert st == 200 and v2["stops"] == []
