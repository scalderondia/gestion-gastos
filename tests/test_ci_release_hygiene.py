from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _parse_req_names(path: Path) -> list[str]:
    names: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        pkg = re.split(r"[<>=!~;\[]", line, maxsplit=1)[0].strip().lower()
        if pkg:
            names.append(pkg)
    return names


def test_ci_workflow_avoids_duplicate_playwright_run():
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    # Backend pytest run must ignore frontend Playwright tests so they do not run twice
    assert re.search(r"pytest\b.*--ignore=tests/frontend", ci_text), (
        "CI backend pytest step must ignore tests/frontend to avoid running Playwright twice"
    )
    # Dedicated Playwright step runs frontend tests once
    assert re.search(r"pytest\b.*tests/frontend", ci_text)
    # CI installs dev dependencies
    assert "requirements-dev.txt" in ci_text


def test_version_file_matches_latest_git_tag():
    version_text = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert re.match(r"^\d+\.\d+\.\d+$", version_text), f"Invalid VERSION: {version_text!r}"

    branch_name = (
        os.environ.get("GITHUB_HEAD_REF")
        or os.environ.get("GITHUB_REF_NAME")
        or subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
            text=True,
        ).strip()
    )
    release_match = re.match(r"^release/v(\d+\.\d+\.\d+)$", branch_name)
    if release_match:
        expected_release_ver = release_match.group(1)
        assert version_text == expected_release_ver, (
            f"VERSION ({version_text}) must match release branch ({expected_release_ver})"
        )

    tags_out = subprocess.check_output(
        ["git", "-C", str(ROOT), "tag", "--list", "v*", "--sort=-v:refname"],
        text=True,
    ).splitlines()
    if tags_out:
        latest_tag = tags_out[0].strip().lstrip("v")
        ver_tuple = tuple(int(p) for p in version_text.split("."))
        tag_tuple = tuple(int(p) for p in latest_tag.split("."))
        assert ver_tuple >= tag_tuple, (
            f"VERSION ({version_text}) cannot be behind latest git tag ({latest_tag})"
        )


def test_release_workflow_syncs_version_file():
    release_text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "VERSION" in release_text
    # Must update VERSION and commit/push it when releasing
    assert re.search(r"git\s+add\s+VERSION", release_text), (
        "release.yml must stage VERSION when creating a release"
    )
    assert re.search(r"git\s+commit\b", release_text), (
        "release.yml must commit VERSION bump before tagging"
    )


def test_requirements_dev_separation():
    req_path = ROOT / "requirements.txt"
    dev_path = ROOT / "requirements-dev.txt"

    assert req_path.exists()
    assert dev_path.exists(), "requirements-dev.txt must exist"

    prod_pkgs = set(_parse_req_names(req_path))
    dev_lines = [l.strip() for l in dev_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    dev_pkgs = set(_parse_req_names(dev_path))

    for dev_only in ("pytest", "httpx", "playwright"):
        assert dev_only not in prod_pkgs, f"{dev_only} must not be in production requirements.txt"
        assert dev_only in dev_pkgs, f"{dev_only} must be in requirements-dev.txt"

    assert any(l == "-r requirements.txt" for l in dev_lines), (
        "requirements-dev.txt must include '-r requirements.txt'"
    )


def test_smoke_live_server_isolates_and_restores_env(tmp_path_factory, monkeypatch):
    from tests.frontend import test_smoke

    sentinel_db = "/tmp/original_sentinel_gastos.db"
    sentinel_pg = "postgresql+psycopg://invalid:invalid@127.0.0.1:59999/unused"
    monkeypatch.setenv("GASTOS_DB_PATH", sentinel_db)
    monkeypatch.setenv("DATABASE_URL", sentinel_pg)

    gen = test_smoke.live_server.__wrapped__(tmp_path_factory)
    url = next(gen)
    try:
        assert url.startswith("http://127.0.0.1:")
        assert os.environ.get("GASTOS_DB_PATH") != sentinel_db
        assert "DATABASE_URL" not in os.environ
    finally:
        try:
            next(gen)
        except StopIteration:
            pass

    assert os.environ.get("GASTOS_DB_PATH") == sentinel_db
    assert os.environ.get("DATABASE_URL") == sentinel_pg
