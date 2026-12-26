from __future__ import annotations

import os
from pathlib import Path

from app.db import get_conn
from app.migrations import CURRENT_SCHEMA_VERSION


def test_fast_test_pragma_synchronous_toggle(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "sync_check.db"

    monkeypatch.setenv("GASTOS_FAST_TEST", "1")
    with get_conn(db_file) as conn:
        assert conn.execute("PRAGMA synchronous;").fetchone()[0] == 0

    monkeypatch.delenv("GASTOS_FAST_TEST", raising=False)
    with get_conn(db_file) as conn:
        assert conn.execute("PRAGMA synchronous;").fetchone()[0] != 0


def test_template_db_is_seeded_migrated_and_isolated(template_db_path: Path, client):
    with get_conn(template_db_path) as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == CURRENT_SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM categories;").fetchone()[0] > 0

    active_db = Path(os.environ["GASTOS_DB_PATH"])
    assert active_db != template_db_path
    assert active_db.exists()
    assert client.get("/api/health").status_code == 200
