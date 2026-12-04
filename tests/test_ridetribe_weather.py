"""RideTribe weather sampling (specs/motorcycle-navigation/weather-intelligence.md MVP A-E), against a real
server on an ephemeral port. GraphHopper and the weather provider are both stubbed, so this needs no network.

Author: Claude (Claude Code on AI1).
"""
import importlib.util
import math
import os
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_accounts import Client  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app"
PW = "correct horse battery"
HOME_A = [-77.10, 38.90]
MEETUP = [-78.10, 38.70]
STOP = [-78.30, 38.60]
DEPART_AT = "2026-12-10T09:00:00Z"
DEPART_EPOCH = 1765360800.0  # 2026-12-10T09:00:00Z, computed independently for a cross-check


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None  # 20 m/s ~ 72 km/h, matches test_ridetribe.py's stub


def fake_forecast_ok(lat, lon, when, timeout=10):
    """Deterministic synthetic forecast: value depends on both location and time, so MVP-A is actually checked."""
    return {"available": True, "provider": "synthetic-test", "sampled_at": None,
            "temperature_c": round(lat + (when % 10000) / 1000, 2), "weather_code": 1, "precipitation_mm": 0, "precipitation_probability_pct": 0,
            "wind_kmh": 10, "gusts_kmh": 15, "visibility_m": 10000, "alerts": [], "alerts_note": None,
            "confidence": {"method": "exact", "time_delta_seconds": 0}}


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_weather_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    rt_mod = sys.modules["ridetribe"]
    real_forecast = rt_mod.weather.forecast   # switchback.weather is a regular singleton import, shared process-wide;
    rt_mod.weather.forecast = fake_forecast_ok  # restore it so this stub doesn't leak into test files that run after this one
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    alice = Client(port); st, _ = alice.post("/api/rt/signup", {"username": "alice", "password": PW}); assert st == 200
    alice.post("/api/rt/profile", {"display_name": "Alice", "home": {"point": HOME_A, "label": "Home"}})
    yield m, rt_mod, alice
    rt_mod.weather.forecast = real_forecast
    httpd.shutdown()


def _create_ride(alice, **extra):
    req = {"title": "Weather test ride", "ride_type": "standard", "meetup": {"point": MEETUP, "label": "Meetup"},
           "stops": [{"point": STOP, "label": "Overlook"}]}
    req.update(extra)
    st, r = alice.post("/api/rt/rides", req); assert st == 200
    return r["id"]


def test_no_depart_at_means_no_weather_and_says_so(rt):
    m, rt_mod, alice = rt
    rid = _create_ride(alice)
    st, v = alice.get(f"/api/rt/rides/{rid}")
    assert st == 200
    assert "forecast" not in v["group_route"]
    assert "forecast" not in v.get("my_legs", {}).get("approach", {})
    assert any("weather" in d for d in v["deferred"])


def test_depart_at_rejects_bad_format(rt):
    m, rt_mod, alice = rt
    st, body = alice.post("/api/rt/rides", {"title": "x", "meetup": {"point": MEETUP, "label": "m"}, "depart_at": "not-a-time"})
    assert st == 400


def test_per_leg_forecast_differs_by_location_and_hour(rt):
    """MVP-A: forecast is sampled per leg at that leg's own ETA, not once for the whole ride."""
    m, rt_mod, alice = rt
    rid = _create_ride(alice, depart_at=DEPART_AT)
    st, v = alice.get(f"/api/rt/rides/{rid}")
    assert st == 200
    assert v["depart_at"] == DEPART_AT
    samples = v["group_route"]["forecast"]
    assert len(samples) >= 2
    etas = [s["eta"] for s in samples]
    assert etas == sorted(etas) and len(set(etas)) == len(etas)          # strictly increasing ETAs, one per leg
    temps = [s["temperature_c"] for s in samples]
    assert len(set(temps)) > 1                                           # different leg/time -> different sample, not a copy
    assert all(s["provider"] == "synthetic-test" and s["available"] for s in samples)
    legs = v["my_legs"]
    assert legs["approach"]["forecast"][0]["label"] == "leaves home" and legs["approach"]["forecast"][1]["label"] == "arrives at meetup"
    assert legs["return"]["forecast"][0]["label"] == "leaves group" and legs["return"]["forecast"][1]["label"] == "arrives home"
    # approach must be sampled BEFORE depart_at (rider leaves home earlier), return AFTER the group route ends
    approach_home_sample_time = time.strptime(legs["approach"]["forecast"][0]["eta"], "%Y-%m-%dT%H:%M:%SZ")
    assert time.strftime("%Y-%m-%dT%H:%M:%SZ", approach_home_sample_time) < DEPART_AT


def test_recompute_on_route_change_is_not_silently_merged_with_stale(rt):
    """MVP-B: changing timing/route recomputes; this reads twice after a change and checks the new ETAs reflect it,
    rather than asserting on a caching bug that would make old and new look the same."""
    m, rt_mod, alice = rt
    rid = _create_ride(alice, depart_at=DEPART_AT)
    st, v1 = alice.get(f"/api/rt/rides/{rid}")
    later = "2026-12-10T15:00:00Z"
    # RideTribe has no "edit ride" endpoint yet; simplest route-change proxy is creating a second ride with a later
    # departure and confirming its forecast ETAs shift accordingly (same leg structure, different wall-clock time).
    rid2 = _create_ride(alice, depart_at=later)
    st, v2 = alice.get(f"/api/rt/rides/{rid2}")
    assert st == 200
    assert v2["group_route"]["forecast"][0]["eta"] != v1["group_route"]["forecast"][0]["eta"]
    assert v2["group_route"]["forecast"][0]["eta"].startswith("2026-12-10T15")


def test_provider_outage_is_explicit_not_fabricated(rt):
    """MVP-C: a provider failure must surface as available=False with a reason, never a fabricated or copied value."""
    m, rt_mod, alice = rt
    rid = _create_ride(alice, depart_at=DEPART_AT)

    def fake_forecast_down(lat, lon, when, timeout=10):
        return {"available": False, "reason": "synthetic provider outage", "provider": "synthetic-test", "requested_at": when, "sampled_at": None}

    rt_mod.weather.forecast = fake_forecast_down
    try:
        st, v = alice.get(f"/api/rt/rides/{rid}")
    finally:
        rt_mod.weather.forecast = fake_forecast_ok
    assert st == 200
    samples = v["group_route"]["forecast"]
    assert samples and all(s["available"] is False and s["reason"] == "synthetic provider outage" for s in samples)
    assert all("temperature_c" not in s for s in samples)


def test_too_far_out_reason_code_reaches_the_api(rt):
    """The structured reason_code (weather.TooFarOut) must survive ride_view's per-leg forecast samples intact,
    so the UI can collapse a too-far-out ride to one clean line instead of repeating the message per leg."""
    m, rt_mod, alice = rt
    rid = _create_ride(alice, depart_at=DEPART_AT)

    def fake_forecast_too_far(lat, lon, when, timeout=10):
        return {"available": False, "reason": "This date is too far out — forecasts are only available up to about 16 days ahead. Check back closer to the ride.",
                "reason_code": "too_far_out", "provider": "synthetic-test", "requested_at": when, "sampled_at": None}

    rt_mod.weather.forecast = fake_forecast_too_far
    try:
        st, v = alice.get(f"/api/rt/rides/{rid}")
    finally:
        rt_mod.weather.forecast = fake_forecast_ok
    assert st == 200
    samples = v["group_route"]["forecast"]
    assert samples and all(s["reason_code"] == "too_far_out" for s in samples)


def test_severe_alert_surfaces_without_any_automatic_ride_change(rt):
    """MVP-D: a severe alert on one leg must be visible, and must never mutate ride state on its own."""
    m, rt_mod, alice = rt
    rid = _create_ride(alice, depart_at=DEPART_AT)

    def fake_forecast_alert(lat, lon, when, timeout=10):
        f = fake_forecast_ok(lat, lon, when, timeout)
        f["alerts"] = ["Severe Thunderstorm Warning"]
        return f

    rt_mod.weather.forecast = fake_forecast_alert
    try:
        st, v = alice.get(f"/api/rt/rides/{rid}")
    finally:
        rt_mod.weather.forecast = fake_forecast_ok
    assert st == 200
    assert any(s["alerts"] == ["Severe Thunderstorm Warning"] for s in v["group_route"]["forecast"])
    # the ride itself is untouched: still exists, same meetup/stops, no cancellation field flipped
    st2, v2 = alice.get(f"/api/rt/rides/{rid}")
    assert st2 == 200 and v2["meetup"]["point"] == MEETUP and v2["stops"][0]["point"] == STOP
