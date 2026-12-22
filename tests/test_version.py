import re
from fastapi.testclient import TestClient

from app.main import APP_VERSION, _read_app_version, app


def test_api_version_returns_valid_semver(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "test_version.db"))
    expected = _read_app_version()

    with TestClient(app) as client:
        resp = client.get("/api/version")

    assert resp.status_code == 200
    assert resp.json() == {"version": expected}
    assert app.version == APP_VERSION == expected
    assert re.match(r"^\d+\.\d+\.\d+", expected)
