from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.migrations import migrate
from app.seed_data import seed_initial_data, sync_missing_rules


@pytest.fixture(scope="session", autouse=True)
def _enable_fast_test_sqlite():
    """Disable SQLite fsync during pytest runs while keeping production defaults intact."""
    prev = os.environ.get("GASTOS_FAST_TEST")
    os.environ["GASTOS_FAST_TEST"] = "1"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("GASTOS_FAST_TEST", None)
        else:
            os.environ["GASTOS_FAST_TEST"] = prev


@pytest.fixture(scope="session")
def template_db_path(tmp_path_factory: pytest.TempPathFactory, _enable_fast_test_sqlite: None) -> Path:
    """Initialize, seed, and migrate a single template SQLite DB once per pytest session."""
    template_dir = tmp_path_factory.mktemp("template_db")
    db_file = template_dir / "template_gastos.db"

    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)
    sync_missing_rules(db_file)

    # Flush WAL frames into the main DB file so shutil.copy produces a self-contained copy.
    with get_conn(db_file) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    return db_file


@pytest.fixture()
def client(tmp_path: Path, template_db_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide a FastAPI TestClient backed by a fresh copy of the session template DB."""
    db_file = tmp_path / "test_gastos.db"
    shutil.copy(template_db_path, db_file)
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app) as tc:
        yield tc
