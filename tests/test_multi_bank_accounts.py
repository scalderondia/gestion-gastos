from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.db_runtime import runtime_conn
from app.main import app
from app.migrations import CURRENT_SCHEMA_VERSION, migrate
from app.reconciliation import reconcile_transactions
from app.routers.uploads import _ingest_debit_statement
from app.utils import make_debit_dedup_key


def _make_tx_obj(
    purchase_date: str,
    description_raw: str,
    monto: int,
    *,
    is_income: int = 0,
    saldo: int | None = None,
    occurrence_index: int = 1,
    billing_cycle: str | None = None,
    tx_type: str | None = None,
):
    pm = purchase_date[:7]
    bc = billing_cycle or pm
    effective_type = tx_type or ("ingreso" if is_income else "gasto")
    return SimpleNamespace(
        purchase_date=purchase_date,
        purchase_month=pm,
        billing_cycle=bc,
        description_raw=description_raw,
        description_clean=description_raw,
        monto=abs(monto),
        saldo=saldo,
        is_income=is_income,
        tx_type=effective_type,
        occurrence_index=occurrence_index,
        dedup_key=make_debit_dedup_key(purchase_date, description_raw, monto, is_income, occurrence_index),
    )


def _make_statement(
    txs,
    *,
    account_number: str | None = None,
    bank_id: str = "falabella",
    statement_date: str = "2026-12-20",
    billing_cycle: str = "2026-12",
    saldo_disponible: int | None = None,
):
    return SimpleNamespace(
        transactions=txs,
        account_number=account_number,
        bank_id=bank_id,
        statement_date=statement_date,
        billing_cycle=billing_cycle,
        saldo_disponible=saldo_disponible,
        skipped_foreign_currency_rows=0,
    )


def _setup_client(tmp_path: Path, monkeypatch) -> tuple[TestClient, Path]:
    db_path = tmp_path / "multi_ba.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.delenv("GASTOS_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    init_db(db_path)
    migrate(db_path)
    return TestClient(app), db_path


def test_bank_accounts_crud_and_duplicate_name(tmp_path, monkeypatch):
    client, _ = _setup_client(tmp_path, monkeypatch)
    with client:
        r_list = client.get("/api/bank-accounts")
        assert r_list.status_code == 200
        initial = r_list.json()
        assert len(initial) >= 1

        r_create = client.post(
            "/api/bank-accounts",
            json={
                "name": "Cuenta Chile",
                "bank": "Banco de Chile",
                "account_type": "checking",
                "account_number": "00-123-45678-90",
                "last4": "7890",
                "initial_balance": 100000,
                "color": "#0284c7",
            },
        )
        assert r_create.status_code == 201
        created = r_create.json()
        ba_id = created["id"]
        assert created["name"] == "Cuenta Chile"
        assert created["last4"] == "7890"
        assert created["initial_balance"] == 100000

        # Duplicate name -> 400
        r_dup = client.post(
            "/api/bank-accounts",
            json={"name": "Cuenta Chile", "bank": "BCI"},
        )
        assert r_dup.status_code == 400

        # Update + archive
        r_upd = client.patch(
            f"/api/bank-accounts/{ba_id}",
            json={"name": "Cuenta Chile Principal", "is_active": 0},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["name"] == "Cuenta Chile Principal"
        assert int(r_upd.json()["is_active"]) == 0

        r_active = client.get("/api/bank-accounts?active_only=true")
        assert r_active.status_code == 200
        assert all(a["id"] != ba_id for a in r_active.json())

        # Delete
        r_del = client.delete(f"/api/bank-accounts/{ba_id}")
        assert r_del.status_code == 200
        assert r_del.json()["deleted_id"] == ba_id


def test_migration_v13_to_v14_backfills_multiple_accounts_via_lifespan(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy_v13.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.delenv("GASTOS_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, color TEXT NOT NULL DEFAULT '#64748b', monthly_budget INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE subcategories (id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER NOT NULL, name TEXT NOT NULL);
            CREATE TABLE rules (id INTEGER PRIMARY KEY AUTOINCREMENT, pattern TEXT NOT NULL, match_type TEXT NOT NULL DEFAULT 'contains', titular_filter TEXT NOT NULL DEFAULT 'all', tx_type TEXT NOT NULL DEFAULT 'gasto', category_id INTEGER, subcategory_id INTEGER, third_party_name TEXT, min_amount INTEGER, max_amount INTEGER, priority INTEGER NOT NULL DEFAULT 10, exclude_from_summary INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE credit_cards (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, bank TEXT NOT NULL DEFAULT 'Falabella', last4 TEXT, credit_limit INTEGER NOT NULL DEFAULT 0, billing_day INTEGER, due_day INTEGER, color TEXT NOT NULL DEFAULT '#ef4444', is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE uploads (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, account_type TEXT NOT NULL DEFAULT 'credit_cmr', credit_card_id INTEGER, statement_date TEXT, next_billing_date TEXT, billing_cycle TEXT, card_last4 TEXT, account_number TEXT, saldo_disponible INTEGER, total_rows INTEGER NOT NULL DEFAULT 0, inserted_rows INTEGER NOT NULL DEFAULT 0, updated_rows INTEGER NOT NULL DEFAULT 0, skipped_rows INTEGER NOT NULL DEFAULT 0, storage_key TEXT, storage_bucket TEXT, file_size_bytes INTEGER, file_sha256 TEXT, content_type TEXT, uploaded_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT NOT NULL UNIQUE, occurrence_index INTEGER NOT NULL DEFAULT 1, account_type TEXT NOT NULL DEFAULT 'credit_cmr', purchase_date TEXT NOT NULL, purchase_month TEXT NOT NULL, billing_cycle TEXT NOT NULL, description_raw TEXT NOT NULL, description_clean TEXT NOT NULL, titular_adicional TEXT NOT NULL DEFAULT 'Titular', monto INTEGER NOT NULL, saldo INTEGER, is_income INTEGER NOT NULL DEFAULT 0, cuotas_pendientes INTEGER NOT NULL DEFAULT 0, valor_cuota INTEGER NOT NULL, tx_type TEXT NOT NULL DEFAULT 'gasto', category_id INTEGER, subcategory_id INTEGER, third_party_name TEXT, notes TEXT, exclude_from_summary INTEGER NOT NULL DEFAULT 0, categorized_by TEXT NOT NULL DEFAULT 'uncategorized', rule_id INTEGER, upload_id INTEGER, credit_card_id INTEGER, parent_tx_id INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now')), updated_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE fixed_expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, entry_type TEXT NOT NULL DEFAULT 'expense', is_active INTEGER NOT NULL DEFAULT 1, active_months TEXT, notes TEXT);
            CREATE TABLE pending_items (id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, name TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, direction TEXT NOT NULL DEFAULT 'payable', is_done INTEGER NOT NULL DEFAULT 0, settled_month TEXT, notes TEXT);
            CREATE TABLE projection_partner_incomes (month TEXT PRIMARY KEY, amount INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE monthly_category_budgets (month TEXT NOT NULL, category_id INTEGER NOT NULL, budget INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (month, category_id));
            """
        )
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('primary_bank', 'Banco Falabella')")
        conn.execute(
            "INSERT INTO uploads (filename, account_type, account_number, saldo_disponible) VALUES ('fal.pdf', 'debit_checking', '11110001111', 500000)"
        )
        up1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO uploads (filename, account_type, account_number, saldo_disponible) VALUES ('chl.pdf', 'debit_checking', '22220002222', 900000)"
        )
        up2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO transactions (dedup_key, account_type, purchase_date, purchase_month, billing_cycle, description_raw, description_clean, monto, saldo, valor_cuota, upload_id) VALUES ('k1', 'debit_checking', '2026-11-10', '2026-11', '2026-11', 'COMPRA A', 'COMPRA A', 10000, 500000, 10000, ?)",
            (up1,),
        )
        conn.execute(
            "INSERT INTO transactions (dedup_key, account_type, purchase_date, purchase_month, billing_cycle, description_raw, description_clean, monto, saldo, valor_cuota, upload_id) VALUES ('k2', 'debit_checking', '2026-11-12', '2026-11', '2026-11', 'COMPRA B', 'COMPRA B', 20000, 900000, 20000, ?)",
            (up2,),
        )
        conn.execute("PRAGMA user_version = 13")

    with TestClient(app) as client:
        with get_conn(db_path) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
            bas = conn.execute("SELECT * FROM bank_accounts ORDER BY id ASC").fetchall()
            assert len(bas) == 2
            txs = conn.execute("SELECT dedup_key, bank_account_id FROM transactions ORDER BY dedup_key ASC").fetchall()
            assert txs[0]["bank_account_id"] is not None
            assert txs[1]["bank_account_id"] is not None
            assert txs[0]["bank_account_id"] != txs[1]["bank_account_id"]

        nw = client.get("/api/analytics/net-worth").json()
        assert nw["assets"]["debit_balance"] == 1400000
        assert len(nw["assets"]["by_bank_account"]) == 2


def test_no_balance_collision_and_salary_isolation(tmp_path, monkeypatch):
    client, db_path = _setup_client(tmp_path, monkeypatch)
    with client:
        ba_a = client.post("/api/bank-accounts", json={"name": "Cuenta A", "bank": "Falabella", "last4": "1111"}).json()["id"]
        ba_b = client.post("/api/bank-accounts", json={"name": "Cuenta B", "bank": "Banco de Chile", "last4": "2222"}).json()["id"]

        with get_conn(db_path) as conn:
            # Cuenta A: sueldo adelantado en billing_cycle 2027-01, saldo al 2026-12-28 = 1.200.000 (incluye 300.000 de sueldo)
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, bank_account_id, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, saldo, is_income, valor_cuota, tx_type
                ) VALUES ('ba_a_1', 'debit_checking', ?, '2026-12-28', '2026-12', '2027-01', 'SUELDO DIC', 'SUELDO DIC', 300000, 1200000, 1, 300000, 'ingreso')
                """,
                (ba_a,),
            )
            # Cuenta B: saldo = 800.000 sin sueldo adelantado
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, bank_account_id, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, saldo, is_income, valor_cuota, tx_type
                ) VALUES ('ba_b_1', 'debit_checking', ?, '2026-12-29', '2026-12', '2026-12', 'COMPRA SUPER', 'COMPRA SUPER', 50000, 800000, 0, 50000, 'gasto')
                """,
                (ba_b,),
            )

        nw = client.get("/api/analytics/net-worth").json()
        assert nw["assets"]["debit_balance"] == 2000000
        by_id = {b["bank_account_id"]: b["balance"] for b in nw["assets"]["by_bank_account"]}
        assert by_id[ba_a] == 1200000
        assert by_id[ba_b] == 800000

        # En Resumen 2026-12, el sueldo adelantado (billing_cycle 2027-01) solo se descuenta de Cuenta A
        summ = client.get("/api/analytics/summary?month=2026-12").json()
        assert summ["kpis"]["debit_balance"] == 1700000
        summ_a = client.get(f"/api/analytics/summary?month=2026-12&bank_account_id={ba_a}").json()
        assert summ_a["kpis"]["debit_balance"] == 900000
        summ_b = client.get(f"/api/analytics/summary?month=2026-12&bank_account_id={ba_b}").json()
        assert summ_b["kpis"]["debit_balance"] == 800000


def test_legacy_null_bank_account_included_in_totals(tmp_path, monkeypatch):
    client, db_path = _setup_client(tmp_path, monkeypatch)
    with client:
        ba_a = client.post("/api/bank-accounts", json={"name": "Cuenta Nueva", "bank": "BCI"}).json()["id"]
        with get_conn(db_path) as conn:
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, bank_account_id, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, saldo, valor_cuota
                ) VALUES ('leg_null', 'debit_checking', NULL, '2026-12-01', '2026-12', '2026-12', 'LEGADO', 'LEGADO', 10000, 400000, 10000)
                """
            )
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, bank_account_id, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, saldo, valor_cuota
                ) VALUES ('new_ba', 'debit_checking', ?, '2026-12-05', '2026-12', '2026-12', 'NUEVA', 'NUEVA', 10000, 600000, 10000)
                """,
                (ba_a,),
            )

        nw = client.get("/api/analytics/net-worth").json()
        assert nw["assets"]["debit_balance"] == 1000000
        summ = client.get("/api/analytics/summary?month=2026-12").json()
        assert summ["kpis"]["debit_balance"] == 1000000


def test_dedup_isolation_and_reassign_bank_account(tmp_path, monkeypatch):
    client, db_path = _setup_client(tmp_path, monkeypatch)
    with client:
        ba_a = client.post("/api/bank-accounts", json={"name": "Cuenta A", "bank": "Falabella", "account_number": "111-111"}).json()["id"]
        ba_b = client.post("/api/bank-accounts", json={"name": "Cuenta B", "bank": "Santander", "account_number": "222-222"}).json()["id"]
        ba_c = client.post("/api/bank-accounts", json={"name": "Cuenta C", "bank": "BCI", "account_number": "333-333"}).json()["id"]

        tx = _make_tx_obj("2026-12-10", "CAFE IDENTICO", 4500, saldo=100000)
        stmt_a = _make_statement([tx], account_number="111-111", bank_id="falabella")
        stmt_b = _make_statement([tx], account_number="222-222", bank_id="santander")

        with runtime_conn(None) as conn:
            res_a = _ingest_debit_statement(conn, "a.pdf", stmt_a)
            assert res_a["bank_account_id"] == ba_a
            assert res_a["inserted_rows"] == 1

            # Re-upload same statement -> skipped
            res_a_dup = _ingest_debit_statement(conn, "a_dup.pdf", stmt_a)
            assert res_a_dup["inserted_rows"] == 0
            assert res_a_dup["skipped_rows"] == 1

            # Same movement in different bank account -> no collision!
            res_b = _ingest_debit_statement(conn, "b.pdf", stmt_b)
            assert res_b["bank_account_id"] == ba_b
            assert res_b["inserted_rows"] == 1

        # Reassign upload B -> C (succeeds)
        r_reassign = client.patch(
            f"/api/uploads/{res_b['upload_id']}/bank-account",
            json={"bank_account_id": ba_c},
        )
        assert r_reassign.status_code == 200
        assert r_reassign.json()["bank_account_id"] == ba_c
        assert r_reassign.json()["updated_transactions"] == 1

        # Reassign upload C -> A (409 conflict because identical movement exists in A)
        r_conflict = client.patch(
            f"/api/uploads/{res_b['upload_id']}/bank-account",
            json={"bank_account_id": ba_a},
        )
        assert r_conflict.status_code == 409


def test_reconcile_internal_transfer_between_bank_accounts(tmp_path, monkeypatch):
    client, db_path = _setup_client(tmp_path, monkeypatch)
    with client:
        ba_a = client.post("/api/bank-accounts", json={"name": "Cuenta A", "bank": "Falabella"}).json()["id"]
        ba_b = client.post("/api/bank-accounts", json={"name": "Cuenta B", "bank": "Banco de Chile"}).json()["id"]

        with runtime_conn(None) as conn:
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, bank_account_id, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, saldo, is_income, valor_cuota, tx_type
                ) VALUES ('tr_out', 'debit_checking', ?, '2026-12-15', '2026-12', '2026-12', 'TRANSF A MI CUENTA CHILE', 'TRANSF A MI CUENTA CHILE', 250000, 750000, 0, 250000, 'transferencia')
                """,
                (ba_a,),
            )
            src_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, bank_account_id, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, saldo, is_income, valor_cuota, tx_type
                ) VALUES ('tr_in', 'debit_checking', ?, '2026-12-15', '2026-12', '2026-12', 'ABONO TRASPASO CUENTA PROPIA', 'ABONO TRASPASO CUENTA PROPIA', 250000, 1050000, 1, 250000, 'ingreso')
                """,
                (ba_b,),
            )
            tgt_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            rec = reconcile_transactions(conn, candidate_tx_ids=[src_id, tgt_id])
            assert (rec["auto_confirmed"] + rec["suggested"]) >= 1

            pair = conn.execute(
                "SELECT kind FROM transaction_reconciliations WHERE source_tx_id = ? AND target_tx_id = ?",
                (src_id, tgt_id),
            ).fetchone()
            assert pair is not None
            assert pair["kind"] == "internal_transfer"


def test_account_numbers_match_helper():
    from app.utils import account_numbers_match

    assert account_numbers_match("9990454376", "19990454376") is True
    assert account_numbers_match("19990454376", "9990454376") is True
    assert account_numbers_match("1 999 045437 6", "999-045437-6") is True
    assert account_numbers_match("00-987-65432-10", "9876543210") is True
    assert account_numbers_match("11110001111", "22220002222") is False
    assert account_numbers_match("55550004376", "19990454376") is False
    # Guard against short suffix collisions (< 8 digits)
    assert account_numbers_match("123456", "1123456") is False
    assert account_numbers_match(None, "19990454376") is False
    assert account_numbers_match("", "19990454376") is False


def test_migration_v13_to_v14_deduplicates_account_number_prefix(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy_v13_prefix.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.delenv("GASTOS_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, color TEXT NOT NULL DEFAULT '#64748b', monthly_budget INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE subcategories (id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER NOT NULL, name TEXT NOT NULL);
            CREATE TABLE rules (id INTEGER PRIMARY KEY AUTOINCREMENT, pattern TEXT NOT NULL, match_type TEXT NOT NULL DEFAULT 'contains', titular_filter TEXT NOT NULL DEFAULT 'all', tx_type TEXT NOT NULL DEFAULT 'gasto', category_id INTEGER, subcategory_id INTEGER, third_party_name TEXT, min_amount INTEGER, max_amount INTEGER, priority INTEGER NOT NULL DEFAULT 10, exclude_from_summary INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE credit_cards (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, bank TEXT NOT NULL DEFAULT 'Falabella', last4 TEXT, credit_limit INTEGER NOT NULL DEFAULT 0, billing_day INTEGER, due_day INTEGER, color TEXT NOT NULL DEFAULT '#ef4444', is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE uploads (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, account_type TEXT NOT NULL DEFAULT 'credit_cmr', credit_card_id INTEGER, statement_date TEXT, next_billing_date TEXT, billing_cycle TEXT, card_last4 TEXT, account_number TEXT, saldo_disponible INTEGER, total_rows INTEGER NOT NULL DEFAULT 0, inserted_rows INTEGER NOT NULL DEFAULT 0, updated_rows INTEGER NOT NULL DEFAULT 0, skipped_rows INTEGER NOT NULL DEFAULT 0, storage_key TEXT, storage_bucket TEXT, file_size_bytes INTEGER, file_sha256 TEXT, content_type TEXT, uploaded_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT NOT NULL UNIQUE, occurrence_index INTEGER NOT NULL DEFAULT 1, account_type TEXT NOT NULL DEFAULT 'credit_cmr', purchase_date TEXT NOT NULL, purchase_month TEXT NOT NULL, billing_cycle TEXT NOT NULL, description_raw TEXT NOT NULL, description_clean TEXT NOT NULL, titular_adicional TEXT NOT NULL DEFAULT 'Titular', monto INTEGER NOT NULL, saldo INTEGER, is_income INTEGER NOT NULL DEFAULT 0, cuotas_pendientes INTEGER NOT NULL DEFAULT 0, valor_cuota INTEGER NOT NULL, tx_type TEXT NOT NULL DEFAULT 'gasto', category_id INTEGER, subcategory_id INTEGER, third_party_name TEXT, notes TEXT, exclude_from_summary INTEGER NOT NULL DEFAULT 0, categorized_by TEXT NOT NULL DEFAULT 'uncategorized', rule_id INTEGER, upload_id INTEGER, credit_card_id INTEGER, parent_tx_id INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now')), updated_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE fixed_expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, entry_type TEXT NOT NULL DEFAULT 'expense', is_active INTEGER NOT NULL DEFAULT 1, active_months TEXT, notes TEXT);
            CREATE TABLE pending_items (id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, name TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, direction TEXT NOT NULL DEFAULT 'payable', is_done INTEGER NOT NULL DEFAULT 0, settled_month TEXT, notes TEXT);
            CREATE TABLE projection_partner_incomes (month TEXT PRIMARY KEY, amount INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE monthly_category_budgets (month TEXT NOT NULL, category_id INTEGER NOT NULL, budget INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (month, category_id));
            """
        )
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('primary_bank', 'Banco Falabella')")
        conn.execute(
            "INSERT INTO uploads (filename, account_type, account_number, saldo_disponible) VALUES ('fal_old.pdf', 'debit_checking', '9990454376', 400000)"
        )
        up1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO uploads (filename, account_type, account_number, saldo_disponible) VALUES ('fal_new.pdf', 'debit_checking', '19990454376', 500000)"
        )
        up2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO uploads (filename, account_type, account_number, saldo_disponible) VALUES ('chl.pdf', 'debit_checking', '22220002222', 900000)"
        )
        up3 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for key, up_id, dt, saldo in (
            ("p1", up1, "2026-10-10", 400000),
            ("p2", up2, "2026-11-10", 500000),
            ("p3", up3, "2026-11-12", 900000),
        ):
            conn.execute(
                "INSERT INTO transactions (dedup_key, account_type, purchase_date, purchase_month, billing_cycle, description_raw, description_clean, monto, saldo, valor_cuota, upload_id) VALUES (?, 'debit_checking', ?, ?, ?, 'COMPRA', 'COMPRA', 10000, ?, 10000, ?)",
                (key, dt, dt[:7], dt[:7], saldo, up_id),
            )
        conn.execute("PRAGMA user_version = 13")

    with TestClient(app):
        with get_conn(db_path) as conn:
            bas = conn.execute("SELECT * FROM bank_accounts ORDER BY id ASC").fetchall()
            assert len(bas) == 2
            assert bas[0]["account_number"] == "19990454376"
            assert bas[0]["last4"] == "4376"
            assert bas[1]["account_number"] == "22220002222"

            txs = {
                r["dedup_key"]: r["bank_account_id"]
                for r in conn.execute("SELECT dedup_key, bank_account_id FROM transactions").fetchall()
            }
            assert txs["p1"] == bas[0]["id"]
            assert txs["p2"] == bas[0]["id"]
            assert txs["p3"] == bas[1]["id"]


def test_resolve_bank_account_matches_prefix_and_formatting_variants(tmp_path, monkeypatch):
    from app.helpers import _resolve_bank_account_id

    client, db_path = _setup_client(tmp_path, monkeypatch)
    with client:
        # Unrelated account that happens to share last4 '4376'
        ba_other = client.post(
            "/api/bank-accounts",
            json={"name": "Otra Cuenta", "bank": "BCI", "account_number": "55550004376", "last4": "4376"},
        ).json()["id"]
        # Target account without last4 populated
        ba_fal = client.post(
            "/api/bank-accounts",
            json={"name": "Falabella CC", "bank": "Falabella", "account_number": "19990454376"},
        ).json()["id"]

        with runtime_conn(None) as conn:
            assert _resolve_bank_account_id(conn, account_number="1 999 045437 6") == ba_fal
            assert _resolve_bank_account_id(conn, account_number="9990454376") == ba_fal
            assert _resolve_bank_account_id(conn, account_number="999-045437-6") == ba_fal
            assert _resolve_bank_account_id(conn, account_number="55550004376") == ba_other

        # Reverse direction: stored without prefix, incoming with prefix
        client.patch(f"/api/bank-accounts/{ba_fal}", json={"account_number": "9990454376"})
        with runtime_conn(None) as conn:
            assert _resolve_bank_account_id(conn, account_number="19990454376") == ba_fal
