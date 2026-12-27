import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import APP_VERSION, VERSION_FILE, _read_app_version, app


def test_api_version_returns_valid_semver(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "test_version.db"))
    expected = _read_app_version()

    with TestClient(app) as client:
        resp = client.get("/api/version")

    assert resp.status_code == 200
    assert resp.json() == {"version": expected}
    assert app.version == APP_VERSION == expected
    assert re.match(r"^\d+\.\d+\.\d+", expected)


def test_version_file_matches_latest_git_tag():
    repo_root = Path(__file__).resolve().parent.parent
    tag = subprocess.check_output(
        ["git", "-C", str(repo_root), "describe", "--tags", "--match", "v*", "--abbrev=0"],
        text=True,
    ).strip()
    assert VERSION_FILE.read_text(encoding="utf-8").strip() == tag.lstrip("v")
