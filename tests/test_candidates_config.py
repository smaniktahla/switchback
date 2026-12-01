import runpy
from pathlib import Path

import pytest


def test_missing_candidates_path_stops_server(monkeypatch, tmp_path):
    missing_path = tmp_path / "missing-candidates.json"
    monkeypatch.setenv("SWITCHBACK_CANDIDATES", str(missing_path))
    server_path = Path(__file__).resolve().parents[1] / "app" / "server.py"

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(server_path))

    assert str(missing_path) in str(error.value)
    assert "SWITCHBACK_CANDIDATES" in str(error.value)
