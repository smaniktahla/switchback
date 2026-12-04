"""switchback.weather: the out-of-horizon case specifically -- Open-Meteo rejects a date too far ahead with a
400 whose message names start_date and a date range, confirmed against the live API (2026-12-03: about 16 days
ahead). This simulates that exact response rather than depending on today's live network and horizon.

Author: Claude (Claude Code on AI1).
"""
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from switchback import weather  # noqa: E402


class _FakeHTTPResponse(io.BytesIO):
    def __init__(self, body):
        super().__init__(body)


def _out_of_range_error():
    body = json.dumps({"reason": "Parameter 'start_date' is out of allowed range from 2026-09-02 to 2026-12-19", "error": True}).encode()
    return urllib.error.HTTPError(url="https://api.open-meteo.com/v1/forecast", code=400, msg="Bad Request",
                                   hdrs=None, fp=_FakeHTTPResponse(body))


def test_forecast_beyond_horizon_gives_a_plain_english_reason(monkeypatch):
    def fake_urlopen(req, timeout=10):
        raise _out_of_range_error()
    monkeypatch.setattr(weather.urllib.request, "urlopen", fake_urlopen)
    weather._CACHE.clear()
    out = weather.forecast(38.9, -77.1, 4102444800)   # far future; the fake always raises regardless of date
    assert out["available"] is False
    assert "16 days" in out["reason"]
    assert "start_date" not in out["reason"] and "Parameter" not in out["reason"]   # no raw provider jargon leaks through
    assert out["reason_code"] == "too_far_out"   # structured, so a caller can detect this case without parsing text


def test_other_http_errors_still_surface_the_providers_own_message(monkeypatch):
    def fake_urlopen(req, timeout=10):
        body = json.dumps({"reason": "Some other provider error", "error": True}).encode()
        raise urllib.error.HTTPError(url="x", code=500, msg="Server Error", hdrs=None, fp=_FakeHTTPResponse(body))
    monkeypatch.setattr(weather.urllib.request, "urlopen", fake_urlopen)
    weather._CACHE.clear()
    out = weather.forecast(38.9, -77.1, 1765360800)
    assert out["available"] is False
    assert "reason_code" not in out   # never mistaken for the too-far-out case
    assert "Some other provider error" in out["reason"]
