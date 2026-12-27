from __future__ import annotations

import os
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _parse_req_names(path: Path) -> set[str]:
    names: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("-r "):
            continue
        pkg = re.split(r"[<>=!~;\[]", line, maxsplit=1)[0].strip().lower()
        if pkg:
            names.add(pkg)
    return names


def test_requirements_split_dev_dependencies():
    prod_reqs = ROOT / "requirements.txt"
    dev_reqs = ROOT / "requirements-dev.txt"

    assert prod_reqs.exists()
    assert dev_reqs.exists(), "requirements-dev.txt must exist"

    prod_pkgs = _parse_req_names(prod_reqs)
    dev_pkgs = _parse_req_names(dev_reqs)

    for dev_only in ("pytest", "httpx", "playwright"):
        assert dev_only not in prod_pkgs, f"{dev_only} should not be in requirements.txt"
        assert dev_only in dev_pkgs, f"{dev_only} should be in requirements-dev.txt"


def test_ci_workflow_avoids_double_playwright_and_installs_dev_reqs():
    ci_yml = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "requirements-dev.txt" in ci_yml
    # Backend pytest step must exclude tests/frontend so Playwright tests run only once
    pytest_lines = [line.strip() for line in ci_yml.splitlines() if "pytest" in line]
    assert len(pytest_lines) == 2
    assert any("--ignore=tests/frontend" in line for line in pytest_lines)
    assert any("tests/frontend" in line and "--ignore=" not in line for line in pytest_lines)


def test_release_workflow_syncs_version_file():
    release_yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "NEXT_VERSION" in release_yml
    assert "> VERSION" in release_yml or 'version_file.write_text' in release_yml


def test_smoke_live_server_restores_gastos_db_path(tmp_path, monkeypatch):
    from tests.frontend import test_smoke

    sentinel = str(tmp_path / "sentinel.db")
    monkeypatch.setenv("GASTOS_DB_PATH", sentinel)

    # Mock uvicorn.Server and urlopen so we only test env isolation without launching a server
    class DummyServer:
        def __init__(self, config):
            self.should_exit = False

        def run(self):
            pass

    class DummyResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(test_smoke.uvicorn, "Server", DummyServer)
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: DummyResp())

    class FakeTmpPathFactory:
        def mktemp(self, name):
            d = tmp_path / name
            d.mkdir(parents=True, exist_ok=True)
            return d

    # Call the underlying generator function of the fixture
    gen_fn = getattr(test_smoke.live_server, "__wrapped__", None)
    if gen_fn is None:
        pytest.fail("live_server fixture is not inspectable via __wrapped__")

    gen = gen_fn(FakeTmpPathFactory())
    next(gen)
    assert os.environ["GASTOS_DB_PATH"] != sentinel
    with pytest.raises(StopIteration):
        next(gen)

    assert os.environ.get("GASTOS_DB_PATH") == sentinel
