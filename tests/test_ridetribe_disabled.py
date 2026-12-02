"""With RIDETRIBE_ENABLED unset, a Switchback server behaves exactly as before: no RideTribe routes, page or tables.

Author: Claude (Claude Code on AI2).
Contributors: Codex (disabled equipment routes).
"""
import importlib.util
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_accounts import Client  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app"


def test_ridetribe_off_by_default():
    for k in ("RIDETRIBE_ENABLED", "RIDETRIBE_OPEN_SIGNUP", "RIDETRIBE_RIDER_INVITES"):
        os.environ.pop(k, None)
    os.environ["SWITCHBACK_DATA"] = tempfile.mkdtemp(); os.environ["SWITCHBACK_AUTH"] = "on"
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("server_rt_off", APP / "server.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), m.H); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port = httpd.server_address[1]; a = Client(port)
        a.post("/api/setup", {"code": m.STORE.setup_code(), "username": "boss", "password": "correct horse battery"})
        assert a.get("/api/rt/me")[0] == 404 and a.get("/api/rt/discover")[0] == 404 and a.get("/static/ridetribe.html")[0] == 404
        assert Client(port).post("/api/rt/signup", {"username": "x", "password": "correct horse battery"})[0] == 404
        assert a.post("/api/rt/profile", {"display_name": "x"})[0] == 404
        equipment = "/api/rt/rides/1/equipment"
        assert a.get(equipment)[0] == 404
        for path in ("/items", "/items/1/offer", "/items/1/assign", "/items/1/respond"):
            assert a.post(equipment + path)[0] == 404
        assert a.call("DELETE", equipment + "/items/1")[0] == 404
        assert not m.STORE.q("SELECT name FROM sqlite_master WHERE name LIKE 'rt_%'")
        st, inv = a.post("/api/invite", {"role": "rider", "note": "buddy:1"})       # admin invites still work, buddy note ignored
        assert Client(port).post("/api/accept", {"token": inv["token"], "username": "newbie", "password": "correct horse battery"})[0] == 200
    finally:
        httpd.shutdown()
