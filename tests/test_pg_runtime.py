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


# ---------------- Unit tests for app/pg.py & app/db_runtime.py (no live PG required) ----------------


def test_pg_get_database_url_normalization_and_blank(monkeypatch):
    from app.pg import get_database_url

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert get_database_url() is None

    monkeypatch.setenv("DATABASE_URL", "   ")
    assert get_database_url() is None

    monkeypatch.setenv("DATABASE_URL", "  postgres://user:pass@localhost:5432/gastos  ")
    assert get_database_url() == "postgresql+psycopg://user:pass@localhost:5432/gastos"

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pass@localhost:5432/gastos")
    assert get_database_url() == "postgresql+psycopg://user:pass@localhost:5432/gastos"


def test_pg_get_engine_creation_recreation_and_dispose(monkeypatch):
    import app.pg as pg_mod

    pg_mod.dispose_engine()
    created: list[str] = []

    class FakeEngine:
        def __init__(self, url: str):
            self.url = url
            self.disposed = False

        def dispose(self):
            self.disposed = True

    def fake_create_engine(url, **kwargs):
        created.append(url)
        return FakeEngine(url)

    monkeypatch.setattr("sqlalchemy.create_engine", fake_create_engine)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h/db1")
    e1 = pg_mod.get_engine()
    assert isinstance(e1, FakeEngine)
    assert e1.url == "postgresql+psycopg://u:p@h/db1"
    assert pg_mod.get_engine() is e1
    assert len(created) == 1

    # Changing DATABASE_URL disposes old engine and creates a new one
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db2")
    e2 = pg_mod.get_engine()
    assert e1.disposed is True
    assert e2 is not e1
    assert e2.url == "postgresql+psycopg://u:p@h/db2"

    pg_mod.dispose_engine()
    assert e2.disposed is True
    assert pg_mod._engine is None
    assert pg_mod._engine_url is None


def test_pg_conn_uses_get_engine_and_propagates_exceptions(monkeypatch):
    import app.pg as pg_mod

    events: list[str] = []

    class FakeBeginCtx:
        def __enter__(self):
            events.append("begin_enter")
            return self

        def __exit__(self, exc_type, exc, tb):
            events.append("rollback" if exc_type else "commit")
            return False

    class FakeConn:
        def begin(self):
            return FakeBeginCtx()

        def execute(self, stmt, params=None):
            events.append(f"exec:{stmt}:{params}")

    class FakeConnectCtx:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, exc_type, exc, tb):
            return False

    class FakeEngine:
        def connect(self):
            return FakeConnectCtx()

    monkeypatch.setattr(pg_mod, "get_engine", lambda: FakeEngine())

    uid = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match="boom"):
        with pg_mod.pg_conn(uid) as conn:
            assert conn is not None
            raise RuntimeError("boom")

    assert "begin_enter" in events
    assert "rollback" in events
    assert any("set_config" in e for e in events)


def test_check_pg_health_paths(monkeypatch):
    import app.pg as pg_mod

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert pg_mod.check_pg_health() is False

    class OkConn:
        def execute(self, stmt):
            return 1

    class OkCtx:
        def __enter__(self):
            return OkConn()

        def __exit__(self, *a):
            return False

    class OkEngine:
        def connect(self):
            return OkCtx()

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    monkeypatch.setattr(pg_mod, "get_engine", lambda: OkEngine())
    assert pg_mod.check_pg_health() is True

    class FailEngine:
        def connect(self):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(pg_mod, "get_engine", lambda: FailEngine())
    assert pg_mod.check_pg_health() is False


def test_translate_qmark_sql_none_mapping_empty_and_mismatch():
    from app.db_runtime import _translate_qmark_sql

    sql_no_params, p_none = _translate_qmark_sql("SELECT 1", None)
    assert sql_no_params == "SELECT 1"
    assert p_none == {}

    sql_map, p_map = _translate_qmark_sql("SELECT * FROM t WHERE id = :id", {"id": 7})
    assert sql_map == "SELECT * FROM t WHERE id = :id"
    assert p_map == {"id": 7}

    sql_empty, p_empty = _translate_qmark_sql("SELECT 1", ())
    assert sql_empty == "SELECT 1"
    assert p_empty == {}

    with pytest.raises(IndexError):
        _translate_qmark_sql("SELECT * FROM t WHERE a = ? AND b = ?", (1,))


def test_compat_row_len_contains_repr_and_errors():
    from app.db_runtime import CompatRow

    row = CompatRow({"a": 10, "b": "hola"})
    assert len(row) == 2
    assert "a" in row
    assert "missing" not in row
    assert "CompatRow" in repr(row)
    with pytest.raises(KeyError):
        _ = row["missing"]
    with pytest.raises(IndexError):
        _ = row[5]


def test_compat_result_and_connection_sqlite_and_pg(tmp_path, monkeypatch):
    import sqlite3
    from app.db_runtime import CompatConnection, CompatResult, CompatRow

    # SQLite real connection
    db_file = tmp_path / "compat.db"
    raw = sqlite3.connect(db_file)
    raw.row_factory = sqlite3.Row
    cc = CompatConnection(raw, is_postgres=False)
    cc.execute("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    new_id = cc.insert_returning_id("INSERT INTO items (name) VALUES (?)", ("uno",))
    assert new_id == 1
    res = cc.execute("SELECT id, name FROM items WHERE id = ?", (new_id,))
    row = res.fetchone()
    assert row["name"] == "uno"
    assert cc.execute("SELECT id, name FROM items WHERE id = ?", (999,)).fetchone() is None
    assert len(cc.execute("SELECT id, name FROM items").fetchall()) == 1
    cc.commit()
    raw.close()

    # Mocked PG connection for CompatResult and insert_returning_id
    executed_sql: list[tuple[str, dict]] = []

    class FakePgResult:
        def __init__(self, scalar_val=99, rowcount=1):
            self._scalar = scalar_val
            self.rowcount = rowcount

        def mappings(self):
            return self

        def fetchone(self):
            return {"id": self._scalar} if self._scalar is not None else None

        def fetchall(self):
            return [{"id": self._scalar}] if self._scalar is not None else []

    class FakePgConn:
        def execute(self, stmt, params=None):
            executed_sql.append((str(stmt), params or {}))
            return FakePgResult()

    pg_cc = CompatConnection(FakePgConn(), is_postgres=True)
    id1 = pg_cc.insert_returning_id("INSERT INTO items (name) VALUES (?);", ("dos",))
    assert id1 == 99
    assert executed_sql[-1][0].endswith("RETURNING id")
    assert ";" not in executed_sql[-1][0]

    id2 = pg_cc.insert_returning_id("INSERT INTO items (name) VALUES (?) RETURNING id", ("tres",))
    assert id2 == 99
    assert executed_sql[-1][0].count("RETURNING") == 1

    # CompatResult with rowcount=None and empty fetch
    empty_res = CompatResult(FakePgResult(scalar_val=None, rowcount=None))
    assert empty_res.rowcount == 0
    assert empty_res.fetchone() is None
    assert empty_res.fetchall() == []


def test_runtime_config_tenant_and_helpers(monkeypatch, tmp_path):
    from app.auth import AuthUser
    from app.db_runtime import (
        get_tenant_user_id,
        runtime_conn,
        set_pg_tenant,
        system_conn,
        validate_runtime_config,
    )

    # validate_runtime_config success paths
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    validate_runtime_config()

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    validate_runtime_config()

    # get_tenant_user_id
    assert get_tenant_user_id(AuthUser(id="u-1", email="a@b.com", display_name="A")) == "u-1"
    with pytest.raises(HTTPException) as exc:
        get_tenant_user_id(None)
    assert exc.value.status_code == 401

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert get_tenant_user_id(None) is None

    # SQLite runtime_conn & system_conn
    db_path = tmp_path / "rt.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    with runtime_conn(None) as c:
        assert c.is_postgres is False
        c.execute("CREATE TABLE t (x INTEGER)")
    with system_conn() as c:
        assert c.is_postgres is False
        assert c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0

    # set_pg_tenant
    class DummyPg:
        def __init__(self):
            self.calls = []

        def execute(self, stmt, params=None):
            self.calls.append((str(stmt), params))

    import app.db_runtime as dr_mod

    dummy = DummyPg()
    pg_wrap = dr_mod.CompatConnection(dummy, is_postgres=True)
    valid_uid = str(uuid.uuid4())
    set_pg_tenant(pg_wrap, valid_uid)
    assert dummy.calls[0][1] == {"p0": valid_uid}

    with pytest.raises(ValueError):
        set_pg_tenant(pg_wrap, "not-a-uuid")

    sqlite_wrap = dr_mod.CompatConnection(dummy, is_postgres=False)
    set_pg_tenant(sqlite_wrap, "not-a-uuid")  # no-op in SQLite


def test_no_sqlite_datetime_now_in_runtime_code():
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    runtime_files = list((repo_root / "app" / "routers").glob("*.py")) + [
        repo_root / "app" / name
        for name in (
            "auth.py",
            "billing.py",
            "analytics.py",
            "projections.py",
            "privacy.py",
            "helpers.py",
            "categorizer.py",
            "db_runtime.py",
        )
    ]
    offenders: list[str] = []
    for path in runtime_files:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        if "datetime('now')" in text:
            offenders.append(str(path.relative_to(repo_root)))
    assert offenders == [], f"Found SQLite-only datetime('now') in runtime code: {offenders}"


def test_ingest_debit_statement_reconciles_legacy_negative_amounts(tmp_path):
    from types import SimpleNamespace
    from app.db import get_conn, init_db
    from app.db_runtime import CompatConnection
    from app.migrations import migrate
    from app.utils import make_legacy_signed_debit_dedup_key
    from app.routers.uploads import _ingest_debit_statement

    db_path = tmp_path / "debit_reconcile.db"
    init_db(db_path)
    migrate(db_path)

    with get_conn(db_path) as raw_conn:
        conn = CompatConnection(raw_conn, is_postgres=False)
        # Insert a legacy signed negative debit transaction and a matching negative-monto existing tx
        legacy_key = make_legacy_signed_debit_dedup_key("2026-02-10", "COMPRA TEST", -5000, 0, 1)
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, saldo, is_income,
                cuotas_pendientes, valor_cuota, tx_type, categorized_by, updated_at
            )
            VALUES (?, 1, 'debit_checking', '2026-02-10', '2026-02', '2026-02',
                    'COMPRA TEST', 'Compra Test', 'Titular', -5000, NULL, 0,
                    0, -5000, 'gasto', 'uncategorized', '2020-01-01 00:00:00')
            """,
            (legacy_key,),
        )
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, saldo, is_income,
                cuotas_pendientes, valor_cuota, tx_type, categorized_by, updated_at
            )
            VALUES ('new-positive-key', 1, 'debit_checking', '2026-02-11', '2026-02', '2026-02',
                    'COMPRA POS', 'Compra Pos', 'Titular', -3000, 10000, 0,
                    0, -3000, 'gasto', 'uncategorized', '2020-01-01 00:00:00')
            """
        )

        stmt = SimpleNamespace(
            statement_date="2026-02-28",
            billing_cycle="2026-02",
            account_number="123456",
            saldo_disponible=50000,
            transactions=[
                SimpleNamespace(
                    dedup_key="reconciled-key-1",
                    purchase_date="2026-02-10",
                    purchase_month="2026-02",
                    billing_cycle="2026-02",
                    description_raw="COMPRA TEST",
                    description_clean="Compra Test",
                    monto=5000,
                    saldo=20000,
                    is_income=False,
                    tx_type="gasto",
                    occurrence_index=1,
                ),
                SimpleNamespace(
                    dedup_key="new-positive-key",
                    purchase_date="2026-02-11",
                    purchase_month="2026-02",
                    billing_cycle="2026-02",
                    description_raw="COMPRA POS",
                    description_clean="Compra Pos",
                    monto=3000,
                    saldo=10000,
                    is_income=False,
                    tx_type="gasto",
                    occurrence_index=1,
                ),
            ],
        )

        summary = _ingest_debit_statement(conn, "cartola.pdf", stmt)
        assert summary["skipped_rows"] == 2
        row1 = conn.execute(
            "SELECT monto, valor_cuota, updated_at FROM transactions WHERE dedup_key = 'reconciled-key-1'"
        ).fetchone()
        assert row1["monto"] == 5000
        assert row1["valor_cuota"] == 5000
        assert row1["updated_at"] != "2020-01-01 00:00:00"

        row2 = conn.execute(
            "SELECT monto, valor_cuota, updated_at FROM transactions WHERE dedup_key = 'new-positive-key'"
        ).fetchone()
        assert row2["monto"] == 3000
        assert row2["valor_cuota"] == 3000
        assert row2["updated_at"] != "2020-01-01 00:00:00"

