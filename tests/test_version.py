from pathlib import Path
from fastapi.testclient import TestClient

from app.main import APP_VERSION, app


def test_api_version_matches_version_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "test_version.db"))
    expected = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()

    with TestClient(app) as client:
        resp = client.get("/api/version")

    assert resp.status_code == 200
    assert resp.json() == {"version": expected}
    assert app.version == APP_VERSION == expected
