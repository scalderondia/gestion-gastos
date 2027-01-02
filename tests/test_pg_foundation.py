import importlib.util
import os
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
VERSIONS = ROOT / "alembic" / "versions"
TEST_DB_URL = os.environ.get("TEST_DATABASE_URL")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_url_selection(monkeypatch):
    from app import pg

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert pg.get_database_url() is None and not pg.is_postgres_enabled()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
    assert pg.get_database_url() == "postgresql+psycopg://u:p@h/db"
    assert pg.is_postgres_enabled()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    assert pg.get_database_url() == "postgresql+psycopg://u:p@h/db"


def test_engine_requires_url(monkeypatch):
    from app import pg

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        pg.get_engine()


def test_pg_conn_rejects_bad_uuid():
    from app import pg

    with pytest.raises(ValueError):
        with pg.pg_conn("not-a-uuid", engine=object()):
            pass


def test_health_without_postgres(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "t.db"))
    from app.main import app

    with TestClient(app) as c:
        assert c.get("/api/health").json() == {"status": "ok"}


def test_single_alembic_head_and_chain():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0015"]
    assert [r.revision for r in script.walk_revisions()] == [
        "0015",
        "0014",
        "0013",
        "0012",
        "0011",
        "0010",
        "0009",
        "0008",
        "0007",
        "0006",
        "0005",
        "0004",
        "0003",
        "0002",
        "0001",
    ]


def test_tenant_user_id_defaults_migration():
    import inspect

    m7 = _load("0007_tenant_user_id_defaults")
    assert m7.revision == "0007"
    assert m7.down_revision == "0006"
    assert len(m7.TENANT_TABLES) == 13
    src_up = inspect.getsource(m7.upgrade)
    src_down = inspect.getsource(m7.downgrade)
    assert m7.DEFAULT_EXPR == "nullif(current_setting('app.current_user_id', true), '')::uuid"
    assert "SET DEFAULT" in src_up
    assert "DROP DEFAULT" in src_down


def test_billing_migration_enables_rls_on_subscriptions():
    import inspect

    m5 = _load("0005_billing_tables")
    src = inspect.getsource(m5.upgrade)
    assert "ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY" in src
    assert "ALTER TABLE subscriptions FORCE ROW LEVEL SECURITY" in src
    assert "CREATE POLICY tenant_isolation ON subscriptions" in src


def test_every_table_has_rls_and_tenant_column():
    m1, m2 = _load("0001_baseline_schema"), _load("0002_rls_policies")
    assert m1.TABLES == m2.TABLES and len(m1.TABLES) == 11
    ddl = "\n".join(m1.DDL)
    for t in m1.TABLES:
        assert f"CREATE TABLE {t} (" in ddl
    assert ddl.count("user_id UUID NOT NULL REFERENCES users(id)") == 11
    import inspect

    src = inspect.getsource(m2.upgrade)
    assert "ENABLE ROW LEVEL SECURITY" in src and "FORCE ROW LEVEL SECURITY" in src
    assert "WITH CHECK" in src

    m4 = _load("0004_object_storage_r2")
    src4 = inspect.getsource(m4.upgrade)
    assert "CREATE TABLE IF NOT EXISTS receipts" in src4
    assert "user_id UUID NOT NULL REFERENCES users(id)" in src4
    assert "ENABLE ROW LEVEL SECURITY" in src4 and "FORCE ROW LEVEL SECURITY" in src4


# ---------------- PostgreSQL integration (opt-in) ----------------
pg_only = pytest.mark.skipif(not TEST_DB_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture()
def pg_schema(monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    monkeypatch.setenv("DATABASE_URL", TEST_DB_URL)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    command.upgrade(cfg, "head")
    admin = create_engine(TEST_DB_URL)
    try:
        yield admin
    finally:
        admin.dispose()
        command.downgrade(cfg, "base")


@pg_only
def test_rls_isolation(pg_schema):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from app.pg import pg_conn

    a, b = uuid.uuid4(), uuid.uuid4()
    with pg_schema.begin() as c:
        for u in (a, b):
            c.execute(text("INSERT INTO users(id,email) VALUES (:i,:e)"), {"i": u, "e": f"{u}@x"})

    def run_as_app(user, sql, params=None):
        with pg_conn(user, engine=pg_schema) as conn:
            conn.execute(text("SET LOCAL ROLE gastos_app"))
            return conn.execute(text(sql), params or {}).fetchall()

    ins = "INSERT INTO categories(user_id,name) VALUES (:u,'Comida') RETURNING id"
    run_as_app(a, ins, {"u": a})
    assert len(run_as_app(a, "SELECT * FROM categories")) == 1
    assert run_as_app(b, "SELECT * FROM categories") == []
    assert run_as_app(None, "SELECT * FROM categories") == []
    with pytest.raises(DBAPIError):
        run_as_app(b, ins, {"u": a})


@pg_only
def test_app_role_not_privileged(pg_schema):
    from sqlalchemy import text

    with pg_schema.connect() as c:
        row = c.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname='gastos_app'")).one()
    assert tuple(row) == (False, False)
