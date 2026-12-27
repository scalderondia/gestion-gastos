from __future__ import annotations

from datetime import date, datetime, timezone
import os
import uuid

from fastapi import HTTPException
import pytest

TEST_DB_URL = os.environ.get("TEST_DATABASE_URL")
pg_only = pytest.mark.skipif(not TEST_DB_URL, reason="TEST_DATABASE_URL not set")


def test_translate_qmark_to_named_params_respects_string_literals():
    from app.db_runtime import _translate_qmark_sql

    sql = "SELECT * FROM transactions WHERE description_clean = '¿qué?' AND id = ? AND note = 'it''s ?' AND month = ?"
    pg_sql, params = _translate_qmark_sql(sql, (42, "2026-01"))
    assert pg_sql == (
        "SELECT * FROM transactions WHERE description_clean = '¿qué?' AND id = :p0 AND note = 'it''s ?' AND month = :p1"
    )
    assert params == {"p0": 42, "p1": "2026-01"}


def test_compat_row_normalizes_types_and_supports_key_and_index():
    from app.db_runtime import CompatRow

    uid = uuid.uuid4()
    dt = datetime(2026, 3, 1, 12, 30, tzinfo=timezone.utc)
    d = date(2026, 3, 1)
    row = CompatRow({"id": uid, "created_at": dt, "purchase_date": d, "amount": 1500})

    assert row["id"] == str(uid)
    assert row[0] == str(uid)
    assert row["created_at"] == dt.isoformat()
    assert row["purchase_date"] == "2026-03-01"
    assert row["amount"] == 1500
    assert row[3] == 1500
    assert row.get("missing", "fallback") == "fallback"
    assert dict(row) == {
        "id": str(uid),
        "created_at": dt.isoformat(),
        "purchase_date": "2026-03-01",
        "amount": 1500,
    }


def test_dialect_helpers_sqlite_vs_pg():
    from app.db_runtime import CompatConnection

    class DummyConn:
        pass

    sqlite_conn = CompatConnection(DummyConn(), is_postgres=False)
    pg_conn_wrap = CompatConnection(DummyConn(), is_postgres=True)

    assert sqlite_conn.null_safe_eq_sql("credit_card_id") == "credit_card_id IS ?"
    assert pg_conn_wrap.null_safe_eq_sql("credit_card_id") == "credit_card_id IS NOT DISTINCT FROM ?"

    assert sqlite_conn.date_diff_days_sql("purchase_date") == "ABS(julianday(purchase_date) - julianday(?))"
    assert pg_conn_wrap.date_diff_days_sql("purchase_date") == "ABS(purchase_date - CAST(? AS DATE))"

    assert sqlite_conn.upsert_conflict_cols("key") == "key"
    assert pg_conn_wrap.upsert_conflict_cols("key") == "user_id, key"


def test_validate_runtime_config_fail_closed_when_pg_without_auth(monkeypatch):
    from app.db_runtime import validate_runtime_config

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    with pytest.raises(RuntimeError, match="GASTOS_AUTH_ENABLED=1"):
        validate_runtime_config()


def test_runtime_conn_fail_closed_without_user_id_in_pg(monkeypatch):
    from app.db_runtime import runtime_conn

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    with pytest.raises(HTTPException) as exc:
        with runtime_conn(None):
            pass
    assert exc.value.status_code == 401


def test_lifespan_skips_sqlite_init_when_postgres_enabled(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "should_not_be_created.db"))

    called = {"init_db": 0, "seed": 0, "migrate": 0, "sync": 0}
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "init_db", lambda *a, **kw: called.__setitem__("init_db", called["init_db"] + 1))
    monkeypatch.setattr(main_mod, "seed_initial_data", lambda *a, **kw: called.__setitem__("seed", called["seed"] + 1))
    monkeypatch.setattr(main_mod, "migrate", lambda *a, **kw: called.__setitem__("migrate", called["migrate"] + 1))
    monkeypatch.setattr(main_mod, "sync_missing_rules", lambda *a, **kw: called.__setitem__("sync", called["sync"] + 1))
    monkeypatch.setattr(main_mod, "dispose_engine", lambda: None)

    with TestClient(main_mod.app):
        pass

    assert called == {"init_db": 0, "seed": 0, "migrate": 0, "sync": 0}
    assert not (tmp_path / "should_not_be_created.db").exists()


# ---------------- PostgreSQL integration (opt-in) ----------------


@pytest.fixture()
def pg_app_client(monkeypatch):
    if not TEST_DB_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient
    from pathlib import Path

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    root = Path(__file__).resolve().parent.parent
    monkeypatch.setenv("DATABASE_URL", TEST_DB_URL)
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("JWT_SECRET", "test-secret-for-pg-integration-at-least-32-chars")
    monkeypatch.setenv("COOKIE_SECURE", "0")

    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    command.upgrade(cfg, "head")

    admin_eng = create_engine(TEST_DB_URL)
    with admin_eng.begin() as c:
        c.execute(text("ALTER ROLE gastos_app WITH LOGIN PASSWORD 'gastos_app_test'"))
    admin_eng.dispose()

    app_url = make_url(TEST_DB_URL).set(username="gastos_app", password="gastos_app_test").render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", app_url)

    from app.main import app
    from app.pg import dispose_engine

    dispose_engine()
    with TestClient(app) as client:
        yield client

    dispose_engine()
    monkeypatch.setenv("DATABASE_URL", TEST_DB_URL)
    command.downgrade(cfg, "base")


@pg_only
def test_pg_multi_tenant_isolation_and_anti_idor(pg_app_client):
    client = pg_app_client

    # Register User A -> auto-seeds categories & rules
    r_a = client.post("/api/auth/register", json={"email": "a@example.com", "password": "PasswordA123!"})
    assert r_a.status_code == 201
    csrf_a = client.cookies.get("gg_csrf_token")
    h_a = {"X-CSRF-Token": csrf_a}

    cats_a = client.get("/api/categories").json()
    assert len(cats_a) > 0

    card_a = client.post(
        "/api/credit-cards",
        json={"name": "CMR A", "credit_limit": 1000000, "billing_close_day": 25},
        headers=h_a,
    )
    assert card_a.status_code == 201
    card_a_id = card_a.json()["id"]

    tx_a = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-03-10",
            "billing_cycle": "2026-03",
            "description": "Supermercado A",
            "monto": 25000,
            "tx_type": "gasto",
            "account_type": "debit_checking",
        },
        headers=h_a,
    )
    assert tx_a.status_code in (200, 201)
    tx_a_id = tx_a.json()["id"]

    # Register User B -> fresh session cookies
    r_b = client.post("/api/auth/register", json={"email": "b@example.com", "password": "PasswordB123!"})
    assert r_b.status_code == 201
    csrf_b = client.cookies.get("gg_csrf_token")
    h_b = {"X-CSRF-Token": csrf_b}

    assert client.get("/api/credit-cards").json() == []
    assert client.get("/api/transactions").json()["items"] == []

    # Anti-IDOR checks
    assert client.patch(f"/api/credit-cards/{card_a_id}", json={"name": "Hacked"}, headers=h_b).status_code == 404
    assert client.patch(f"/api/transactions/{tx_a_id}", json={"comment": "Hacked"}, headers=h_b).status_code == 404
