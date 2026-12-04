"""my_legs()'s return_retrace: for a loop ride (no separate destination), the approach leg reversed, offered
alongside the usual most-direct return. A ride with its own destination has no single obvious "way we came"
from an arbitrary endpoint, so it isn't offered there.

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
HOME = [-77.10, 38.90]
MEETUP = [-78.10, 38.70]
DEST = [-78.40, 38.67]


def fake_gh(a, b, prof="car", instructions=False):
    """A plain straight-line stub would make A->B and B->A mirror images of each other, which can't tell
    "most direct" and "retrace the approach, reversed" apart even when they really are different routes (e.g.
    one-way streets). Bending the route a different way depending on which endpoint is HOME keeps the two
    legs distinguishable, the way a real router's asymmetric routing would."""
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    bend = 0.02 if list(a) == HOME else -0.02
    mid = [(a[0] + b[0]) / 2 + bend, (a[1] + b[1]) / 2]
    return [list(a), mid, list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_retrace_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    a = Client(port); st, _ = a.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    a.post("/api/rt/profile", {"display_name": "Alice", "home": {"point": HOME, "label": "Home"}})
    yield m, a
    httpd.shutdown()


def _new_ride(a, title, destination=None):
    body = {"title": title, "meetup": {"point": MEETUP, "label": "Meetup"}}
    if destination:
        body["destination"] = {"point": destination, "label": "Lunch"}
    st, created = a.post("/api/rt/rides", body)
    assert st == 200
    return created["id"]


def test_loop_ride_offers_retrace_as_the_approach_reversed(rt):
    m, a = rt
    rid = _new_ride(a, "Loop ride")
    st, v = a.get(f"/api/rt/rides/{rid}")
    assert st == 200
    legs = v["my_legs"]
    assert "return_retrace" in legs
    assert legs["return_retrace"]["points"] == list(reversed(legs["approach"]["points"]))
    assert legs["return_retrace"]["km"] == legs["approach"]["km"]
    assert legs["return_retrace"]["minutes"] == legs["approach"]["minutes"]


def test_point_to_point_ride_does_not_offer_retrace(rt):
    m, a = rt
    rid = _new_ride(a, "Point to point", destination=DEST)
    st, v = a.get(f"/api/rt/rides/{rid}")
    assert st == 200
    assert "return_retrace" not in v["my_legs"]


def test_gpx_retrace_query_param_uses_the_reversed_approach(rt):
    m, a = rt
    rid = _new_ride(a, "Loop ride for gpx")
    st, direct = a.get(f"/api/rt/rides/{rid}/gpx?personal=1")
    st2, retraced = a.get(f"/api/rt/rides/{rid}/gpx?personal=1&retrace=1")
    assert st == 200 and st2 == 200
    direct_txt = direct.decode() if isinstance(direct, bytes) else str(direct)
    retraced_txt = retraced.decode() if isinstance(retraced, bytes) else str(retraced)
    assert direct_txt.count("<trkpt") == retraced_txt.count("<trkpt")   # same number of points either way
    assert direct_txt != retraced_txt   # but a genuinely different route home (the fake router bends asymmetrically)
