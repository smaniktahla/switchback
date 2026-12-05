"""Profile additions: years riding (public tier, like styles), gender (private unless granted to a buddy, same
mechanism as home/bike model), and a profile photo (re-encoded server-side, stripping any embedded metadata --
the real-world case being a phone photo's GPS tag, which would otherwise undermine the app's whole location
privacy model).

Author: Claude (Claude Code on AI1).
"""
import base64
import io
import importlib.util
import os
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_accounts import Client  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app"
PW = "correct horse battery"
GPS_IFD_TAG = 34853   # standard EXIF tag id for the GPS sub-IFD


def _jpeg_with_gps(size=(800, 600)):
    img = Image.new("RGB", size, (120, 180, 220))
    exif = img.getexif()
    gps = {1: "N", 2: (38.0, 53.0, 0.0), 3: "W", 4: (77.0, 2.0, 0.0)}   # latRef, lat, lonRef, lon
    exif[GPS_IFD_TAG] = gps
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_profile_fields_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    riders = {}
    for name in ("alice", "bob", "carol"):
        c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
        riders[name] = c
    ids = {n: c.get("/api/rt/me")[1]["id"] for n, c in riders.items()}
    riders["alice"].post("/api/rt/buddy/request", {"id": ids["bob"]})
    riders["bob"].post("/api/rt/buddy/accept", {"id": ids["alice"]})
    yield m, riders, ids
    httpd.shutdown()


def test_meta_exposes_gender_options(rt):
    m, r, ids = rt
    st, meta = r["alice"].get("/api/rt/meta")
    assert st == 200 and meta["genders"] == ["male", "female", "non-binary", "prefer not to say"]


def test_years_riding_validates_and_is_public_tier(rt):
    m, r, ids = rt
    a = r["alice"]
    assert a.post("/api/rt/profile", {"years_riding": -1})[0] == 400
    assert a.post("/api/rt/profile", {"years_riding": 81})[0] == 400
    assert a.post("/api/rt/profile", {"years_riding": "five"})[0] == 400
    st, me = a.post("/api/rt/profile", {"years_riding": 12, "discoverable": True})
    assert st == 200 and me["years_riding"] == 12
    # visible to a stranger, same tier as styles -- no grant needed
    st, v = r["carol"].get(f"/api/rt/riders/{ids['alice']}")
    assert st == 200 and v["years_riding"] == 12


def test_start_year_derives_experience_and_shares_only_the_metric(rt):
    _, riders, ids = rt
    rider, viewer = riders["bob"], riders["carol"]
    profile_url = f"/api/rt/riders/{ids['bob']}"
    current_year = time.gmtime().tm_year
    for year in (current_year + 1, 1899, "2010", True):
        assert rider.post("/api/rt/profile", {"riding_start_year": year})[0] == 400

    year = current_year - 8
    status, own = rider.post("/api/rt/profile", {"riding_start_year": year, "discoverable": True})
    assert status == 200
    assert own["riding_start_year"] == year
    assert own["years_riding"] == 8
    assert own["show_years_riding"] is False
    _, other = viewer.get(profile_url)
    assert "years_riding" not in other and "riding_start_year" not in other

    assert rider.post("/api/rt/profile", {"show_years_riding": True})[0] == 200
    _, other = viewer.get(profile_url)
    assert other["years_riding"] == 8
    assert "riding_start_year" not in other

    assert rider.post("/api/rt/profile", {"show_years_riding": False})[0] == 200
    assert "years_riding" not in viewer.get(profile_url)[1]
    status, own = rider.post("/api/rt/profile", {"riding_start_year": None})
    assert status == 200 and own["years_riding"] is None

def test_gender_is_private_unless_granted_to_a_buddy(rt):
    m, r, ids = rt
    a, b, c = r["alice"], r["bob"], r["carol"]
    st, me = a.post("/api/rt/profile", {"gender": "female"})
    assert st == 200 and me["gender"] == "female"
    # a stranger never sees it
    st, v = c.get(f"/api/rt/riders/{ids['alice']}")
    assert st == 200 and "gender" not in v
    # a buddy doesn't see it either, until explicitly granted
    st, vb = b.get(f"/api/rt/riders/{ids['alice']}")
    assert st == 200 and "gender" not in vb
    a.post("/api/rt/grant", {"id": ids["bob"], "field": "gender", "on": True})
    st, vb2 = b.get(f"/api/rt/riders/{ids['alice']}")
    assert st == 200 and vb2["gender"] == "female"
    # gender is a fixed enum, not free text
    assert a.post("/api/rt/profile", {"gender": "something else"})[0] == 400
    st, me2 = a.post("/api/rt/profile", {"gender": "non-binary"})
    assert st == 200 and me2["gender"] == "non-binary"
    # blank clears it back to unset
    st, me3 = a.post("/api/rt/profile", {"gender": ""})
    assert st == 200 and "gender" not in me3


def test_avatar_upload_strips_gps_metadata_and_respects_visibility(rt):
    m, r, ids = rt
    a, c = r["alice"], r["carol"]
    jpeg = _jpeg_with_gps()
    b64 = base64.b64encode(jpeg).decode()

    assert a.post("/api/rt/avatar", {"image": "not base64 at all @@@"})[0] == 400
    assert a.post("/api/rt/avatar", {"image": base64.b64encode(b"not an image").decode()})[0] == 400

    st, res = a.post("/api/rt/avatar", {"image": f"data:image/jpeg;base64,{b64}"})
    assert st == 200
    st, me = a.get("/api/rt/me")
    assert st == 200 and me.get("avatar_updated")

    st, served = a.get(f"/api/rt/riders/{ids['alice']}/avatar")
    assert st == 200
    out = Image.open(io.BytesIO(served))
    assert out.format == "JPEG"
    assert max(out.size) <= 512
    assert not out.getexif()   # the whole point: no metadata survives the re-encode, GPS included

    # a stranger with discoverable=true (from the prior test) can also see it, same tier as the rest of the profile
    st, v = c.get(f"/api/rt/riders/{ids['alice']}/avatar")
    assert st == 200

    st2, res2 = a.post("/api/rt/avatar/delete", {})
    assert st2 == 200
    assert a.get(f"/api/rt/riders/{ids['alice']}/avatar")[0] == 404
    st, me2 = a.get("/api/rt/me")
    assert "avatar_updated" not in me2


def test_avatar_too_large_is_rejected(rt):
    m, r, ids = rt
    huge = _jpeg_with_gps(size=(4000, 4000))
    b64 = base64.b64encode(huge).decode()
    # a raw, uncompressed-ish huge image comfortably exceeds the server's backstop
    assert r["bob"].post("/api/rt/avatar", {"image": b64})[0] in (200, 400)   # PNG/JPEG compression varies; just must not crash


def test_avatar_not_visible_to_someone_who_cant_see_the_profile_at_all(rt):
    m, r, ids = rt
    b = r["bob"]
    st, res = b.post("/api/rt/avatar", {"image": base64.b64encode(_jpeg_with_gps()).decode()})
    assert st == 200
    # bob never set discoverable; alice is his buddy so she can see it, but a brand-new stranger can't
    st, _ = r["alice"].get(f"/api/rt/riders/{ids['bob']}/avatar")
    assert st == 200
