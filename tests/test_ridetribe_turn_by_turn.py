"""Real turn-by-turn: a routed connector leg (point-to-point, GraphHopper's own routing, not a twisty road's
preserved geometry) carries GraphHopper's own maneuvers -- text, distance, turn sign, and the leg's own point
range each one covers -- so the Ride tab can show actual turn directions instead of just "ride toward X".

Author: Claude (Claude Code on AI1). GraphHopper is stubbed; this fake returns real-shaped instructions
(sign, distance, interval) unlike test_ridetribe.py's plain stub, which always passes instructions=None.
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
HOME = [-77.10, 38.90]
MEETUP = [-78.10, 38.70]
STOP = [-78.50, 38.90]


def fake_gh(a, b, prof="car", instructions=False):
    """A straight line of 3 points (a, midpoint, b) with two synthetic GraphHopper-shaped maneuvers covering it,
    so a caller that asked for instructions gets back something to normalize -- a caller that didn't gets None,
    exactly like the real gh_route()."""
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
    co = [list(a), mid, list(b)]
    if not instructions:
        return co, d, d / 20, None
    raw = [
        {"text": "Continue onto Fake Street", "distance": d / 2, "time": (d / 2) / 20 * 1000, "sign": 0, "interval": [0, 1]},
        {"text": "Turn left onto Other Street", "distance": d / 2, "time": (d / 2) / 20 * 1000, "sign": -2, "interval": [1, 2]},
        {"text": "Arrive at destination", "distance": 0.0, "time": 0, "sign": 4, "interval": [2, 2]},
    ]
    return co, d, d / 20, raw


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_turn_by_turn_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    a = Client(port); st, _ = a.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    a.post("/api/rt/profile", {"display_name": "Alice", "home": {"point": HOME, "label": "Home"}})
    yield m, a
    httpd.shutdown()


def test_connector_leg_carries_real_turn_instructions(rt):
    m, a = rt
    stops = [{"point": STOP, "label": "Gas station"}]
    st, ride = a.post("/api/rt/rides", {"title": "TBT test", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{ride['id']}")
    assert st == 200
    connectors = [p for p in v["group_route"]["parts"] if p["kind"] == "connector"]
    assert len(connectors) == 1
    instr = connectors[0]["instructions"]
    # the fake's 3rd raw maneuver is GraphHopper's generic "Arrive at destination" (sign 4) that ends every
    # independently-routed leg -- dropped here, since this leg isn't actually the end of the ride
    assert len(instr) == 2
    assert instr[0]["text"] == "Continue onto Fake Street" and instr[0]["sign"] == 0
    assert instr[1]["text"] == "Turn left onto Other Street" and instr[1]["sign"] == -2
    assert all(i["sign"] != 4 for i in instr)
    # each instruction's own point range, not the whole leg
    assert len(instr[0]["points"]) == 2 and len(instr[1]["points"]) == 2


def test_twisty_road_segment_has_no_instructions_of_its_own(rt):
    m, a = rt
    stops = [{"point": [-78.36, 38.58], "label": "Mockingfern Bend (start)", "road_id": 1, "road_end": "start"},
             {"point": [-78.39, 38.57], "label": "Mockingfern Bend (end)", "road_id": 1, "road_end": "end"}]
    st, ride = a.post("/api/rt/rides", {"title": "Twisty TBT test", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{ride['id']}")
    assert st == 200
    segments = [p for p in v["group_route"]["parts"] if p["kind"] == "segment"]
    assert len(segments) == 1
    assert "instructions" not in segments[0]   # its own preserved geometry, never GraphHopper-routed
    connectors = [p for p in v["group_route"]["parts"] if p["kind"] == "connector"]
    assert connectors[0]["instructions"]   # but the connector that leads to it still has its own


def test_my_legs_approach_and_return_carry_instructions_but_retrace_does_not(rt):
    m, a = rt
    st, ride = a.post("/api/rt/rides", {"title": "Legs TBT test", "meetup": {"point": MEETUP, "label": "Meetup"}})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{ride['id']}")
    assert st == 200
    legs = v["my_legs"]
    assert legs["approach"]["instructions"] and legs["return"]["instructions"]
    assert legs["return_retrace"]["instructions"] == []   # the exact reverse of a leg GraphHopper never routed
