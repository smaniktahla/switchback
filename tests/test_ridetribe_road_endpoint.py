"""A chosen twisty road has two endpoints; by default the route enters from whichever one is actually closer
(by routing distance, via the stubbed gh_route -- proportional to straight-line distance here, which is enough
to test which end gets picked), and "flip" lets the rider force the other one when the auto pick is wrong.

Fixture road id 1 ("Mockingfern Bend") has line [[-78.36,38.58],[-78.37,38.59],[-78.39,38.57]] -- line[0] and
line[-1] are the two candidate entry points.

Author: Claude (Claude Code on AI1).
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
NEAR_END = [-78.391, 38.569]   # close to LINE_END, far from LINE_START


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_road_endpoint_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    alice = Client(port); st, _ = alice.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    yield m, alice
    httpd.shutdown()


def _segment_entry(v):
    """Where the route actually arrives at the road, i.e. the connector's endpoint -- not the segment part's
    own first stored point, which is deduped away in build() when it coincides with the connector's end."""
    route = v["group_route"]
    conn = next(p for p in route["parts"] if p["kind"] == "connector")
    return route["points"][conn["i1"]]


def test_default_enters_from_the_nearer_end(rt):
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "Auto pick", "ride_type": "twisties",
                                             "meetup": {"point": NEAR_END, "label": "Meetup"}, "roads": [{"id": ROAD_ID, "flip": False}]})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{created['id']}")
    assert st == 200
    entry = _segment_entry(v)
    # entry should be the END of the line (closer to NEAR_END), not the stored start
    assert abs(entry[0] - LINE_END[0]) < 0.01 and abs(entry[1] - LINE_END[1]) < 0.01


def test_flip_forces_the_other_end(rt):
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "Flipped", "ride_type": "twisties",
                                             "meetup": {"point": NEAR_END, "label": "Meetup"}, "roads": [{"id": ROAD_ID, "flip": True}]})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{created['id']}")
    assert st == 200
    entry = _segment_entry(v)
    # flipped: enters from the STORED start of the line even though it's farther from the meetup
    assert abs(entry[0] - LINE_START[0]) < 0.01 and abs(entry[1] - LINE_START[1]) < 0.01


def test_plain_id_list_still_works_as_unflipped(rt):
    """Backward compatibility: a bare list of ids (legacy stored rides, or a simpler client payload) behaves
    exactly like flip=False for every entry."""
    m, a = rt
    st, created = a.post("/api/rt/rides", {"title": "Legacy shape", "ride_type": "twisties",
                                             "meetup": {"point": NEAR_END, "label": "Meetup"}, "roads": [ROAD_ID]})
    assert st == 200
    st, v = a.get(f"/api/rt/rides/{created['id']}")
    assert st == 200 and v["roads"] == [{"id": ROAD_ID, "flip": False}]
