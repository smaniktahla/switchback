"""A ride whose route can't currently be computed (e.g. a waypoint GraphHopper has no data for) must still be
readable with ?route=0, and a route-computation failure on the full view must come back as a clean JSON error
rather than crashing the connection (which browsers report as a bare "NetworkError").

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
MEETUP = [-78.10, 38.70]
OUT_OF_BOUNDS_STOP = [-105.36, 40.10]  # Boulder, CO: nowhere near the VA/MD/WV fixture region


def flaky_gh(a, b, prof="car", instructions=False):
    """Mimics GraphHopper's real behavior: routes fine in-region, raises for a point outside its loaded extract."""
    if b == OUT_OF_BOUNDS_STOP or a == OUT_OF_BOUNDS_STOP:
        raise RuntimeError(f"Point 0 is out of bounds: {b[1]},{b[0]}, the bounds are: -79.3,-75.5,37.2,39.9")
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_route_error_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = flaky_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    alice = Client(port); st, _ = alice.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    yield m, alice
    httpd.shutdown()


def test_full_view_returns_clean_error_not_a_crash(rt):
    m, alice = rt
    st, created = alice.post("/api/rt/rides", {"title": "Bad waypoint ride", "ride_type": "standard",
                                                 "meetup": {"point": MEETUP, "label": "Meetup"},
                                                 "stops": [{"point": OUT_OF_BOUNDS_STOP, "label": "Boulder"}]})
    assert st == 200
    rid = created["id"]
    st, body = alice.get(f"/api/rt/rides/{rid}")
    assert st == 400
    assert "out of bounds" in body["error"]


def test_route0_still_loads_the_ride_for_editing(rt):
    m, alice = rt
    st, created = alice.post("/api/rt/rides", {"title": "Bad waypoint ride 2", "ride_type": "standard",
                                                 "meetup": {"point": MEETUP, "label": "Meetup"},
                                                 "stops": [{"point": OUT_OF_BOUNDS_STOP, "label": "Boulder"}]})
    rid = created["id"]
    st, v = alice.get(f"/api/rt/rides/{rid}?route=0")
    assert st == 200
    assert v["title"] == "Bad waypoint ride 2"
    assert v["stops"] == [{"point": OUT_OF_BOUNDS_STOP, "label": "Boulder"}]
    assert "group_route" not in v and "my_legs" not in v

    # the rider can now fix it: drop the bad stop via update, and the full view works again
    st, fixed = alice.post("/api/rt/rides/update", {"ride": rid, "stops": []})
    assert st == 200
    st, v2 = alice.get(f"/api/rt/rides/{rid}")
    assert st == 200 and "group_route" in v2
