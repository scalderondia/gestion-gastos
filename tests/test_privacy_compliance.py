from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import uuid
import zipfile

from fastapi.testclient import TestClient
import pytest

from app import auth as auth_mod
from app.db import backup_database, get_conn
from app.main import app

TEST_DB_URL = os.environ.get("TEST_DATABASE_URL")
pg_only = pytest.mark.skipif(not TEST_DB_URL, reason="TEST_DATABASE_URL not set")

ALL_DOMAIN_TABLES = (
    "categories",
    "subcategories",
    "credit_cards",
    "bank_accounts",
    "uploads",
    "transactions",
    "transaction_reconciliations",
    "rules",
    "app_settings",
    "fixed_expenses",
    "pending_items",
    "projection_partner_incomes",
    "monthly_category_budgets",
    "net_worth_snapshots",
)


@pytest.fixture()
def privacy_auth_env(tmp_path, monkeypatch):
    db_path = tmp_path / "privacy_auth.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "super-secret-test-key-at-least-32-chars-long")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    auth_mod.reset_rate_limiter()
    yield db_path
    auth_mod.reset_rate_limiter()


@pytest.fixture()
def privacy_local_env(tmp_path, monkeypatch):
    db_path = tmp_path / "privacy_local.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    monkeypatch.setenv("JWT_SECRET", "super-secret-test-key-at-least-32-chars-long")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    auth_mod.reset_rate_limiter()
    yield db_path
    auth_mod.reset_rate_limiter()


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(auth_mod.CSRF_COOKIE)
    return {"X-CSRF-Token": token} if token else {}


def _register(client: TestClient, email: str = "privacy@example.com", password: str = "StrongPass123!", display_name: str = "Titular Prueba"):
    res = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "display_name": display_name},
    )
    assert res.status_code == 201, res.text
    return res.json()["user"]


def _seed_all_domain_tables() -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO categories (name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?)",
            ("PrivCat", "#112233", 150000, 99),
        )
        cat_id = conn.execute("SELECT id FROM categories WHERE name = 'PrivCat'").fetchone()["id"]
        conn.execute(
            "INSERT OR IGNORE INTO subcategories (category_id, name) VALUES (?, ?)",
            (cat_id, "PrivSub"),
        )
        sub_id = conn.execute(
            "SELECT id FROM subcategories WHERE category_id = ? AND name = 'PrivSub'",
            (cat_id,),
        ).fetchone()["id"]
        conn.execute(
            "INSERT OR IGNORE INTO credit_cards (name, bank, last4, credit_limit) VALUES (?, ?, ?, ?)",
            ("CMR Priv", "Falabella", "9876", 2000000),
        )
        card_id = conn.execute("SELECT id FROM credit_cards WHERE name = 'CMR Priv'").fetchone()["id"]
        conn.execute(
            "INSERT INTO uploads (filename, account_type, credit_card_id, billing_cycle, total_rows, inserted_rows, storage_key, storage_bucket) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("cartola_priv.pdf", "credit_cmr", card_id, "2026-11", 1, 1, "local/statements/cartola_priv.pdf", "test-bucket"),
        )
        upload_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, valor_cuota, tx_type, category_id, subcategory_id, upload_id, credit_card_id
            ) VALUES (?, 1, 'credit_cmr', '2026-11-05', '2026-11', '2026-11', 'SUPERMERCADO PRIV', 'Supermercado Priv', 'Titular', 45900, 45900, 'gasto', ?, ?, ?, ?)
            """,
            ("priv-dedup-1", cat_id, sub_id, upload_id, card_id),
        )
        tx_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO receipts (transaction_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket)
            VALUES (?, 'boleta_priv.pdf', 'application/pdf', 1234, 'deadbeef', 'local/receipts/boleta_priv.pdf', 'test-bucket')
            """,
            (tx_id,),
        )
        conn.execute(
            "INSERT INTO rules (pattern, match_type, tx_type, category_id, subcategory_id, priority) VALUES (?, 'contains', 'gasto', ?, ?, 50)",
            ("SUPERMERCADO PRIV", cat_id, sub_id),
        )
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('priv_key', 'priv_val')")
        conn.execute("INSERT INTO fixed_expenses (name, amount, entry_type) VALUES ('Arriendo Priv', 500000, 'expense')")
        conn.execute("INSERT INTO pending_items (month, name, amount, direction) VALUES ('2026-11', 'Luz Priv', 32000, 'payable')")
        conn.execute("INSERT OR REPLACE INTO projection_partner_incomes (month, amount) VALUES ('2026-11', 900000)")
        conn.execute(
            "INSERT OR REPLACE INTO monthly_category_budgets (month, category_id, budget) VALUES ('2026-11', ?, 180000)",
            (cat_id,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO net_worth_snapshots (month, total_assets, total_liabilities, net_worth, source) VALUES ('2026-11', 500000, 100000, 400000, 'manual')"
        )


def test_export_zip_contains_all_tables_manifest_and_readme(privacy_auth_env):
    with TestClient(app) as client:
        _register(client)
        _seed_all_domain_tables()

        res = client.get("/api/privacy/export")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("application/zip")
        assert "no-store" in res.headers.get("cache-control", "").lower()
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert "attachment; filename=" in res.headers.get("content-disposition", "")

        with zipfile.ZipFile(io.BytesIO(res.content), "r") as zf:
            names = set(zf.namelist())
            for table in ALL_DOMAIN_TABLES:
                assert f"{table}.csv" in names
            assert "account_profile.csv" in names
            assert "manifest.json" in names
            assert "README.txt" in names
            readme = zf.read("README.txt").decode("utf-8")
            assert "Ley 21.719" in readme


def test_export_csv_utf8_bom_and_manifest_sha256_integrity(privacy_auth_env):
    with TestClient(app) as client:
        _register(client)
        _seed_all_domain_tables()

        res = client.get("/api/privacy/export")
        assert res.status_code == 200

        with zipfile.ZipFile(io.BytesIO(res.content), "r") as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["format_version"] == "1.0"
            assert manifest["backend"] == "sqlite"
            assert manifest["user"]["email"] == "privacy@example.com"

            entries = {item["filename"]: item for item in manifest["files"]}
            assert len(entries) == len(ALL_DOMAIN_TABLES) + 1  # + account_profile.csv

            for filename, meta in entries.items():
                raw = zf.read(filename)
                assert raw.startswith(b"\xef\xbb\xbf"), f"{filename} missing UTF-8 BOM"
                assert hashlib.sha256(raw).hexdigest() == meta["sha256"]

                text_content = raw.decode("utf-8-sig")
                rows = list(csv.reader(io.StringIO(text_content), delimiter=";"))
                assert len(rows) >= 1  # header always present
                assert len(rows) - 1 == meta["row_count"]

            tx_text = zf.read("transactions.csv").decode("utf-8-sig")
            tx_rows = list(csv.DictReader(io.StringIO(tx_text), delimiter=";"))
            assert any(r["description_clean"] == "Supermercado Priv" and r["category_name"] == "PrivCat" for r in tx_rows)


def test_export_never_leaks_secrets(privacy_auth_env):
    with TestClient(app) as client:
        _register(client, password="MyUltraSecretPassword123!")
        res = client.get("/api/privacy/export")
        assert res.status_code == 200

        with zipfile.ZipFile(io.BytesIO(res.content), "r") as zf:
            for name in zf.namelist():
                content = zf.read(name).decode("utf-8", errors="replace")
                assert "password_hash" not in content
                assert "$argon2id$" not in content
                assert "token_hash" not in content
                assert "refresh_tokens" not in name


def test_export_requires_auth_when_enabled(privacy_auth_env):
    with TestClient(app) as client:
        unauth = client.get("/api/privacy/export")
        assert unauth.status_code == 401

        _register(client)
        authed = client.get("/api/privacy/export")
        assert authed.status_code == 200


def test_export_works_in_local_mode_without_auth(privacy_local_env):
    with TestClient(app) as client:
        _seed_all_domain_tables()
        res = client.get("/api/privacy/export")
        assert res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(res.content), "r") as zf:
            names = set(zf.namelist())
            assert "account_profile.csv" not in names
            assert "transactions.csv" in names
            assert "manifest.json" in names
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["user"] is None


def test_export_rate_limited(privacy_auth_env):
    with TestClient(app) as client:
        _register(client)
        for _ in range(5):
            assert client.get("/api/privacy/export").status_code == 200
        blocked = client.get("/api/privacy/export")
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers


def test_purge_rejects_invalid_confirmation_and_bad_password(privacy_auth_env):
    with TestClient(app) as client:
        _register(client, password="CorrectPassword123!")

        no_csrf = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "CorrectPassword123!"},
        )
        assert no_csrf.status_code == 403

        bad_phrase = client.post(
            "/api/privacy/purge",
            json={"confirmation": "BORRAR", "password": "CorrectPassword123!"},
            headers=_csrf_headers(client),
        )
        assert bad_phrase.status_code == 400

        missing_pw = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR"},
            headers=_csrf_headers(client),
        )
        assert missing_pw.status_code == 401

        bad_pw = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "WrongPassword999!"},
            headers=_csrf_headers(client),
        )
        assert bad_pw.status_code == 401


def test_purge_deletes_all_tenant_data_user_tokens_and_backups(privacy_auth_env):
    with TestClient(app) as client:
        _register(client, password="PurgePassword123!")
        _seed_all_domain_tables()
        backup_file = backup_database(privacy_auth_env, reason="pre_purge")
        assert backup_file is not None and backup_file.exists()

        old_access = client.cookies.get(auth_mod.ACCESS_COOKIE)
        old_refresh = client.cookies.get(auth_mod.REFRESH_COOKIE)
        old_csrf = client.cookies.get(auth_mod.CSRF_COOKIE)
        assert old_access and old_refresh

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "PurgePassword123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 200
        body = res.json()
        assert body["purged"] is True
        assert body["backend"] == "sqlite"
        assert body["backups_removed"] >= 1
        assert body["deleted_counts"]["transactions"] >= 1
        assert body["deleted_counts"]["users"] == 1
        assert body["deleted_counts"]["refresh_tokens"] >= 1
        assert not backup_file.exists()

        # Cookies cleared
        set_cookies = "\n".join(res.headers.get_list("set-cookie")).lower()
        assert "gg_access_token=" in set_cookies
        assert "gg_refresh_token=" in set_cookies

        # DB completely empty across all domain tables + receipts + subscriptions + users + refresh_tokens
        with get_conn() as conn:
            for table in (*ALL_DOMAIN_TABLES, "receipts", "subscriptions", "users", "refresh_tokens"):
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                assert count == 0, f"Expected 0 rows in {table}, found {count}"

        # Old tokens must be rejected immediately
        client.cookies.set(auth_mod.ACCESS_COOKIE, old_access)
        client.cookies.set(auth_mod.REFRESH_COOKIE, old_refresh)
        client.cookies.set(auth_mod.CSRF_COOKIE, old_csrf)
        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/transactions").status_code == 401
        assert client.post("/api/auth/refresh", headers={"X-CSRF-Token": old_csrf}).status_code == 401


def test_purge_local_mode_without_auth(privacy_local_env):
    with TestClient(app) as client:
        _seed_all_domain_tables()
        backup_file = backup_database(privacy_local_env, reason="local_test")
        assert backup_file is not None and backup_file.exists()

        bad = client.post("/api/privacy/purge", json={"confirmation": "NOPE"})
        assert bad.status_code == 400

        res = client.post("/api/privacy/purge", json={"confirmation": "ELIMINAR"})
        assert res.status_code == 200
        body = res.json()
        assert body["purged"] is True
        assert body["backups_removed"] >= 1
        assert not backup_file.exists()

        with get_conn() as conn:
            for table in (*ALL_DOMAIN_TABLES, "receipts", "subscriptions"):
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                assert count == 0


def test_purge_rate_limited(privacy_auth_env):
    with TestClient(app) as client:
        _register(client, password="PurgeRatePassword123!")
        for _ in range(5):
            r = client.post(
                "/api/privacy/purge",
                json={"confirmation": "ELIMINAR", "password": "WrongPassword!"},
                headers=_csrf_headers(client),
            )
            assert r.status_code == 401
        blocked = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "WrongPassword!"},
            headers=_csrf_headers(client),
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers


@pg_only
def test_pg_export_and_purge_strict_tenant_isolation(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine.url import make_url

    from app.pg import dispose_engine
    from app.privacy import build_user_export_zip, purge_account

    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(root, "alembic"))
    monkeypatch.setenv("DATABASE_URL", TEST_DB_URL)
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "unused.db"))

    command.upgrade(cfg, "head")
    admin = create_engine(TEST_DB_URL)
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    app_role = "gastos_test_app"
    app_password = "gastos_test_app_pw"
    app_db_url = (
        make_url(TEST_DB_URL)
        .set(username=app_role, password=app_password)
        .render_as_string(hide_password=False)
    )
    try:
        with admin.begin() as c:
            c.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
            c.execute(
                text(
                    f"CREATE ROLE {app_role} LOGIN NOSUPERUSER NOBYPASSRLS "
                    f"PASSWORD '{app_password}' IN ROLE gastos_app"
                )
            )
            for uid, email in ((user_a, f"{user_a}@example.com"), (user_b, f"{user_b}@example.com")):
                c.execute(
                    text("INSERT INTO users (id, email, password_hash, display_name, is_active) VALUES (:id, :email, :ph, :dn, TRUE)"),
                    {"id": uid, "email": email, "ph": auth_mod.hash_password("PgPassword123!"), "dn": f"User {uid[:6]}"},
                )
                c.execute(
                    text("INSERT INTO categories (user_id, name, color, monthly_budget) VALUES (:uid, :name, '#112233', 100000)"),
                    {"uid": uid, "name": f"Cat-{uid[:6]}"},
                )
                c.execute(
                    text("INSERT INTO fixed_expenses (user_id, name, amount) VALUES (:uid, :name, 50000)"),
                    {"uid": uid, "name": f"Fix-{uid[:6]}"},
                )
                c.execute(
                    text(
                        "INSERT INTO uploads (user_id, filename, account_type, total_rows, inserted_rows, storage_key, storage_bucket) "
                        "VALUES (:uid, 'stmt.pdf', 'credit_cmr', 1, 1, :skey, 'test-bucket')"
                    ),
                    {"uid": uid, "skey": f"tenants/{uid}/statements/stmt.pdf"},
                )
                c.execute(
                    text(
                        "INSERT INTO receipts (user_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket) "
                        "VALUES (:uid, 'rcpt.pdf', 'application/pdf', 100, 'abc', :rkey, 'test-bucket')"
                    ),
                    {"uid": uid, "rkey": f"tenants/{uid}/receipts/rcpt.pdf"},
                )
                c.execute(
                    text(
                        "INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id, plan_code, status) "
                        "VALUES (:uid, :cus, :sub, 'price_123', 'pro_monthly', 'active')"
                    ),
                    {"uid": uid, "cus": f"cus_{uid[:8]}", "sub": f"sub_{uid[:8]}"},
                )

        # Mock R2 & Stripe so PG isolation test verifies tenant-scoped external cleanup
        deleted_r2_keys: list[str] = []
        canceled_subs: list[str] = []

        class _FakePgR2:
            def delete_object(self, key: str) -> None:
                deleted_r2_keys.append(key)

        class _FakePgStripeSubs:
            def cancel(self, sub_id: str, *, options=None):
                canceled_subs.append(sub_id)
                return {"id": sub_id, "status": "canceled"}

        class _FakePgStripe:
            subscriptions = _FakePgStripeSubs()

        monkeypatch.setattr("app.privacy.is_r2_enabled", lambda: True)
        monkeypatch.setattr("app.privacy.get_storage_client", lambda: _FakePgR2())
        monkeypatch.setattr("app.privacy.is_billing_enabled", lambda: True)
        monkeypatch.setattr("app.billing.is_billing_enabled", lambda: True)
        monkeypatch.setattr("app.billing.get_stripe_client", lambda: _FakePgStripe())

        # Run export and purge as the non-superuser gastos_app role so RLS is enforced.
        dispose_engine()
        monkeypatch.setenv("DATABASE_URL", app_db_url)

        auth_a = auth_mod.AuthUser(id=user_a, email=f"{user_a}@example.com", display_name=f"User {user_a[:6]}")
        zip_bytes, _ = build_user_export_zip(auth_a)
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            cats_csv = zf.read("categories.csv").decode("utf-8-sig")
            assert f"Cat-{user_a[:6]}" in cats_csv
            assert f"Cat-{user_b[:6]}" not in cats_csv

        purge_res = purge_account(auth_a)
        assert purge_res["backend"] == "postgres"
        assert purge_res["deleted_counts"]["categories"] == 1
        assert purge_res["deleted_counts"]["receipts"] == 1
        assert purge_res["deleted_counts"]["subscriptions"] == 1
        assert purge_res["deleted_counts"]["users"] == 1
        assert purge_res["stripe_subscriptions_canceled"] == 1
        assert purge_res["r2_objects_deleted"] == 2
        assert purge_res["r2_objects_failed"] == 0
        assert set(deleted_r2_keys) == {
            f"tenants/{user_a}/statements/stmt.pdf",
            f"tenants/{user_a}/receipts/rcpt.pdf",
        }
        assert canceled_subs == [f"sub_{user_a[:8]}"]

        with admin.connect() as c:
            assert c.execute(text("SELECT COUNT(*) FROM users WHERE id = :id"), {"id": user_a}).scalar() == 0
            assert c.execute(text("SELECT COUNT(*) FROM users WHERE id = :id"), {"id": user_b}).scalar() == 1
            assert c.execute(text("SELECT COUNT(*) FROM categories WHERE user_id = :id"), {"id": user_b}).scalar() == 1
            assert c.execute(text("SELECT COUNT(*) FROM receipts WHERE user_id = :id"), {"id": user_b}).scalar() == 1
            assert c.execute(text("SELECT COUNT(*) FROM subscriptions WHERE user_id = :id"), {"id": user_b}).scalar() == 1
    finally:
        dispose_engine()
        with admin.begin() as c:
            c.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
        admin.dispose()
        monkeypatch.setenv("DATABASE_URL", TEST_DB_URL)
        command.downgrade(cfg, "base")


# ---------------- Additional unit & edge-case coverage ----------------


def test_privacy_serialize_cell_and_csv_bytes_edge_cases():
    from datetime import date, datetime, timezone
    from app.privacy import _rows_to_csv_bytes, _serialize_cell

    uid = uuid.uuid4()
    dt = datetime(2026, 5, 1, 14, 30, 0, tzinfo=timezone.utc)
    d = date(2026, 5, 1)

    assert _serialize_cell(None) == ""
    assert _serialize_cell(True) == "true"
    assert _serialize_cell(False) == "false"
    assert _serialize_cell(dt) == dt.isoformat()
    assert _serialize_cell(d) == "2026-05-01"
    assert _serialize_cell(uid) == str(uid)
    assert _serialize_cell(0.95) == "0.95"
    assert _serialize_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert _serialize_cell("+1+1") == "'+1+1"
    assert _serialize_cell("-100") == "'-100"
    assert _serialize_cell("@cmd") == "'@cmd"
    assert _serialize_cell("\tcmd") == "'\tcmd"
    assert _serialize_cell("\rcmd") == "'\rcmd"

    raw = _rows_to_csv_bytes(
        ["col1", "col2"],
        [("a;b", 'quote "here"\nline2 áéíóúñ')],
    )
    text_out = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text_out), delimiter=";"))
    assert rows[0] == ["col1", "col2"]
    assert rows[1] == ["a;b", 'quote "here"\nline2 áéíóúñ']


def test_privacy_export_includes_reconciliations_nullable_joins_and_manifest(privacy_local_env):
    from app.db import init_db
    from app.migrations import migrate

    init_db(privacy_local_env)
    migrate(privacy_local_env)

    with get_conn(privacy_local_env) as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                purchase_date, purchase_month, billing_cycle, account_type, tx_type,
                description_raw, description_clean, monto,
                cuotas_pendientes, valor_cuota,
                category_id, subcategory_id, credit_card_id,
                dedup_key, occurrence_index, exclude_from_summary
            ) VALUES
            ('2026-04-01', '2026-04', '2026-04', 'debit_checking', 'traspaso_propio',
             '=CMD|calc', '=CMD|calc', 50000, 0, 50000,
             NULL, NULL, NULL, 'rec-src-1', 1, 1),
            ('2026-04-01', '2026-04', '2026-04', 'credit_cmr', 'pago_tarjeta',
             'PAGO CMR', 'PAGO CMR', -50000, 0, -50000,
             NULL, NULL, NULL, 'rec-tgt-1', 1, 1)
            """
        )
        ids = [r[0] for r in conn.execute("SELECT id FROM transactions ORDER BY id ASC").fetchall()]
        conn.execute(
            """
            INSERT INTO transaction_reconciliations (
                source_tx_id, target_tx_id, kind, status, confidence,
                match_reason, created_by
            ) VALUES (?, ?, 'card_payment', 'confirmed', 98, 'same day & amount', 'auto')
            """,
            (ids[0], ids[1]),
        )

    with TestClient(app) as client:
        resp = client.get("/api/privacy/export")
        assert resp.status_code == 200
        assert resp.headers.get("pragma") == "no-cache"
        cd = resp.headers.get("content-disposition", "")
        assert "gestion-gastos-export-" in cd
        assert cd.endswith('.zip"') or cd.endswith(".zip")

        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["backend"] == "sqlite"
            assert "Ley 21.719 (Chile)" in manifest["compliance"]
            assert manifest["exported_at"]

            rec_rows = list(csv.DictReader(io.StringIO(zf.read("transaction_reconciliations.csv").decode("utf-8-sig")), delimiter=";"))
            assert len(rec_rows) == 1
            assert rec_rows[0]["confidence"] == "98"
            assert rec_rows[0]["status"] == "confirmed"

            tx_rows = list(csv.DictReader(io.StringIO(zf.read("transactions.csv").decode("utf-8-sig")), delimiter=";"))
            assert len(tx_rows) == 2
            assert any(r["description_clean"] == "'=CMD|calc" for r in tx_rows)
            assert all(r["category_name"] == "" and r["subcategory_name"] == "" and r["credit_card_name"] == "" for r in tx_rows)


def test_privacy_export_auth_user_missing_from_users_table(privacy_auth_env):
    from app.auth import AuthUser
    from app.db import init_db
    from app.migrations import migrate
    from app.privacy import build_user_export_zip

    init_db(privacy_auth_env)
    migrate(privacy_auth_env)

    ghost = AuthUser(id=str(uuid.uuid4()), email="ghost@example.com", display_name="Ghost")
    zip_bytes, _ = build_user_export_zip(ghost)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        profile_entry = next(f for f in manifest["files"] if f["filename"] == "account_profile.csv")
        assert profile_entry["row_count"] == 0


def test_privacy_purge_local_deleted_counts_and_backup_preservation(privacy_local_env):
    from app.db import init_db
    from app.migrations import migrate
    from app.privacy import purge_account

    init_db(privacy_local_env)
    migrate(privacy_local_env)
    backup_database(privacy_local_env)
    unrelated = privacy_local_env.parent / "backups" / "unrelated_keep.txt"
    unrelated.write_text("keep me", encoding="utf-8")

    res = purge_account(None)
    assert "users" not in res["deleted_counts"]
    assert "refresh_tokens" not in res["deleted_counts"]
    assert res["backups_removed"] >= 1
    assert unrelated.exists()
    assert res["purged_at"]

    # Purge when backups dir does not exist
    for p in (privacy_local_env.parent / "backups").iterdir():
        p.unlink()
    (privacy_local_env.parent / "backups").rmdir()
    res2 = purge_account(None)
    assert res2["backups_removed"] == 0


def test_privacy_router_validation_and_security_edge_cases(privacy_auth_env, privacy_local_env, monkeypatch):
    # Auth mode edge cases
    monkeypatch.setenv("GASTOS_DB_PATH", str(privacy_auth_env))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    auth_mod.reset_rate_limiter()

    with TestClient(app) as client:
        # Unauthenticated purge -> 401
        assert client.post("/api/privacy/purge", json={"confirmation": "ELIMINAR"}).status_code == 401

        reg = client.post(
            "/api/auth/register",
            json={"email": "edge@example.com", "password": "Password123!", "display_name": "Edge"},
        )
        assert reg.status_code == 201
        csrf = client.cookies.get("gg_csrf_token")

        # Forged CSRF token -> 403
        r_forged = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "Password123!"},
            headers={"X-CSRF-Token": "forged-token"},
        )
        assert r_forged.status_code == 403

        # Empty password string -> 401
        r_empty_pw = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": ""},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_empty_pw.status_code == 401

        # Lowercase confirmation -> 400
        r_lower = client.post(
            "/api/privacy/purge",
            json={"confirmation": "eliminar", "password": "Password123!"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_lower.status_code == 400

        # Pydantic 422s: missing confirmation, empty confirmation, >32 chars, password >128 chars
        assert client.post("/api/privacy/purge", json={}, headers={"X-CSRF-Token": csrf}).status_code == 422
        assert client.post("/api/privacy/purge", json={"confirmation": ""}, headers={"X-CSRF-Token": csrf}).status_code == 422
        assert client.post("/api/privacy/purge", json={"confirmation": "E" * 33}, headers={"X-CSRF-Token": csrf}).status_code == 422
        assert client.post("/api/privacy/purge", json={"confirmation": "ELIMINAR", "password": "x" * 129}, headers={"X-CSRF-Token": csrf}).status_code == 422

        # Whitespace-padded confirmation "  ELIMINAR  " -> 200
        r_ok = client.post(
            "/api/privacy/purge",
            json={"confirmation": "  ELIMINAR  ", "password": "Password123!"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_ok.status_code == 200

    # Local mode rate limiting
    monkeypatch.setenv("GASTOS_DB_PATH", str(privacy_local_env))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    auth_mod.reset_rate_limiter()
    with TestClient(app) as client:
        for _ in range(5):
            assert client.get("/api/privacy/export").status_code == 200
        assert client.get("/api/privacy/export").status_code == 429

        for _ in range(5):
            assert client.post("/api/privacy/purge", json={"confirmation": "ELIMINAR"}).status_code == 200
        assert client.post("/api/privacy/purge", json={"confirmation": "ELIMINAR"}).status_code == 429


# ---------------- Issue #99: Stripe cancel + R2/receipts purge ----------------


def test_purge_deletes_receipts_and_r2_objects(privacy_auth_env, monkeypatch):
    deleted_keys: list[str] = []

    class _FakeR2Client:
        def delete_object(self, key: str) -> None:
            deleted_keys.append(key)

    monkeypatch.setattr("app.privacy.is_r2_enabled", lambda: True)
    monkeypatch.setattr("app.privacy.get_storage_client", lambda: _FakeR2Client())

    with TestClient(app) as client:
        _register(client, password="R2PurgePass123!")
        _seed_all_domain_tables()

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "R2PurgePass123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["deleted_counts"]["receipts"] >= 1
        assert body["r2_objects_deleted"] == 2
        assert body["r2_objects_failed"] == 0
        assert set(deleted_keys) == {
            "local/statements/cartola_priv.pdf",
            "local/receipts/boleta_priv.pdf",
        }
        with get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0


def test_purge_continues_when_single_r2_delete_fails(privacy_auth_env, monkeypatch):
    from app.storage import StorageError

    attempted_keys: list[str] = []

    class _PartialFailR2Client:
        def delete_object(self, key: str) -> None:
            attempted_keys.append(key)
            if "boleta_priv" in key:
                raise StorageError("simulated R2 500")

    monkeypatch.setattr("app.privacy.is_r2_enabled", lambda: True)
    monkeypatch.setattr("app.privacy.get_storage_client", lambda: _PartialFailR2Client())

    with TestClient(app) as client:
        _register(client, password="R2PartialPass123!")
        _seed_all_domain_tables()

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "R2PartialPass123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["purged"] is True
        assert body["r2_objects_deleted"] == 1
        assert body["r2_objects_failed"] == 1
        assert len(attempted_keys) == 2
        with get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_purge_cancels_active_stripe_subscription(privacy_auth_env, monkeypatch):
    cancel_calls: list[tuple[str, dict | None]] = []

    class _FakeSubs:
        def cancel(self, sub_id: str, *, options=None):
            cancel_calls.append((sub_id, options))
            return {"id": sub_id, "status": "canceled"}

    class _FakeStripe:
        subscriptions = _FakeSubs()

    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "1")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_dummy_secret")
    monkeypatch.setenv("STRIPE_PRICE_PRO_MONTHLY", "price_dummy_monthly")
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: _FakeStripe())

    with TestClient(app) as client:
        user = _register(client, password="StripePurge123!")
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id, plan_code, status)
                VALUES (?, 'cus_1', 'sub_active_1', 'price_dummy_monthly', 'pro_monthly', 'active')
                """,
                (user["id"],),
            )
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id, plan_code, status)
                VALUES (?, 'cus_1', 'sub_old_canceled', 'price_dummy_monthly', 'pro_monthly', 'canceled')
                """,
                (user["id"],),
            )

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "StripePurge123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["stripe_subscriptions_canceled"] == 1
        assert body["deleted_counts"]["subscriptions"] == 2
        assert cancel_calls == [
            ("sub_active_1", {"idempotency_key": f"purge_cancel_sub:{user['id']}:sub_active_1"})
        ]
        with get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] == 0


def test_purge_treats_already_canceled_stripe_subscription_idempotently(privacy_auth_env, monkeypatch):
    import stripe

    class _AlreadyGoneSubs:
        def cancel(self, sub_id: str, *, options=None):
            raise stripe.InvalidRequestError("No such subscription: sub_gone", param="subscription", code="resource_missing")

    class _FakeStripe:
        subscriptions = _AlreadyGoneSubs()

    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "1")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_dummy_secret")
    monkeypatch.setenv("STRIPE_PRICE_PRO_MONTHLY", "price_dummy_monthly")
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: _FakeStripe())

    with TestClient(app) as client:
        user = _register(client, password="StripeGone123!")
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id, plan_code, status)
                VALUES (?, 'cus_2', 'sub_gone', 'price_dummy_monthly', 'pro_monthly', 'trialing')
                """,
                (user["id"],),
            )

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "StripeGone123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 200, res.text
        assert res.json()["purged"] is True
        with get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] == 0


def test_purge_aborts_with_502_if_stripe_cancel_fails(privacy_auth_env, monkeypatch):
    import stripe

    deleted_r2_keys: list[str] = []

    class _FakeR2:
        def delete_object(self, key: str) -> None:
            deleted_r2_keys.append(key)

    class _FailingSubs:
        def cancel(self, sub_id: str, *, options=None):
            raise stripe.APIConnectionError("Stripe unreachable")

    class _FakeStripe:
        subscriptions = _FailingSubs()

    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "1")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_dummy_secret")
    monkeypatch.setenv("STRIPE_PRICE_PRO_MONTHLY", "price_dummy_monthly")
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: _FakeStripe())
    monkeypatch.setattr("app.privacy.is_r2_enabled", lambda: True)
    monkeypatch.setattr("app.privacy.get_storage_client", lambda: _FakeR2())

    with TestClient(app) as client:
        user = _register(client, password="StripeFail123!")
        _seed_all_domain_tables()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id, plan_code, status)
                VALUES (?, 'cus_3', 'sub_fail_1', 'price_dummy_monthly', 'pro_monthly', 'active')
                """,
                (user["id"],),
            )

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "StripeFail123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 502, res.text
        set_cookies = "\n".join(res.headers.get_list("set-cookie")).lower()
        assert "gg_access_token=" not in set_cookies
        assert deleted_r2_keys == []
        with get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM users WHERE id = ?", (user["id"],)).fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id = ?", (user["id"],)).fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] >= 1
            assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] >= 1


def test_purge_skips_stripe_and_r2_when_disabled(privacy_auth_env, monkeypatch):
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    monkeypatch.setenv("GASTOS_R2_ENABLED", "0")

    with TestClient(app) as client:
        user = _register(client, password="DisabledExt123!")
        _seed_all_domain_tables()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id, plan_code, status)
                VALUES (?, 'cus_4', 'sub_local_1', 'price_dummy_monthly', 'pro_monthly', 'active')
                """,
                (user["id"],),
            )

        res = client.post(
            "/api/privacy/purge",
            json={"confirmation": "ELIMINAR", "password": "DisabledExt123!"},
            headers=_csrf_headers(client),
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["stripe_subscriptions_canceled"] == 0
        assert body["r2_objects_deleted"] == 0
        assert body["r2_objects_failed"] == 0
        assert body["deleted_counts"]["receipts"] >= 1
        assert body["deleted_counts"]["subscriptions"] == 1
        with get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] == 0

