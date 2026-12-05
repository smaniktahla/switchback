"""RideTribe end to end against a real server on an ephemeral port: register -> discover -> buddy -> share -> ride -> RSVP,
and the privacy rules enforced server-side (direct API reads, GPX exports, revocation, blocking).

Author: Claude (Claude Code on AI2). GraphHopper is stubbed with straight lines so the tests need no routing server.
"""
import http.client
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
HOME_A, HOME_B, HOME_C = [-77.10, 38.90], [-77.30, 38.95], [-77.50, 39.10]     # synthetic, not real addresses
MEETUP = [-78.10, 38.70]


def fake_gh(a, b, prof="car", instructions=False):
    d = math.hypot(b[0] - a[0], b[1] - a[1]) * 100000
    return [list(a), list(b)], d, d / 20, None


@pytest.fixture(scope="module")
def rt():
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"; os.environ["RIDETRIBE_OPEN_SIGNUP"] = "1"
    os.environ["RIDETRIBE_ENABLED"] = "1"; os.environ["RIDETRIBE_RIDER_INVITES"] = "1"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_under_test", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.gh_route = fake_gh
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    riders = {}
    for name in ("alice", "bob", "carol", "dave"):
        c = Client(port); st, _ = c.post("/api/rt/signup", {"username": name, "password": PW}); assert st == 200
        riders[name] = c
    ids = {n: c.get("/api/rt/me")[1]["id"] for n, c in riders.items()}
    yield m, riders, ids
    httpd.shutdown()


def test_ridetribe_landing_host_preserves_invite_query(rt, monkeypatch):
    server, riders, _ = rt
    monkeypatch.setattr(server, "RIDETRIBE_LANDING_HOST", "ridetribe.example")
    connection = http.client.HTTPConnection("127.0.0.1", riders["alice"].port)
    try:
        for host, location in (
            ("ridetribe.example", "/static/ridetribe.html?invite=example"),
            ("localhost", "/static/index.html"),
        ):
            connection.request("GET", "/?invite=example", headers={"Host": host})
            response = connection.getresponse()
            assert response.status == 302
            assert response.getheader("Location") == location
            response.read()
    finally:
        connection.close()


def test_first_login_onboarding_can_be_skipped_privately(rt):
    _, riders, _ = rt
    rider = Client(riders["alice"].port)
    assert rider.post("/api/rt/signup", {"username": "newrider", "password": PW})[0] == 200
    _, profile = rider.get("/api/rt/me")
    assert profile["onboarding_pending"] is True
    assert profile["discoverable"] is False

    status, profile = rider.post("/api/rt/profile", {"discoverable": False})
    assert status == 200
    assert profile["onboarding_pending"] is False
    assert profile["discoverable"] is False
    assert riders["alice"].get(f"/api/rt/riders/{profile['id']}")[0] == 404

    other_device = Client(riders["alice"].port)
    assert other_device.post("/api/login", {"username": "newrider", "password": PW})[0] == 200
    assert other_device.get("/api/rt/me")[1]["onboarding_pending"] is False


def test_profile_bikes_and_privacy_defaults(rt):
    m, r, ids = rt; a = r["alice"]
    st, me = a.post("/api/rt/profile", {"display_name": "Alice", "styles": ["twisties", "touring"], "dist_min_km": 80, "dist_max_km": 300,
                                       "home": {"point": HOME_A, "label": "Home"}})
    assert st == 200 and me["home"]["point"] == HOME_A and me["styles"] == ["touring", "twisties"]
    assert a.post("/api/rt/bikes", {"category": "sport-touring", "make_model": "Yamaha Tracer 9 GT"})[0] == 200
    assert a.post("/api/rt/bikes", {"category": "spaceship"})[0] == 400
    assert a.post("/api/rt/profile", {"styles": ["drifting"]})[0] == 400
    r["bob"].post("/api/rt/profile", {"display_name": "Bob", "styles": ["twisties"], "home": {"point": HOME_B}})
    r["carol"].post("/api/rt/profile", {"display_name": "Carol", "styles": ["scenic"], "home": {"point": HOME_C}})
    r["bob"].post("/api/rt/bikes", {"category": "naked", "make_model": "MT-09"})
    # a stranger sees category, never home or make/model
    st, v = r["carol"].get(f"/api/rt/riders/{ids['alice']}")
    assert st == 200 and "home" not in v and v["bikes"] == [{"id": v["bikes"][0]["id"], "category": "sport-touring"}]


def test_discovery_filters_and_never_shows_locations(rt):
    m, r, ids = rt
    st, d = r["bob"].get("/api/rt/discover?q=ali")
    assert st == 200 and [x["username"] for x in d["riders"]] == ["alice"]
    assert all("home" not in x and all("make_model" not in b for b in x["bikes"]) for x in d["riders"])
    names = lambda q: [x["username"] for x in r["bob"].get("/api/rt/discover" + q)[1]["riders"]]
    m.STORE.create_user("legacyuser", PW)                                           # a Switchback user who never opened RideTribe
    assert "legacyuser" not in names("")
    assert names("?style=scenic") == ["carol"] and names("?category=sport-touring") == ["alice"]
    r["dave"].post("/api/rt/profile", {"discoverable": False})
    assert "dave" not in names("") and r["bob"].get(f"/api/rt/riders/{ids['dave']}")[0] == 404


def test_buddies_and_directional_grants(rt):
    m, r, ids = rt; a, b, c = r["alice"], r["bob"], r["carol"]
    assert a.post("/api/rt/grant", {"id": ids["bob"], "field": "home", "on": True})[0] == 403      # not buddies yet
    assert a.post("/api/rt/buddy/request", {"id": ids["bob"]})[1]["status"] == "requested"
    assert b.get(f"/api/rt/riders/{ids['alice']}")[1]["relationship"] == "pending"
    assert b.post("/api/rt/buddy/accept", {"id": ids["alice"]})[1]["status"] == "buddy"
    a.post("/api/rt/buddy/request", {"id": ids["carol"]}); c.post("/api/rt/buddy/accept", {"id": ids["alice"]})
    # buddy alone grants nothing
    v = b.get(f"/api/rt/riders/{ids['alice']}")[1]
    assert v["relationship"] == "buddy" and "home" not in v and "make_model" not in v["bikes"][0]
    # Alice shares home + bike model with Bob only
    assert a.post("/api/rt/grant", {"id": ids["bob"], "field": "home", "on": True})[0] == 200
    assert a.post("/api/rt/grant", {"id": ids["bob"], "field": "bike_models", "on": True})[0] == 200
    vb, vc = b.get(f"/api/rt/riders/{ids['alice']}")[1], c.get(f"/api/rt/riders/{ids['alice']}")[1]
    assert vb["home"]["point"] == HOME_A and vb["bikes"][0]["make_model"] == "Yamaha Tracer 9 GT"
    assert "home" not in vc and "make_model" not in vc["bikes"][0]
    # directional: Bob never shared with Alice
    assert "home" not in a.get(f"/api/rt/riders/{ids['bob']}")[1]
    # discovery strips even granted fields
    d = b.get("/api/rt/discover?q=alice")[1]["riders"][0]
    assert "home" not in d and "make_model" not in d["bikes"][0]


def test_ride_flow_each_rider_sees_only_permitted_information(rt, monkeypatch):
    m, r, ids = rt; a, b, c = r["alice"], r["bob"], r["carol"]
    road = m.DATA["candidates"][0]
    st, roads = a.get(f"/api/rt/roads?lon={road['line'][0][0]}&lat={road['line'][0][1]}&max_km=30")
    assert st == 200 and road["id"] in [x["id"] for x in roads["roads"]] and "VA/MD/WV" in roads["coverage"]
    st, ride = a.post("/api/rt/rides", {"title": "Sperryville twisties", "ride_type": "twisties", "date": "2026-12-06",
                                       "meetup": {"point": MEETUP, "label": "Gas station"}, "roads": [road["id"]],
                                       "destination": {"point": [-78.40, 38.67], "label": "Lunch"}})
    assert st == 200; rid = ride["id"]
    assert a.post("/api/rt/rides", {"title": "x", "ride_type": "scenic", "meetup": {"point": MEETUP}, "roads": [road["id"]]})[0] == 400
    assert b.get(f"/api/rt/rides/{rid}")[0] == 404                                  # not invited: looks like it does not exist
    assert a.post("/api/rt/rides/invite", {"ride": rid, "id": ids["dave"]})[0] == 403  # not a buddy
    for n in ("bob", "carol"):
        assert a.post("/api/rt/rides/invite", {"ride": rid, "id": ids[n]})[0] == 200
    assert b.post("/api/rt/rides/invite", {"ride": rid, "id": ids["carol"]})[0] == 403   # only the organizer invites
    assert b.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})[0] == 200
    assert c.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "maybe"})[0] == 200
    vb, vc = b.get(f"/api/rt/rides/{rid}")[1], c.get(f"/api/rt/rides/{rid}")[1]
    # same group itinerary for everyone
    assert vb["group_route"]["points"] == vc["group_route"]["points"] and vb["meetup"]["point"] == MEETUP
    assert {x["username"]: x["rsvp"] for x in vb["attendees"]} == {"alice": "yes", "bob": "yes", "carol": "maybe"}
    # personal legs start at the viewer's own home only
    assert vb["my_legs"]["approach"]["points"][0] == HOME_B and vc["my_legs"]["approach"]["points"][0] == HOME_C
    # nobody's home appears anywhere in another rider's ride view (Bob holds a grant to Alice's home, still not in the ride)
    for view, own in ((vb, HOME_B), (vc, HOME_C)):
        blob = str({k: v for k, v in view.items() if k != "my_legs"})
        for h in (HOME_A, HOME_B, HOME_C):
            assert str(h[0]) not in blob, f"home {h} leaked into group data"
        assert all("home" not in x for x in view["attendees"])
    # Deliberate, narrow exception: every "yes" attendee's own travel time is visible to everyone on the ride
    # (never their home) -- alice (organizer, auto-yes) and bob (yes) show it, carol (maybe) does not
    by_name = {x["username"]: x for x in vb["attendees"]}
    assert isinstance(by_name["alice"].get("travel_minutes"), int) and isinstance(by_name["bob"].get("travel_minutes"), int)
    assert "travel_minutes" not in by_name["carol"]
    # Bob sees Alice's bike model (granted), Carol does not
    alice_b = [x for x in vb["attendees"] if x["username"] == "alice"][0]; alice_c = [x for x in vc["attendees"] if x["username"] == "alice"][0]
    assert alice_b["bikes"][0].get("make_model") == "Yamaha Tracer 9 GT" and "make_model" not in alice_c["bikes"][0]
    # GPX: group export has no homes; personal export has only the viewer's own home
    st, g = c.get(f"/api/rt/rides/{rid}/gpx")
    gtxt = g.decode() if isinstance(g, bytes) else str(g)
    assert st == 200 and "<trk>" in gtxt and all(f"{h[1]:.6f}" not in gtxt for h in (HOME_A, HOME_B, HOME_C))
    st, p = c.get(f"/api/rt/rides/{rid}/gpx?personal=1"); ptxt = p.decode() if isinstance(p, bytes) else str(p)
    assert f"{HOME_C[1]:.6f}" in ptxt and f"{HOME_A[1]:.6f}" not in ptxt and f"{HOME_B[1]:.6f}" not in ptxt
    assert r["dave"].get(f"/api/rt/rides/{rid}/gpx")[0] == 404
    assert r["dave"].get(f"/api/rt/rides/{rid}/gpx?personal=1")[0] == 404
    monkeypatch.setattr(m.RT, "gpx", lambda route, name: route)
    personal = m.RT.ride_gpx(ids["carol"], rid, personal=True)
    approach, *_, returning = personal["parts"]
    assert approach["label"] == "your approach"
    assert returning["label"] == "your return"
    for part, leg in ((approach, "approach"), (returning, "return")):
        assert part["kind"] == "connector"
        assert personal["points"][part["i0"]:part["i1"] + 1] == vc["my_legs"][leg]["points"]


def test_disabled_attendee_is_hidden_and_blocking_revokes_ride_access(rt):
    m, riders, _ = rt
    organizer, invitee = Client(riders["alice"].port), Client(riders["alice"].port)
    for client, username in ((organizer, "ridehost"), (invitee, "rideguest")):
        assert client.post("/api/rt/signup", {"username": username, "password": PW})[0] == 200
    organizer_id = organizer.get("/api/rt/me")[1]["id"]
    invitee_id = invitee.get("/api/rt/me")[1]["id"]
    assert organizer.post("/api/rt/buddy/request", {"id": invitee_id})[0] == 200
    assert invitee.post("/api/rt/buddy/accept", {"id": organizer_id})[0] == 200

    rides = []
    for host, guest, guest_id in ((organizer, invitee, invitee_id), (invitee, organizer, organizer_id)):
        status, ride = host.post("/api/rt/rides", {"ride_type": "scenic", "meetup": {"point": MEETUP}})
        assert status == 200
        assert host.post("/api/rt/rides/invite", {"ride": ride["id"], "id": guest_id})[0] == 200
        path = f"/api/rt/rides/{ride['id']}"
        assert guest.get(path)[0] == 200
        assert guest.get(f"{path}/gpx")[0] == 200
        rides.append(path)

    m.STORE.set_disabled(invitee_id, True)
    status, ride = organizer.get(rides[0])
    assert status == 200
    assert [attendee["id"] for attendee in ride["attendees"]] == [organizer_id]
    assert organizer.get(f"/api/rt/riders/{invitee_id}")[0] == 404
    m.STORE.set_disabled(invitee_id, False)
    assert invitee.post("/api/login", {"username": "rideguest", "password": PW})[0] == 200

    assert invitee.post("/api/rt/block", {"id": organizer_id})[0] == 200
    for path, guest, host in ((rides[0], invitee, organizer), (rides[1], organizer, invitee)):
        assert guest.get(path)[0] == 404
        assert guest.get(f"{path}/gpx")[0] == 404
        assert host.get(path)[0] == 200


def test_revocation_and_blocking(rt):
    m, r, ids = rt; a, b, c = r["alice"], r["bob"], r["carol"]
    assert a.post("/api/rt/grant", {"id": ids["bob"], "field": "home", "on": False})[0] == 200
    assert "home" not in b.get(f"/api/rt/riders/{ids['alice']}")[1]                 # revoked immediately
    a.post("/api/rt/grant", {"id": ids["bob"], "field": "home", "on": True})
    assert a.post("/api/rt/buddy/remove", {"id": ids["bob"]})[0] == 200
    assert "home" not in b.get(f"/api/rt/riders/{ids['alice']}")[1]                 # removing a buddy drops grants
    assert c.post("/api/rt/block", {"id": ids["alice"]})[0] == 200
    assert a.get(f"/api/rt/riders/{ids['carol']}")[0] == 404 and c.get(f"/api/rt/riders/{ids['alice']}")[0] == 404
    assert "carol" not in [x["username"] for x in a.get("/api/rt/discover")[1]["riders"]]
    assert a.post("/api/rt/buddy/request", {"id": ids["carol"]})[0] == 404


def test_auth_and_input_hardening(rt):
    m, r, ids = rt; anon = Client(r["alice"].port)
    for path in ("/api/rt/me", "/api/rt/discover", f"/api/rt/riders/{ids['alice']}", "/api/rt/rides/1", "/api/rt/rides/1/gpx"):
        assert anon.get(path)[0] == 401
    assert r["alice"].post("/api/rt/profile", {"display_name": "x"}, csrf=False)[0] == 403
    assert r["alice"].get("/api/rt/riders/notanumber")[0] == 400
    assert r["alice"].post("/api/rt/profile", {"home": {"point": [500, 0]}})[0] == 400


def test_invite_link_makes_buddies_and_signup_can_be_closed(rt):
    m, r, ids = rt
    m.RIDER_INVITES = False
    assert r["bob"].post("/api/rt/invite-link")[0] == 403                          # rider invites are a separate opt-in
    m.RIDER_INVITES = True
    st, t = r["bob"].post("/api/rt/invite-link"); assert st == 200
    e = Client(r["bob"].port); assert e.post("/api/accept", {"token": t["token"], "username": "erin", "password": PW})[0] == 200
    assert e.get(f"/api/rt/riders/{ids['bob']}")[1]["relationship"] == "buddy"
    m.OPEN_SIGNUP = False
    assert Client(r["bob"].port).post("/api/rt/signup", {"username": "frank", "password": PW})[0] == 403
    m.OPEN_SIGNUP = True


def test_email_invite_uses_same_link_and_survives_mail_failure(rt, monkeypatch):
    server, riders, ids = rt
    from ridetribe_mail import ApiError
    import ridetribe_mail

    monkeypatch.setattr(server, "RIDETRIBE_LANDING_HOST", "ridetribe.example")
    emails = []
    monkeypatch.setattr(ridetribe_mail, "send_mail", lambda message, sender=None: emails.append(message))
    organizer = riders["dave"]
    path = "/api/rt/invite-link"
    assert organizer.post(path, {"email": "first@example.org,second@example.org"})[0] == 400
    assert organizer.post(path, {"email": "friend@example.org\nBcc: other@example.org"})[0] == 400
    assert not emails

    status, invite = organizer.post(path, {"email": "friend@example.org"})
    assert status == 200 and invite["emailed"] is True
    message, = emails
    assert message["To"] == "friend@example.org"
    assert invite["url"].startswith("https://ridetribe.example/")
    assert invite["url"] in message.get_content()
    guest = Client(organizer.port)
    assert guest.post("/api/accept", {"username": "emailguest", "password": PW, "token": invite["token"]})[0] == 200
    assert guest.get(f"/api/rt/riders/{ids['dave']}")[1]["relationship"] == "buddy"
    assert Client(organizer.port).post("/api/accept", {"username": "reuseguest", "password": PW, "token": invite["token"]})[0] == 410

    def unavailable(message, sender=None):
        raise ApiError(503, "Unavailable")

    monkeypatch.setattr(ridetribe_mail, "send_mail", unavailable)
    status, fallback = organizer.post(path, {"email": "friend@example.org"})
    assert status == 200 and fallback["emailed"] is False
    assert fallback["url"].endswith(fallback["token"])
    assert organizer.post(path)[0] == 200


def test_ride_day_voice_requires_confirmed_membership_and_issues_audio_only_tokens(rt, monkeypatch):
    import datetime
    import jwt
    from ridetribe_voice import RideVoice

    server, riders, _ = rt
    organizer = riders["alice"]
    viewer = Client(organizer.port)
    assert viewer.post("/api/rt/signup", {"username": "voicerider", "password": PW})[0] == 200
    viewer_id = viewer.get("/api/rt/me")[1]["id"]
    now = datetime.datetime(2030, 1, 2, 15, tzinfo=datetime.timezone.utc)
    status, ride = organizer.post("/api/rt/rides", {
        "title": "Voice test", "date": "2030-01-02", "visibility": "open",
        "meetup": {"point": MEETUP, "label": "Meetup"},
    })
    assert status == 200
    ride_id = ride["id"]
    path = "/api/rt/talk"
    monkeypatch.setenv("RIDETRIBE_VOICE_URL", "wss://voice.example.org")
    monkeypatch.setenv("RIDETRIBE_VOICE_API_KEY", "test-key")
    secret = "test-secret-for-livekit-" * 2
    monkeypatch.setenv("RIDETRIBE_VOICE_API_SECRET", secret)
    voice = RideVoice(server.RT)
    monkeypatch.setattr(voice, "now", lambda: now)
    monkeypatch.setattr(server, "VOICE", voice)
    assert not RideVoice(server.RT, auth_enabled=False).enabled
    assert Client(organizer.port).post(path, {"ride": ride_id})[0] == 401
    assert viewer.post(path, {"ride": ride_id})[0] == 404
    assert viewer.get(path)[1]["rides"] == []

    assert viewer.post("/api/rt/rides/join", {"ride": ride_id})[0] == 200
    assert viewer.get(path)[1]["rides"] == [{"id": ride_id, "title": "Voice test"}]
    status, credentials = viewer.post(path, {"ride": ride_id})
    assert status == 200 and credentials["url"] == "wss://voice.example.org"
    claims = jwt.decode(credentials["token"], secret, algorithms=["HS256"], options={"verify_exp": False, "verify_nbf": False})
    assert claims["exp"] - claims["nbf"] == 300
    assert claims["sub"] == f"rider-{viewer_id}"
    assert claims["video"] == {
        "room": f"ridetribe-ride-{ride_id}", "roomJoin": True, "canPublish": True,
        "canPublishSources": ["microphone"], "canSubscribe": True, "canPublishData": False,
    }
    assert viewer.post("/api/rt/rides/rsvp", {"ride": ride_id, "rsvp": "maybe"})[0] == 200
    assert viewer.post(path, {"ride": ride_id})[0] == 404
    assert organizer.post(path, {"ride": ride_id})[0] == 200
    monkeypatch.setattr(voice, "now", lambda: now + datetime.timedelta(days=1))
    assert organizer.post(path, {"ride": ride_id})[0] == 404


def test_live_ride_sharing_is_opt_in_and_limited_to_confirmed_riders(rt, monkeypatch):
    from datetime import date
    from uuid import uuid4

    server, riders, ids = rt
    organizer = riders["alice"]
    viewer = Client(organizer.port)
    assert viewer.post("/api/rt/signup", {"username": "live-rider", "password": PW})[0] == 200
    viewer_id = viewer.get("/api/rt/me")[1]["id"]

    status, ride = organizer.post("/api/rt/rides", {
        "title": "Live test", "date": date.today().isoformat(), "visibility": "open",
        "meetup": {"point": MEETUP, "label": "Meetup"},
    })
    assert status == 200
    rid = ride["id"]
    path = f"/api/rt/rides/{rid}/live"
    organizer_session, viewer_session = str(uuid4()), str(uuid4())
    assert Client(organizer.port).get(path)[0] == 401
    assert viewer.get(path)[0] == 404
    assert viewer.post(path, {"point": HOME_B, "session": viewer_session})[0] == 404
    assert organizer.get(path)[1]["riders"] == []

    assert viewer.post("/api/rt/rides/join", {"ride": rid})[0] == 200
    assert organizer.post(path, {"point": HOME_A, "session": organizer_session})[0] == 200
    assert viewer.post(path, {"point": HOME_B, "session": viewer_session})[0] == 200
    for rider in (organizer, viewer):
        status, data = rider.get(path)
        assert status == 200 and data["meetup"] == "Meetup"
        positions = {p["id"]: p for p in data["riders"]}
        assert set(positions) == {ids["alice"], viewer_id}
        assert positions[ids["alice"]]["point"] == HOME_A
        assert positions[viewer_id]["point"] == HOME_B
        assert all(isinstance(p["eta"], int) for p in positions.values())

    assert viewer.post(path, {"session": str(uuid4()), "stop": True})[0] == 200
    assert len(organizer.get(path)[1]["riders"]) == 2
    assert viewer.post(path, {"session": viewer_session, "stop": True})[0] == 200
    assert [p["id"] for p in organizer.get(path)[1]["riders"]] == [ids["alice"]]
    assert viewer.post(path, {"point": HOME_B, "session": viewer_session})[0] == 200
    assert viewer.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "maybe"})[0] == 200
    assert viewer.get(path)[0] == 404
    assert viewer.post("/api/rt/rides/rsvp", {"ride": rid, "rsvp": "yes"})[0] == 200
    assert [p["id"] for p in viewer.get(path)[1]["riders"]] == [ids["alice"]]

    def unavailable(*args):
        raise RuntimeError("Router offline")

    monkeypatch.setattr(server.RT, "gh_route", unavailable)
    assert viewer.post(path, {"point": HOME_B, "session": viewer_session})[0] == 200
    assert next(p for p in organizer.get(path)[1]["riders"] if p["id"] == viewer_id)["eta"] is None
    with server.RT.s.lock:
        server.RT.live_fixes[(rid, ids["alice"])]["updated"] -= 100
    assert [p["id"] for p in viewer.get(path)[1]["riders"]] == [viewer_id]
    assert organizer.post("/api/rt/block", {"id": viewer_id})[0] == 200
    assert viewer.get(path)[0] == 404
    assert organizer.get(path)[1]["riders"] == []
