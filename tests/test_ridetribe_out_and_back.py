"""Out-and-back: the group route rides meetup -> stops -> destination (or loop) as normal, then automatically
continues back through the same stops in reverse -> meetup, retracing the identical roads (each twisty-road
pair ridden in the opposite direction). The retraced leg is derived from `stops` at routing time, not a second
set of editable waypoints.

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
DEST = [-78.60, 38.40]


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_out_and_back_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    a = Client(port); st, _ = a.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    yield m, a
    httpd.shutdown()


def test_loop_out_and_back_retraces_the_plain_stop_and_returns_to_meetup(rt):
    m, a = rt
    stops = [{"point": STOP, "label": "Gas station"}]
    st, ride = a.post("/api/rt/rides", {"title": "Loop out and back", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops, "out_and_back": True})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{ride['id']}")
    assert st == 200 and v["out_and_back"] is True
    parts = v["group_route"]["parts"]
    assert all(p["kind"] == "connector" for p in parts)
    assert [p["leg"] for p in parts] == ["out"] + ["back"] * (len(parts) - 1)
    # the route ends back at the meetup
    assert v["group_route"]["points"][-1] == MEETUP

    st2, created2 = a.post("/api/rt/rides", {"title": "Loop, not out and back", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops})
    st3, v2 = a.get(f"/api/rt/rides/{created2['id']}")
    assert st3 == 200 and "leg" in v2["group_route"]["parts"][0] and v2["group_route"]["points"][-1] == STOP   # unchanged: no automatic loop-back today


def test_twisty_pair_is_ridden_in_the_opposite_direction_on_the_return(rt):
    m, a = rt
    stops = [{"point": LINE_START, "label": "Mockingfern Bend (start)", "road_id": ROAD_ID, "road_end": "start"},
             {"point": LINE_END, "label": "Mockingfern Bend (end)", "road_id": ROAD_ID, "road_end": "end"}]
    st, ride = a.post("/api/rt/rides", {"title": "Twisty out and back", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops, "out_and_back": True})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{ride['id']}")
    assert st == 200
    segments = [p for p in v["group_route"]["parts"] if p["kind"] == "segment"]
    assert len(segments) == 2
    out_seg, back_seg = segments
    assert out_seg["leg"] == "out" and back_seg["leg"] == "back"
    pts = v["group_route"]["points"]
    # outbound rides the road start -> end; the retraced return rides it end -> start
    assert pts[out_seg["i0"]] == LINE_START and pts[out_seg["i1"]] == LINE_END
    assert pts[back_seg["i0"]] == LINE_END and pts[back_seg["i1"]] == LINE_START


def test_point_to_point_out_and_back_keeps_destination_then_retraces_to_meetup(rt):
    m, a = rt
    stops = [{"point": STOP, "label": "Scenic overlook"}]
    st, ride = a.post("/api/rt/rides", {"title": "Point to point out and back", "meetup": {"point": MEETUP, "label": "Meetup"},
                                        "stops": stops, "destination": {"point": DEST, "label": "Lunch"}, "out_and_back": True})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{ride['id']}")
    assert st == 200
    pts = v["group_route"]["points"]
    assert DEST in pts   # still visits the destination
    assert pts[-1] == MEETUP   # but still comes back to the meetup afterward


def test_out_and_back_is_rejected_together_with_the_roads_checkbox_list(rt):
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "x", "ride_type": "twisties", "meetup": {"point": MEETUP, "label": "Meetup"},
                                           "roads": [ROAD_ID], "out_and_back": True})
    assert st == 400


def test_gpx_splits_into_two_trksegs_at_the_retrace_boundary(rt):
    m, a = rt
    stops = [{"point": STOP, "label": "Gas station"}]
    st, ride = a.post("/api/rt/rides", {"title": "GPX out and back", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops, "out_and_back": True})
    assert st == 200
    st, g = a.get(f"/api/rt/rides/{ride['id']}/gpx")
    gtxt = g.decode() if isinstance(g, bytes) else str(g)
    assert gtxt.count("<trkseg>") == 2

    st2, created2 = a.post("/api/rt/rides", {"title": "Normal loop", "meetup": {"point": MEETUP, "label": "Meetup"}, "stops": stops})
    st3, g2 = a.get(f"/api/rt/rides/{created2['id']}/gpx")
    g2txt = g2.decode() if isinstance(g2, bytes) else str(g2)
    assert g2txt.count("<trkseg>") == 1
