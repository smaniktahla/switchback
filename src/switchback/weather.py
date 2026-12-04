"""Provider-independent weather forecast adapter for RideTribe ride planning.

Spec: smaniktahla/design-specs specs/motorcycle-navigation/weather-intelligence.md
Author: Claude (Claude Code on AI1).

forecast(lat, lon, when) returns a normalized sample for one point and one UNIX time (seconds, UTC).
It never raises for a provider failure or an out-of-range request: callers always get a dict back,
with available=False and a reason when there is nothing to show. Never fabricate a value or silently
reuse a neighboring sample; a caller renders "unavailable" rather than guessing.

Caching is in-process, keyed by (rounded lat/lon, hour bucket), matching the hourly grid the provider
itself returns. `_fetch` is a module-level attribute so tests can replace it with a synthetic provider,
the same way app/server.py's gh_route is replaced in RideTribe tests.
"""
import calendar
import json
import time
import urllib.error
import urllib.request

PROVIDER = "open-meteo"
_CACHE = {}        # (round(lat,2), round(lon,2), hour_bucket) -> (fetched_at_epoch, forecast_without_requested_at)
_CACHE_TTL = 1800   # seconds; forecast provider refreshes roughly hourly, so this just bounds request volume
_CACHE_MAX = 4000


class TooFarOut(RuntimeError):
    """Raised specifically when the provider rejects a date as beyond its forecast horizon -- distinct from any
    other failure (outage, bad response) so a caller can show "ride is too far out" rather than a generic error."""


def _cache_key(lat, lon, when):
    return (round(lat, 2), round(lon, 2), int(when // 3600))


def _parse_hour(s):
    """'2026-12-03T14:00' (UTC, no offset) -> UNIX seconds."""
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M"))


def _nearest_index(times_epoch, when):
    best_i, best_d = 0, abs(times_epoch[0] - when)
    for i, t in enumerate(times_epoch):
        d = abs(t - when)
        if d < best_d:
            best_i, best_d = i, d
    return best_i, best_d


def _fetch(lat, lon, when, timeout=10):
    """Default provider: Open-Meteo (no API key; free for non-commercial use). Raises on any failure;
    `forecast()` below is what turns that into an {"available": False, ...} result."""
    date = time.strftime("%Y-%m-%d", time.gmtime(when))
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat:.4f}&longitude={lon:.4f}"
        "&hourly=temperature_2m,precipitation,precipitation_probability,windspeed_10m,windgusts_10m,visibility,weathercode"
        f"&timezone=UTC&start_date={date}&end_date={date}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "switchback-ridetribe-weather/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        msg = json.load(e).get("reason", str(e)) if e.fp else str(e)
        if "start_date" in msg and "out of allowed range" in msg:
            raise TooFarOut("This date is too far out — forecasts are only available up to about 16 days ahead. Check back closer to the ride.")
        raise RuntimeError(f"Open-Meteo error: {msg}")
    except Exception as e:
        raise RuntimeError(f"Open-Meteo unreachable: {e}")
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    if not times:
        raise RuntimeError("Open-Meteo returned no hourly data for this date (likely outside its forecast horizon).")
    times_epoch = [_parse_hour(t) for t in times]
    idx, delta_s = _nearest_index(times_epoch, when)

    def at(field):
        vals = hourly.get(field) or []
        return vals[idx] if idx < len(vals) else None

    return {
        "available": True,
        "provider": PROVIDER,
        "sampled_at": times[idx] + ":00Z",
        "precipitation_mm": at("precipitation"),
        "precipitation_probability_pct": at("precipitation_probability"),
        "temperature_c": at("temperature_2m"),
        "weather_code": at("weathercode"),   # WMO code; caller maps it to an icon/condition label
        "wind_kmh": at("windspeed_10m"),
        "gusts_kmh": at("windgusts_10m"),
        "visibility_m": at("visibility"),
        # Open-Meteo's forecast endpoint carries no severe-weather warnings; say so rather than
        # rendering an empty list as "no alerts", which would claim a coverage this provider doesn't have.
        "alerts": [],
        "alerts_note": "severe weather alerts are not available from this provider",
        "confidence": {"method": "nearest_hour", "time_delta_seconds": delta_s},
    }


def forecast(lat, lon, when, timeout=10):
    """Best available forecast for (lat, lon) at UNIX time `when` (seconds, UTC)."""
    requested_at = when
    now = time.time()
    key = _cache_key(lat, lon, when)
    cached = _CACHE.get(key)
    if cached and now - cached[0] < _CACHE_TTL:
        out = dict(cached[1])
        out["requested_at"] = requested_at
        out["cache_age_seconds"] = round(now - cached[0])
        return out
    try:
        result = _fetch(lat, lon, when, timeout)
    except TooFarOut as e:
        return {"available": False, "reason": str(e), "reason_code": "too_far_out", "provider": PROVIDER, "requested_at": requested_at, "sampled_at": None}
    except Exception as e:
        return {"available": False, "reason": str(e), "provider": PROVIDER, "requested_at": requested_at, "sampled_at": None}
    if len(_CACHE) > _CACHE_MAX:
        _CACHE.clear()
    _CACHE[key] = (now, result)
    out = dict(result)
    out["requested_at"] = requested_at
    out["cache_age_seconds"] = 0
    return out
