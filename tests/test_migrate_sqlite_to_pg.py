from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app.db import get_conn, init_db
from app.migrations import migrate
from app.seed_data import seed_initial_data

ROOT = Path(__file__).resolve().parent.parent
TEST_DB_URL = os.environ.get("TEST_DATABASE_URL")
pg_only = pytest.mark.skipif(not TEST_DB_URL, reason="TEST_DATABASE_URL not set")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_populated_sqlite(db_path: Path, id_offset: int = 0) -> None:
    """Create a rich temporary SQLite DB covering all 11 tables and edge cases."""
    init_db(db_path)
    seed_initial_data(db_path)
    migrate(db_path)

    with get_conn(db_path) as conn:
        # Optionally shift all existing IDs if testing ID-independent digest / multi-tenant
        if id_offset:
            # Clear seeded rows and insert deterministic shifted rows
            conn.execute("DELETE FROM monthly_category_budgets")
            conn.execute("DELETE FROM pending_items")
            conn.execute("DELETE FROM fixed_expenses")
            conn.execute("DELETE FROM transactions")
            conn.execute("DELETE FROM uploads")
            conn.execute("DELETE FROM credit_cards")
            conn.execute("DELETE FROM bank_accounts")
            conn.execute("DELETE FROM rules")
            conn.execute("DELETE FROM subcategories")
            conn.execute("DELETE FROM categories")

            conn.execute(
                "INSERT INTO bank_accounts (id, name, bank, account_type, account_number, last4, initial_balance, color, is_active, created_at) "
                "VALUES (?, 'Cuenta Corriente Principal', 'Falabella', 'checking', NULL, NULL, 0, '#0f766e', 1, '2026-01-01 00:00:00')",
                (35 + id_offset,),
            )

            conn.execute(
                "INSERT INTO categories (id, name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?, ?)",
                (1 + id_offset, "Alimentación", "#10b981", 250000, 1),
            )
            conn.execute(
                "INSERT INTO categories (id, name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?, ?)",
                (2 + id_offset, "Transporte", "#06b6d4", 80000, 2),
            )
            conn.execute(
                "INSERT INTO subcategories (id, category_id, name) VALUES (?, ?, ?)",
                (10 + id_offset, 1 + id_offset, "Supermercado"),
            )
            conn.execute(
                "INSERT INTO rules (id, pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, priority, exclude_from_summary, created_at) "
                "VALUES (?, ?, 'contains', 'all', 'gasto', ?, ?, 5, 0, '2026-01-10 10:00:00')",
                (20 + id_offset, "JUMBO", 1 + id_offset, 10 + id_offset),
            )
            cat_id = 1 + id_offset
            sub_id = 10 + id_offset
            rule_id = 20 + id_offset
        else:
            cat_id = conn.execute("SELECT id FROM categories ORDER BY id ASC LIMIT 1").fetchone()[0]
            sub_id = conn.execute(
                "SELECT id FROM subcategories WHERE category_id = ? ORDER BY id ASC LIMIT 1", (cat_id,)
            ).fetchone()[0]
            rule_row = conn.execute("SELECT id FROM rules ORDER BY id ASC LIMIT 1").fetchone()
            if rule_row:
                rule_id = rule_row[0]
            else:
                conn.execute(
                    "INSERT INTO rules (pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, priority, exclude_from_summary, created_at) "
                    "VALUES ('JUMBO', 'contains', 'all', 'gasto', ?, ?, 5, 0, '2026-01-10 10:00:00')",
                    (cat_id, sub_id),
                )
                rule_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        card_id = 30 + id_offset if id_offset else None
        if card_id:
            conn.execute(
                "INSERT INTO credit_cards (id, name, bank, last4, credit_limit, billing_day, due_day, color, is_active, created_at) "
                "VALUES (?, 'CMR Visa', 'Falabella', '4321', 2000000, 20, 5, '#ef4444', 1, '2026-01-01 00:00:00')",
                (card_id,),
            )
        else:
            conn.execute(
                "INSERT INTO credit_cards (name, bank, last4, credit_limit, billing_day, due_day, color, is_active, created_at) "
                "VALUES ('CMR Visa', 'Falabella', '4321', 2000000, 20, 5, '#ef4444', 1, '2026-01-01 00:00:00')"
            )
            card_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        upload_1 = 40 + id_offset if id_offset else None
        if upload_1:
            conn.execute(
                "INSERT INTO uploads (id, filename, account_type, credit_card_id, statement_date, next_billing_date, billing_cycle, card_last4, saldo_disponible, total_rows, inserted_rows, updated_rows, skipped_rows, uploaded_at) "
                "VALUES (?, 'cmr_2026_02.pdf', 'credit_cmr', ?, '2026-02-20', '', '2026-02', '4321', NULL, 2, 2, 0, 0, '2026-02-21 15:30:00')",
                (upload_1, card_id),
            )
        else:
            conn.execute(
                "INSERT INTO uploads (filename, account_type, credit_card_id, statement_date, next_billing_date, billing_cycle, card_last4, saldo_disponible, total_rows, inserted_rows, updated_rows, skipped_rows, uploaded_at) "
                "VALUES ('cmr_2026_02.pdf', 'credit_cmr', ?, '2026-02-20', '', '2026-02', '4321', NULL, 2, 2, 0, 0, '2026-02-21 15:30:00')",
                (card_id,),
            )
            upload_1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Transactions:
        # 1) Credit card tx linked to card_id
        # 2) Legacy credit_cmr tx with credit_card_id IS NULL
        # 3) Debit checking income tx with credit_card_id IS NULL and Spanish UTF-8 notes
        txs = [
            (
                "dedup-1", 1, "credit_cmr", "2026-02-15", "2026-02", "2026-02",
                "JUMBO COSTANERA", "Jumbo Costanera", "Titular", 45990, None, 0, 3, 15330,
                "gasto", cat_id, sub_id, None, "Compra mensual café & té", 0, "rule", rule_id, upload_1, card_id,
                "2026-02-15 18:00:00", "2026-02-15 18:00:00",
            ),
            (
                "dedup-2", 1, "credit_cmr", "2026-02-16", "2026-02", "2026-02",
                "FARMACIA AHUMADA", "Farmacia Ahumada", "Adicional", 12500, None, 0, 0, 12500,
                "terceros", cat_id, None, "Mamá", "Reembolso pendiente ñandú", 1, "manual", None, None, None,
                "2026-02-16 12:00:00", "2026-02-17 09:00:00",
            ),
            (
                "dedup-3", 1, "debit_checking", "2026-02-01", "2026-02", "2026-02",
                "ABONO SUELDO", "Abono Sueldo", "Titular", 1500000, 2100000, 1, 0, 0,
                "ingreso", None, None, None, "Sueldo líquido", 0, "uncategorized", None, None, None,
                "2026-02-01 08:30:00", "2026-02-01 08:30:00",
            ),
        ]
        for idx, tx in enumerate(txs):
            if id_offset:
                conn.execute(
                    "INSERT INTO transactions (id, dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle, "
                    "description_raw, description_clean, titular_adicional, monto, saldo, is_income, cuotas_pendientes, valor_cuota, tx_type, "
                    "category_id, subcategory_id, third_party_name, notes, exclude_from_summary, categorized_by, rule_id, upload_id, credit_card_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (50 + id_offset + idx, *tx),
                )
            else:
                conn.execute(
                    "INSERT INTO transactions (dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle, "
                    "description_raw, description_clean, titular_adicional, monto, saldo, is_income, cuotas_pendientes, valor_cuota, tx_type, "
                    "category_id, subcategory_id, third_party_name, notes, exclude_from_summary, categorized_by, rule_id, upload_id, credit_card_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    tx,
                )

        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('debit_balance', '600000')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('emergency_fund', '3000000')"
        )
        conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes) "
            "VALUES ('Arriendo', 550000, 'expense', 1, NULL, 'Mensual')"
        )
        conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, settled_month, notes) "
            "VALUES ('2026-02', 'Cobro Mamá', 12500, 'receivable', 0, NULL, 'Farmacia')"
        )
        conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, settled_month, notes) "
            "VALUES ('2026-02', 'Luz Enel', 32000, 'payable', 1, '2026-02', 'Pagado')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO projection_partner_incomes (month, amount) VALUES ('2026-02', 400000)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO monthly_category_budgets (month, category_id, budget, updated_at) "
            "VALUES ('2026-02', ?, 280000, '2026-02-05 11:00:00')",
            (cat_id,),
        )


# ---------------- Unit Tests (no PostgreSQL required) ----------------

def test_type_parsers_and_validation():
    from app.migrate_sqlite_to_pg import (
        DataValidationError,
        parse_sqlite_bool,
        parse_sqlite_date,
        parse_sqlite_timestamptz,
        validate_int_range,
        validate_text_no_nul,
    )

    assert parse_sqlite_bool(1, default=False) is True
    assert parse_sqlite_bool(0, default=True) is False
    assert parse_sqlite_bool("1", default=False) is True
    assert parse_sqlite_bool("0", default=True) is False
    assert parse_sqlite_bool(True, default=False) is True
    assert parse_sqlite_bool(None, default=True) is True
    with pytest.raises(DataValidationError):
        parse_sqlite_bool("yes", default=False, table="rules", row_id=1, column="exclude_from_summary")

    assert parse_sqlite_date("2026-03-15", nullable=False) == date(2026, 3, 15)
    assert parse_sqlite_date("", nullable=True) is None
    assert parse_sqlite_date("   ", nullable=True) is None
    assert parse_sqlite_date(None, nullable=True) is None
    with pytest.raises(DataValidationError):
        parse_sqlite_date("", nullable=False, table="transactions", row_id=7, column="purchase_date")
    with pytest.raises(DataValidationError):
        parse_sqlite_date("15-03-2026", nullable=True, table="uploads", row_id=2, column="statement_date")

    assert parse_sqlite_timestamptz("2026-03-15 12:34:56") == datetime(2026, 3, 15, 12, 34, 56, tzinfo=timezone.utc)
    assert parse_sqlite_timestamptz("2026-03-15T12:34:56Z") == datetime(2026, 3, 15, 12, 34, 56, tzinfo=timezone.utc)
    assert parse_sqlite_timestamptz("2026-03-15T12:34:56+00:00") == datetime(2026, 3, 15, 12, 34, 56, tzinfo=timezone.utc)
    with pytest.raises(DataValidationError):
        parse_sqlite_timestamptz(None, table="rules", row_id=1, column="created_at")

    assert validate_int_range(42, bits=32, nullable=False) == 42
    assert validate_int_range(None, bits=32, nullable=True) is None
    with pytest.raises(DataValidationError):
        validate_int_range(2**31, bits=32, nullable=False, table="categories", row_id=1, column="sort_order")
    assert validate_int_range(2**40, bits=64, nullable=False) == 2**40
    with pytest.raises(DataValidationError):
        validate_int_range(2**63, bits=64, nullable=False, table="transactions", row_id=1, column="monto")

    assert validate_text_no_nul("Café ñandú", nullable=False) == "Café ñandú"
    assert validate_text_no_nul(None, nullable=True) is None
    with pytest.raises(DataValidationError) as exc:
        validate_text_no_nul("bad\x00text", nullable=False, table="transactions", row_id=9, column="notes")
    assert "transactions" in str(exc.value) and "notes" in str(exc.value)


def test_derive_user_uuid_is_deterministic():
    from app.migrate_sqlite_to_pg import derive_user_uuid

    u1 = derive_user_uuid("  User@Example.COM ")
    u2 = derive_user_uuid("user@example.com")
    u3 = derive_user_uuid("other@example.com")
    assert u1 == u2
    assert u1 != u3
    assert u1.version == 5


def test_extract_snapshot_full_and_read_only(tmp_path):
    from app.migrate_sqlite_to_pg import TABLES, compute_snapshot_summary, extract_sqlite_snapshot

    db_path = tmp_path / "source.db"
    _create_populated_sqlite(db_path)
    before_hash = _sha256_file(db_path)

    snap = extract_sqlite_snapshot(db_path)
    summary = compute_snapshot_summary(snap)

    assert set(snap.tables.keys()) == set(TABLES)
    assert summary.counts["transactions"] == 3
    assert summary.counts["credit_cards"] == 2
    assert summary.counts["uploads"] == 1
    assert summary.counts["monthly_category_budgets"] == 1
    assert summary.tx_null_credit_card_count == 2
    assert summary.tx_income_count == 1
    assert summary.tx_exclude_count == 1
    assert summary.tx_monto_sum == 45990 + 12500 + 1500000
    assert _sha256_file(db_path) == before_hash


def test_extract_empty_and_init_only_sqlite(tmp_path):
    from app.migrate_sqlite_to_pg import TABLES, compute_snapshot_summary, extract_sqlite_snapshot

    db_path = tmp_path / "empty_init.db"
    init_db(db_path)  # user_version = 0, 0 rows in all 11 tables

    snap = extract_sqlite_snapshot(db_path)
    summary = compute_snapshot_summary(snap)
    for t in TABLES:
        assert summary.counts[t] == 0


def test_extract_rejects_outdated_schema(tmp_path):
    from app.migrate_sqlite_to_pg import SchemaValidationError, extract_sqlite_snapshot

    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.close()

    with pytest.raises(SchemaValidationError):
        extract_sqlite_snapshot(db_path)


def test_extract_dangling_fk_handling(tmp_path):
    from app.migrate_sqlite_to_pg import ForeignKeyIntegrityError, extract_sqlite_snapshot

    db_path = tmp_path / "dangling.db"
    _create_populated_sqlite(db_path)

    # Disable FK checks briefly to inject dangling nullable and hard FKs
    raw = sqlite3.connect(str(db_path))
    raw.execute("PRAGMA foreign_keys = OFF;")
    raw.execute("UPDATE transactions SET rule_id = 999999 WHERE dedup_key = 'dedup-1'")
    raw.commit()
    raw.close()

    with pytest.raises(ForeignKeyIntegrityError):
        extract_sqlite_snapshot(db_path, nullify_orphans=False)

    snap = extract_sqlite_snapshot(db_path, nullify_orphans=True)
    assert snap.nullified_orphans == 1
    tx1 = [r for r in snap.tables["transactions"] if r["dedup_key"] == "dedup-1"][0]
    assert tx1["rule_id"] is None

    # Hard NOT NULL FK must still fail even with nullify_orphans=True
    raw = sqlite3.connect(str(db_path))
    raw.execute("PRAGMA foreign_keys = OFF;")
    raw.execute("UPDATE subcategories SET category_id = 888888 WHERE id = (SELECT MIN(id) FROM subcategories)")
    raw.commit()
    raw.close()

    with pytest.raises(ForeignKeyIntegrityError):
        extract_sqlite_snapshot(db_path, nullify_orphans=True)


def test_canonical_digest_id_independent_and_sensitive(tmp_path):
    from app.migrate_sqlite_to_pg import compute_snapshot_summary, extract_sqlite_snapshot

    db_a = tmp_path / "a.db"
    db_b = tmp_path / "b.db"
    _create_populated_sqlite(db_a, id_offset=10)
    _create_populated_sqlite(db_b, id_offset=500)

    sum_a = compute_snapshot_summary(extract_sqlite_snapshot(db_a))
    sum_b = compute_snapshot_summary(extract_sqlite_snapshot(db_b))
    assert sum_a == sum_b

    # Mutate 1 peso in db_b -> digest and aggregate must change
    with get_conn(db_b) as conn:
        conn.execute("UPDATE transactions SET monto = monto + 1 WHERE dedup_key = 'dedup-1'")
    sum_b_mod = compute_snapshot_summary(extract_sqlite_snapshot(db_b))
    assert sum_a != sum_b_mod
    assert sum_a.digests["transactions"] != sum_b_mod.digests["transactions"]


def test_cli_dry_run_offline_and_arg_validation(tmp_path):
    from app.migrate_sqlite_to_pg import main

    db_path = tmp_path / "cli.db"
    _create_populated_sqlite(db_path)
    report_path = tmp_path / "report.json"

    # Missing user identity -> exit 2
    assert main(["--sqlite-path", str(db_path), "--dry-run"]) == 2
    # Bad UUID -> exit 2
    assert main(["--sqlite-path", str(db_path), "--user-id", "not-a-uuid", "--dry-run"]) == 2

    # Valid offline dry-run with report-json -> exit 0
    rc = main([
        "--sqlite-path", str(db_path),
        "--user-email", "Test@Example.com",
        "--dry-run",
        "--report-json", str(report_path),
    ])
    assert rc == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["dry_run"] is True
    assert report["counts"]["transactions"] == 3
    assert report["user_email"] == "test@example.com"


class _FakeScalarResult:
    def __init__(self, scalar_val=None, rows=None):
        self._scalar = scalar_val
        self._rows = rows or []

    def scalar_one(self):
        return self._scalar

    def fetchall(self):
        return self._rows


class _FakePgConn:
    def __init__(self, alembic_exists: bool, revisions: list[str]):
        self._alembic_exists = alembic_exists
        self._revisions = [(r,) for r in revisions]

    def execute(self, stmt):
        sql = str(stmt)
        if "to_regclass" in sql:
            return _FakeScalarResult(scalar_val=self._alembic_exists)
        if "alembic_version" in sql:
            return _FakeScalarResult(rows=self._revisions)
        raise AssertionError(f"Unexpected SQL: {sql}")


@pytest.mark.parametrize(
    ("alembic_exists", "revisions", "should_pass"),
    [
        (False, [], False),
        (True, [], False),
        (True, ["0001"], False),
        (True, ["0002"], True),
        (True, ["0006"], True),
        (True, ["9999"], False),
    ],
)
def test_check_pg_schema_revision_ancestry(alembic_exists, revisions, should_pass):
    from app.migrate_sqlite_to_pg import SchemaValidationError, _check_pg_schema

    conn = _FakePgConn(alembic_exists=alembic_exists, revisions=revisions)
    if should_pass:
        _check_pg_schema(conn)
    else:
        with pytest.raises(SchemaValidationError):
            _check_pg_schema(conn)


# ---------------- PostgreSQL Integration Tests ----------------

@pytest.fixture()
def pg_schema(monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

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
def test_pg_end_to_end_migration_and_rls_isolation(pg_schema, tmp_path):
    from sqlalchemy import text

    from app.migrate_sqlite_to_pg import MigrationConfig, migrate_sqlite_to_pg
    from app.pg import pg_conn

    db_path = tmp_path / "full.db"
    _create_populated_sqlite(db_path)

    report = migrate_sqlite_to_pg(
        MigrationConfig(
            sqlite_path=db_path,
            database_url=TEST_DB_URL,
            user_email="alice@example.com",
        )
    )
    assert report.committed is True
    assert report.source_summary == report.target_summary
    assert report.source_summary.counts["transactions"] == 3

    alice_id = uuid.UUID(report.user_id)
    bob_id = uuid.uuid4()

    with pg_conn(alice_id, engine=pg_schema) as conn:
        conn.execute(text("SET LOCAL ROLE gastos_app"))
        assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar_one() == 3
        null_cards = conn.execute(
            text("SELECT COUNT(*) FROM transactions WHERE credit_card_id IS NULL")
        ).scalar_one()
        assert null_cards == 2
        note = conn.execute(
            text("SELECT notes FROM transactions WHERE dedup_key = 'dedup-1'")
        ).scalar_one()
        assert note == "Compra mensual café & té"

    with pg_conn(bob_id, engine=pg_schema) as conn:
        conn.execute(text("SET LOCAL ROLE gastos_app"))
        assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar_one() == 0

    with pg_conn(None, engine=pg_schema) as conn:
        conn.execute(text("SET LOCAL ROLE gastos_app"))
        assert conn.execute(text("SELECT COUNT(*) FROM transactions")).scalar_one() == 0


@pg_only
def test_pg_multi_tenant_overlapping_ids_and_replace(pg_schema, tmp_path):
    from sqlalchemy import text

    from app.migrate_sqlite_to_pg import MigrationConfig, TenantNotEmptyError, migrate_sqlite_to_pg
    from app.pg import pg_conn

    db_a = tmp_path / "user_a.db"
    db_b = tmp_path / "user_b.db"
    _create_populated_sqlite(db_a, id_offset=10)
    _create_populated_sqlite(db_b, id_offset=10)

    rep_a = migrate_sqlite_to_pg(
        MigrationConfig(sqlite_path=db_a, database_url=TEST_DB_URL, user_email="a@example.com")
    )
    rep_b = migrate_sqlite_to_pg(
        MigrationConfig(sqlite_path=db_b, database_url=TEST_DB_URL, user_email="b@example.com")
    )
    assert rep_a.user_id != rep_b.user_id
    assert rep_a.source_summary == rep_b.source_summary

    # Re-run without --replace must fail fast
    with pytest.raises(TenantNotEmptyError):
        migrate_sqlite_to_pg(
            MigrationConfig(sqlite_path=db_a, database_url=TEST_DB_URL, user_email="a@example.com")
        )

    # Modify db_a and re-run with --replace: updates A without touching B
    with get_conn(db_a) as conn:
        conn.execute("UPDATE transactions SET monto = 99999 WHERE dedup_key = 'dedup-1'")
    rep_a2 = migrate_sqlite_to_pg(
        MigrationConfig(sqlite_path=db_a, database_url=TEST_DB_URL, user_email="a@example.com", replace=True)
    )
    assert rep_a2.committed is True

    with pg_conn(rep_a.user_id, engine=pg_schema) as conn:
        conn.execute(text("SET LOCAL ROLE gastos_app"))
        assert conn.execute(text("SELECT monto FROM transactions WHERE dedup_key = 'dedup-1'")).scalar_one() == 99999
    with pg_conn(rep_b.user_id, engine=pg_schema) as conn:
        conn.execute(text("SET LOCAL ROLE gastos_app"))
        assert conn.execute(text("SELECT monto FROM transactions WHERE dedup_key = 'dedup-1'")).scalar_one() == 45990


@pg_only
def test_pg_rollback_on_verification_mismatch(pg_schema, tmp_path, monkeypatch):
    from sqlalchemy import text

    from app import migrate_sqlite_to_pg as mod
    from app.migrate_sqlite_to_pg import MigrationConfig, MigrationVerificationError, migrate_sqlite_to_pg
    from app.pg import pg_conn

    db_path = tmp_path / "rb.db"
    _create_populated_sqlite(db_path)
    uid = uuid.uuid4()

    def _bad_summary(conn, user_id):
        s = mod.compute_pg_summary_real(conn, user_id) if hasattr(mod, "compute_pg_summary_real") else None
        raise MigrationVerificationError("Simulated parity failure")

    monkeypatch.setattr(mod, "compute_pg_summary", _bad_summary)

    with pytest.raises(MigrationVerificationError):
        migrate_sqlite_to_pg(
            MigrationConfig(
                sqlite_path=db_path,
                database_url=TEST_DB_URL,
                user_id=uid,
                user_email="rb@example.com",
            )
        )

    with pg_conn(uid, engine=pg_schema) as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM categories")).scalar_one() == 0


@pg_only
def test_pg_preserve_ids_and_sequence_sync(pg_schema, tmp_path):
    from sqlalchemy import text

    from app.migrate_sqlite_to_pg import MigrationConfig, migrate_sqlite_to_pg
    from app.pg import pg_conn

    db_path = tmp_path / "preserve.db"
    _create_populated_sqlite(db_path, id_offset=100)

    rep = migrate_sqlite_to_pg(
        MigrationConfig(
            sqlite_path=db_path,
            database_url=TEST_DB_URL,
            user_email="preserve@example.com",
            preserve_ids=True,
        )
    )
    assert rep.committed is True

    with pg_conn(rep.user_id, engine=pg_schema) as conn:
        cat_ids = [r[0] for r in conn.execute(text("SELECT id FROM categories ORDER BY id")).fetchall()]
        assert cat_ids == [101, 102]
        # Next insert without explicit ID must not collide
        new_id = conn.execute(
            text("INSERT INTO categories (user_id, name) VALUES (:u, 'Extra') RETURNING id"),
            {"u": rep.user_id},
        ).scalar_one()
        assert new_id > 102


@pg_only
def test_pg_schema_revision_validation(pg_schema, tmp_path):
    from alembic import command
    from alembic.config import Config

    from app.migrate_sqlite_to_pg import MigrationConfig, SchemaValidationError, migrate_sqlite_to_pg

    db_path = tmp_path / "rev_check.db"
    _create_populated_sqlite(db_path)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))

    # Pre-RLS revision 0001 must be rejected
    command.downgrade(cfg, "0001")
    with pytest.raises(SchemaValidationError):
        migrate_sqlite_to_pg(
            MigrationConfig(
                sqlite_path=db_path,
                database_url=TEST_DB_URL,
                user_email="rev0001@example.com",
            )
        )

    # Minimum required revision 0002 must reject non-empty bank_accounts
    # (pre-0012 PG schema lacks bank_accounts table and bank_account_id columns)
    command.upgrade(cfg, "0002")
    with pytest.raises(SchemaValidationError, match="bank_accounts"):
        migrate_sqlite_to_pg(
            MigrationConfig(
                sqlite_path=db_path,
                database_url=TEST_DB_URL,
                user_email="rev0002_ba@example.com",
            )
        )

    # Minimum required revision 0002 must succeed when no bank_accounts rows exist
    import shutil

    db_0002_path = tmp_path / "rev_check_0002.db"
    shutil.copy2(db_path, db_0002_path)
    with get_conn(db_0002_path) as conn:
        conn.execute("UPDATE uploads SET bank_account_id = NULL")
        conn.execute("UPDATE transactions SET bank_account_id = NULL")
        conn.execute("DELETE FROM bank_accounts")

    rep_0002 = migrate_sqlite_to_pg(
        MigrationConfig(
            sqlite_path=db_0002_path,
            database_url=TEST_DB_URL,
            user_email="rev0002@example.com",
        )
    )
    assert rep_0002.committed is True

    # Current head (>= 0012) must also succeed with full data including bank_accounts
    command.upgrade(cfg, "head")
    rep_head = migrate_sqlite_to_pg(
        MigrationConfig(
            sqlite_path=db_path,
            database_url=TEST_DB_URL,
            user_email="revhead@example.com",
        )
    )
    assert rep_head.committed is True


# ---------------- Additional unit tests for app/migrate_sqlite_to_pg.py ----------------


def test_derive_user_uuid_and_normalize_database_url():
    from app.migrate_sqlite_to_pg import derive_user_uuid, normalize_database_url

    with pytest.raises(ValueError):
        derive_user_uuid("")
    with pytest.raises(ValueError):
        derive_user_uuid("   ")

    assert derive_user_uuid("  User@Example.COM ") == derive_user_uuid("user@example.com")
    assert normalize_database_url("  postgres://u:p@h:5432/db  ") == "postgresql+psycopg://u:p@h:5432/db"
    assert normalize_database_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"


def test_sqlite_type_validators_edge_cases():
    from app.migrate_sqlite_to_pg import (
        DataValidationError,
        parse_sqlite_bool,
        parse_sqlite_date,
        parse_sqlite_timestamptz,
        validate_int_range,
        validate_text_no_nul,
    )

    # parse_sqlite_bool
    assert parse_sqlite_bool(None, default=True, table="t", column="c", row_id=1) is True
    assert parse_sqlite_bool(False, default=True, table="t", column="c", row_id=1) is False
    assert parse_sqlite_bool(" 0 ", default=True, table="t", column="c", row_id=1) is False
    assert parse_sqlite_bool(" 1 ", default=False, table="t", column="c", row_id=1) is True
    with pytest.raises(DataValidationError):
        parse_sqlite_bool(2, default=False, table="t", column="c", row_id=1)
    with pytest.raises(DataValidationError):
        parse_sqlite_bool([], default=False, table="t", column="c", row_id=1)

    # parse_sqlite_date
    d = date(2026, 4, 15)
    assert parse_sqlite_date(d, nullable=False, table="t", column="c", row_id=1) == d
    with pytest.raises(DataValidationError):
        parse_sqlite_date(None, nullable=False, table="t", column="c", row_id=1)
    with pytest.raises(DataValidationError):
        parse_sqlite_date(datetime(2026, 4, 15), nullable=False, table="t", column="c", row_id=1)
    with pytest.raises(DataValidationError):
        parse_sqlite_date(12345, nullable=False, table="t", column="c", row_id=1)

    # parse_sqlite_timestamptz
    naive_dt = datetime(2026, 4, 15, 10, 30, 0)
    assert parse_sqlite_timestamptz(naive_dt, table="t", column="c", row_id=1) == naive_dt.replace(tzinfo=timezone.utc)
    aware_dt = datetime(2026, 4, 15, 12, 30, 0, tzinfo=timezone.utc)
    assert parse_sqlite_timestamptz(aware_dt, table="t", column="c", row_id=1) == aware_dt
    assert parse_sqlite_timestamptz("2026-04-15T12:00:00+02:00", table="t", column="c", row_id=1) == datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(DataValidationError):
        parse_sqlite_timestamptz("", table="t", column="c", row_id=1)
    with pytest.raises(DataValidationError):
        parse_sqlite_timestamptz("not-a-timestamp", table="t", column="c", row_id=1)

    # validate_int_range
    with pytest.raises(DataValidationError):
        validate_int_range(None, bits=32, nullable=False, table="t", column="c", row_id=1)
    with pytest.raises(DataValidationError):
        validate_int_range(True, bits=32, nullable=False, table="t", column="c", row_id=1)
    with pytest.raises(DataValidationError):
        validate_int_range(-(2**31) - 1, bits=32, nullable=False, table="t", column="c", row_id=1)

    # validate_text_no_nul
    with pytest.raises(DataValidationError):
        validate_text_no_nul(None, nullable=False, table="t", column="c", row_id=1)
    assert validate_text_no_nul(12345, nullable=False, table="t", column="c", row_id=1) == "12345"


def test_open_sqlite_readonly_missing_and_schema_missing_column(tmp_path):
    from app.migrate_sqlite_to_pg import SchemaValidationError, _open_sqlite_readonly, extract_sqlite_snapshot

    with pytest.raises(SchemaValidationError):
        _open_sqlite_readonly(tmp_path / "does_not_exist.db")

    with pytest.raises(SchemaValidationError):
        _open_sqlite_readonly(tmp_path)  # directory instead of file

    db_path = tmp_path / "missing_col.db"
    _create_populated_sqlite(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("ALTER TABLE categories DROP COLUMN color")

    with pytest.raises(SchemaValidationError, match="missing columns"):
        extract_sqlite_snapshot(db_path)


def test_fk_validation_hard_and_nullable_fks(tmp_path):
    from app.migrate_sqlite_to_pg import ForeignKeyIntegrityError, _validate_and_fix_fks

    def _base_tables():
        return {
            "categories": [{"id": 1, "name": "Cat", "color": "#000000", "monthly_budget": 0, "sort_order": 0}],
            "subcategories": [{"id": 10, "category_id": 1, "name": "Sub"}],
            "rules": [{"id": 20, "pattern": "P", "match_type": "contains", "titular_filter": "all", "tx_type": "gasto", "category_id": 1, "subcategory_id": 10, "priority": 0, "exclude_from_summary": False, "created_at": datetime.now(timezone.utc)}],
            "credit_cards": [{"id": 30, "name": "C", "credit_limit": 0, "billing_day": 20, "due_day": 5, "color": "#000000", "is_active": True, "created_at": datetime.now(timezone.utc)}],
            "bank_accounts": [],
            "uploads": [{"id": 40, "filename": "f.pdf", "account_type": "credit_cmr", "credit_card_id": 30, "bank_account_id": None, "billing_cycle": "2026-01", "total_rows": 0, "inserted_rows": 0, "updated_rows": 0, "skipped_rows": 0, "uploaded_at": datetime.now(timezone.utc)}],
            "transactions": [{"id": 50, "purchase_date": date(2026, 1, 1), "billing_cycle": "2026-01", "account_type": "credit_cmr", "tx_type": "gasto", "description_raw": "X", "description_clean": "X", "monto": 100, "cuota_num": 1, "cuotas_total": 1, "cuotas_pendientes": 0, "valor_cuota": 100, "category_id": 1, "subcategory_id": 10, "rule_id": 20, "upload_id": 40, "credit_card_id": 30, "bank_account_id": None, "dedup_key": "k1", "occurrence_index": 1, "exclude_from_summary": False, "created_at": datetime.now(timezone.utc)}],
            "fixed_expenses": [],
            "pending_items": [],
            "monthly_category_budgets": [],
            "app_settings": [],
            "transaction_reconciliations": [],
        }

    # Hard FK: monthly_category_budgets.category_id
    t1 = _base_tables()
    t1["monthly_category_budgets"] = [{"id": 1, "month": "2026-01", "category_id": 999, "budget": 1000}]
    with pytest.raises(ForeignKeyIntegrityError, match="monthly_category_budgets.category_id"):
        _validate_and_fix_fks(t1, nullify_orphans=True)

    # Hard FK: transaction_reconciliations.source_tx_id & target_tx_id
    t2 = _base_tables()
    t2["transaction_reconciliations"] = [{"id": 1, "source_tx_id": 999, "target_tx_id": 50, "kind": "card_payment", "confidence": 95, "status": "suggested", "created_by": "auto", "created_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc)}]
    with pytest.raises(ForeignKeyIntegrityError, match="source_tx_id"):
        _validate_and_fix_fks(t2, nullify_orphans=True)

    t3 = _base_tables()
    t3["transaction_reconciliations"] = [{"id": 1, "source_tx_id": 50, "target_tx_id": 999, "kind": "card_payment", "confidence": 95, "status": "suggested", "created_by": "auto", "created_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc)}]
    with pytest.raises(ForeignKeyIntegrityError, match="target_tx_id"):
        _validate_and_fix_fks(t3, nullify_orphans=True)

    # Nullable FKs: reject when nullify_orphans=False, nullify when True
    t4 = _base_tables()
    t4["rules"][0]["category_id"] = 999
    t4["rules"][0]["subcategory_id"] = 999
    t4["uploads"][0]["credit_card_id"] = 999
    t4["transactions"][0]["category_id"] = 999
    t4["transactions"][0]["subcategory_id"] = 999
    t4["transactions"][0]["upload_id"] = 999
    t4["transactions"][0]["credit_card_id"] = 999
    with pytest.raises(ForeignKeyIntegrityError):
        _validate_and_fix_fks(t4, nullify_orphans=False)

    nullified = _validate_and_fix_fks(t4, nullify_orphans=True)
    assert nullified == 7
    assert t4["rules"][0]["category_id"] is None
    assert t4["rules"][0]["subcategory_id"] is None
    assert t4["uploads"][0]["credit_card_id"] is None
    assert t4["transactions"][0]["category_id"] is None
    assert t4["transactions"][0]["subcategory_id"] is None
    assert t4["transactions"][0]["upload_id"] is None
    assert t4["transactions"][0]["credit_card_id"] is None


def test_reconciliations_convert_summary_remap_and_parity_mismatch():
    from app.migrate_sqlite_to_pg import (
        MigrationVerificationError,
        SchemaValidationError,
        _assert_parity,
        _compute_summary_from_tables,
        _convert_row,
        _remap_row,
    )

    with pytest.raises(SchemaValidationError, match="Unknown table"):
        _convert_row("nonexistent_table", {"id": 1})

    rec_raw = {
        "id": 7,
        "source_tx_id": 100,
        "target_tx_id": 200,
        "kind": "card_payment",
        "status": "confirmed",
        "confidence": 95,
        "match_reason": "exact match",
        "prev_source_tx_type": "gasto",
        "prev_target_tx_type": "pago_tarjeta",
        "created_by": "auto",
        "created_at": "2026-02-01 12:00:00",
        "updated_at": "2026-02-02 12:00:00",
    }
    rec_conv = _convert_row("transaction_reconciliations", rec_raw)
    assert rec_conv["id"] == 7
    assert rec_conv["confidence"] == 95
    assert rec_conv["status"] == "confirmed"

    remapped = _remap_row(
        "transaction_reconciliations",
        rec_conv,
        "u-1",
        {"transactions": {100: 1000, 200: 2000}},
        preserve_ids=False,
    )
    assert "id" not in remapped
    assert remapped["source_tx_id"] == 1000
    assert remapped["target_tx_id"] == 2000
    assert remapped["user_id"] == "u-1"

    tables = {
        "categories": [],
        "subcategories": [],
        "rules": [],
        "credit_cards": [],
        "bank_accounts": [],
        "uploads": [],
        "transactions": [],
        "fixed_expenses": [],
        "pending_items": [],
        "monthly_category_budgets": [],
        "app_settings": [],
        "projection_partner_incomes": [],
        "transaction_reconciliations": [rec_conv],
        "net_worth_snapshots": [],
    }
    s1 = _compute_summary_from_tables(tables)
    assert s1.counts["transaction_reconciliations"] == 1

    # Parity mismatch detection
    s2 = _compute_summary_from_tables({**tables, "transaction_reconciliations": []})
    with pytest.raises(MigrationVerificationError, match="parity verification failed"):
        _assert_parity(s1, s2)


def test_migrate_config_errors_and_cli_exit_codes(tmp_path, monkeypatch, capsys):
    from app.migrate_sqlite_to_pg import MigrationConfig, MigrationError, main, migrate_sqlite_to_pg

    db_path = tmp_path / "cli.db"
    _create_populated_sqlite(db_path)

    with pytest.raises(ValueError, match="batch_size"):
        migrate_sqlite_to_pg(MigrationConfig(sqlite_path=db_path, batch_size=0, dry_run=True))

    with pytest.raises(MigrationError, match="DATABASE_URL"):
        migrate_sqlite_to_pg(MigrationConfig(sqlite_path=db_path, database_url=None, dry_run=False, user_email="a@b.com"))

    # CLI offline dry-run with --nullify-orphans
    rc = main(["--sqlite-path", str(db_path), "--user-email", "cli@example.com", "--dry-run", "--nullify-orphans", "--batch-size", "2"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" in out

    # CLI MigrationError -> exit 1
    rc_err = main(["--sqlite-path", str(tmp_path / "missing.db"), "--user-email", "cli@example.com", "--dry-run"])
    assert rc_err == 1
    assert "Migration failed" in capsys.readouterr().err

    # CLI unexpected Exception -> exit 1
    def _boom(*a, **kw):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr("app.migrate_sqlite_to_pg.migrate_sqlite_to_pg", _boom)
    rc_unexp = main(["--sqlite-path", str(db_path), "--user-email", "cli@example.com", "--dry-run"])
    assert rc_unexp == 1
    assert "Unexpected migration error" in capsys.readouterr().err


def _create_sqlite_with_splits_r2_receipts(db_path: Path, id_offset: int = 0) -> None:
    """Create a populated SQLite DB with split transactions, R2 upload metadata, and receipts."""
    _create_populated_sqlite(db_path, id_offset=id_offset)
    with get_conn(db_path) as conn:
        parent_row = conn.execute(
            "SELECT id, category_id, subcategory_id, upload_id, credit_card_id FROM transactions WHERE dedup_key = 'dedup-1'"
        ).fetchone()
        parent_id = parent_row[0]
        cat_id = parent_row[1]
        sub_id = parent_row[2]
        upload_id = parent_row[3]
        card_id = parent_row[4]

        # Populate R2 metadata on existing upload
        conn.execute(
            """
            UPDATE uploads
            SET storage_key = 'uploads/u1/cmr_2026_02.pdf',
                storage_bucket = 'gastos-bucket',
                file_size_bytes = 123456,
                file_sha256 = 'deadbeefcafebabe',
                content_type = 'application/pdf'
            WHERE id = ?
            """,
            (upload_id,),
        )

        # Insert split child transaction with parent_tx_id
        child_id = 60 + id_offset if id_offset else None
        if child_id:
            conn.execute(
                "INSERT INTO transactions (id, dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle, "
                "description_raw, description_clean, titular_adicional, monto, saldo, is_income, cuotas_pendientes, valor_cuota, tx_type, "
                "category_id, subcategory_id, third_party_name, notes, exclude_from_summary, categorized_by, rule_id, upload_id, credit_card_id, parent_tx_id, created_at, updated_at) "
                "VALUES (?, 'dedup-1-split-1', 1, 'credit_cmr', '2026-02-15', '2026-02', '2026-02', "
                "'JUMBO COSTANERA', 'Jumbo Costanera (Split)', 'Titular', 15000, NULL, 0, 1, 15000, 'gasto', "
                "?, ?, NULL, 'Parte split', 0, 'manual', NULL, ?, ?, ?, '2026-02-15 18:05:00', '2026-02-15 18:05:00')",
                (child_id, cat_id, sub_id, upload_id, card_id, parent_id),
            )
        else:
            conn.execute(
                "INSERT INTO transactions (dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle, "
                "description_raw, description_clean, titular_adicional, monto, saldo, is_income, cuotas_pendientes, valor_cuota, tx_type, "
                "category_id, subcategory_id, third_party_name, notes, exclude_from_summary, categorized_by, rule_id, upload_id, credit_card_id, parent_tx_id, created_at, updated_at) "
                "VALUES ('dedup-1-split-1', 1, 'credit_cmr', '2026-02-15', '2026-02', '2026-02', "
                "'JUMBO COSTANERA', 'Jumbo Costanera (Split)', 'Titular', 15000, NULL, 0, 1, 15000, 'gasto', "
                "?, ?, NULL, 'Parte split', 0, 'manual', NULL, ?, ?, ?, '2026-02-15 18:05:00', '2026-02-15 18:05:00')",
                (cat_id, sub_id, upload_id, card_id, parent_id),
            )

        # Insert receipts: one linked to parent_id, one unlinked (transaction_id IS NULL)
        r1_id = 70 + id_offset if id_offset else None
        r2_id = 71 + id_offset if id_offset else None
        if r1_id:
            conn.execute(
                "INSERT INTO receipts (id, transaction_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket, notes, uploaded_at) "
                "VALUES (?, ?, 'boleta_jumbo.jpg', 'image/jpeg', 54321, 'abc123', 'receipts/u1/boleta_jumbo.jpg', 'gastos-bucket', 'Boleta supermercado', '2026-02-15 19:00:00')",
                (r1_id, parent_id),
            )
            conn.execute(
                "INSERT INTO receipts (id, transaction_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket, notes, uploaded_at) "
                "VALUES (?, NULL, 'sin_tx.pdf', 'application/pdf', 9876, 'def456', 'receipts/u1/sin_tx.pdf', 'gastos-bucket', NULL, '2026-02-16 10:00:00')",
                (r2_id,),
            )
        else:
            conn.execute(
                "INSERT INTO receipts (transaction_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket, notes, uploaded_at) "
                "VALUES (?, 'boleta_jumbo.jpg', 'image/jpeg', 54321, 'abc123', 'receipts/u1/boleta_jumbo.jpg', 'gastos-bucket', 'Boleta supermercado', '2026-02-15 19:00:00')",
                (parent_id,),
            )
            conn.execute(
                "INSERT INTO receipts (transaction_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket, notes, uploaded_at) "
                "VALUES (NULL, 'sin_tx.pdf', 'application/pdf', 9876, 'def456', 'receipts/u1/sin_tx.pdf', 'gastos-bucket', NULL, '2026-02-16 10:00:00')"
            )


def test_splits_r2_and_receipts_snapshot_and_digest(tmp_path):
    from app.migrate_sqlite_to_pg import TABLES, compute_snapshot_summary, extract_sqlite_snapshot

    assert "receipts" in TABLES

    db_a = tmp_path / "split_a.db"
    db_b = tmp_path / "split_b.db"
    _create_sqlite_with_splits_r2_receipts(db_a, id_offset=10)
    _create_sqlite_with_splits_r2_receipts(db_b, id_offset=500)

    snap_a = extract_sqlite_snapshot(db_a)
    snap_b = extract_sqlite_snapshot(db_b)

    split_tx = [t for t in snap_a.tables["transactions"] if t["dedup_key"] == "dedup-1-split-1"][0]
    parent_tx = [t for t in snap_a.tables["transactions"] if t["dedup_key"] == "dedup-1"][0]
    assert split_tx["parent_tx_id"] == parent_tx["id"]

    up = snap_a.tables["uploads"][0]
    assert up["storage_key"] == "uploads/u1/cmr_2026_02.pdf"
    assert up["storage_bucket"] == "gastos-bucket"
    assert up["file_size_bytes"] == 123456
    assert up["file_sha256"] == "deadbeefcafebabe"
    assert up["content_type"] == "application/pdf"

    assert len(snap_a.tables["receipts"]) == 2
    sum_a = compute_snapshot_summary(snap_a)
    sum_b = compute_snapshot_summary(snap_b)
    assert sum_a.counts["receipts"] == 2
    assert sum_a == sum_b

    # Mutate R2 metadata on uploads -> uploads digest must change
    with get_conn(db_b) as conn:
        conn.execute("UPDATE uploads SET file_size_bytes = 999999")
    sum_b_r2 = compute_snapshot_summary(extract_sqlite_snapshot(db_b))
    assert sum_a.digests["uploads"] != sum_b_r2.digests["uploads"]

    # Mutate receipt notes -> receipts digest must change
    with get_conn(db_b) as conn:
        conn.execute("UPDATE receipts SET notes = 'Modificada' WHERE filename = 'boleta_jumbo.jpg'")
    sum_b_rec = compute_snapshot_summary(extract_sqlite_snapshot(db_b))
    assert sum_a.digests["receipts"] != sum_b_rec.digests["receipts"]


def test_fk_validation_splits_and_receipts(tmp_path):
    from app.migrate_sqlite_to_pg import ForeignKeyIntegrityError, extract_sqlite_snapshot

    # 1) Dangling parent_tx_id
    db1 = tmp_path / "dangling_parent.db"
    _create_sqlite_with_splits_r2_receipts(db1)
    raw = sqlite3.connect(str(db1))
    raw.execute("PRAGMA foreign_keys = OFF;")
    raw.execute("UPDATE transactions SET parent_tx_id = 999999 WHERE dedup_key = 'dedup-1-split-1'")
    raw.commit()
    raw.close()

    with pytest.raises(ForeignKeyIntegrityError, match="parent_tx_id"):
        extract_sqlite_snapshot(db1, nullify_orphans=False)

    snap1 = extract_sqlite_snapshot(db1, nullify_orphans=True)
    split_tx = [t for t in snap1.tables["transactions"] if t["dedup_key"] == "dedup-1-split-1"][0]
    assert split_tx["parent_tx_id"] is None

    # 2) Self-referencing parent_tx_id == id
    db2 = tmp_path / "self_parent.db"
    _create_sqlite_with_splits_r2_receipts(db2)
    raw = sqlite3.connect(str(db2))
    raw.execute("PRAGMA foreign_keys = OFF;")
    raw.execute("UPDATE transactions SET parent_tx_id = id WHERE dedup_key = 'dedup-1-split-1'")
    raw.commit()
    raw.close()

    with pytest.raises(ForeignKeyIntegrityError, match="parent_tx_id"):
        extract_sqlite_snapshot(db2, nullify_orphans=False)

    snap2 = extract_sqlite_snapshot(db2, nullify_orphans=True)
    split_tx2 = [t for t in snap2.tables["transactions"] if t["dedup_key"] == "dedup-1-split-1"][0]
    assert split_tx2["parent_tx_id"] is None

    # 3) Dangling receipts.transaction_id
    db3 = tmp_path / "dangling_receipt.db"
    _create_sqlite_with_splits_r2_receipts(db3)
    raw = sqlite3.connect(str(db3))
    raw.execute("PRAGMA foreign_keys = OFF;")
    raw.execute("UPDATE receipts SET transaction_id = 999999 WHERE filename = 'boleta_jumbo.jpg'")
    raw.commit()
    raw.close()

    with pytest.raises(ForeignKeyIntegrityError, match="receipts.transaction_id"):
        extract_sqlite_snapshot(db3, nullify_orphans=False)

    snap3 = extract_sqlite_snapshot(db3, nullify_orphans=True)
    rec = [r for r in snap3.tables["receipts"] if r["filename"] == "boleta_jumbo.jpg"][0]
    assert rec["transaction_id"] is None


def test_remap_receipts_and_two_pass_splits():
    from app.migrate_sqlite_to_pg import _convert_row, _remap_row

    rec_raw = {
        "id": 5,
        "transaction_id": 100,
        "filename": "boleta.jpg",
        "content_type": "image/jpeg",
        "file_size_bytes": 1024,
        "file_sha256": "abc",
        "storage_key": "receipts/u/boleta.jpg",
        "storage_bucket": "bucket",
        "notes": "nota",
        "uploaded_at": "2026-02-01 12:00:00",
    }
    rec_conv = _convert_row("receipts", rec_raw)
    remapped_rec = _remap_row(
        "receipts",
        rec_conv,
        "u-1",
        {"transactions": {100: 900}},
        preserve_ids=False,
    )
    assert "id" not in remapped_rec
    assert remapped_rec["transaction_id"] == 900
    assert remapped_rec["user_id"] == "u-1"


def test_pre_0012_pg_optional_bank_accounts_guards(monkeypatch):
    """bank_accounts must be skipped by pre-flight/sequence helpers when missing on pre-0012 PG."""
    import uuid
    import app.migrate_sqlite_to_pg as mod

    assert "bank_accounts" in mod._OPTIONAL_PG_TABLES

    executed_sql: list[str] = []

    class _FakeResult:
        def __init__(self, val):
            self._val = val

        def scalar_one(self):
            return self._val

    class _FakeConn:
        def execute(self, stmt, params=None):
            sql = str(stmt)
            executed_sql.append(sql)
            if "pg_get_serial_sequence" in sql:
                return _FakeResult("public.fake_seq")
            return _FakeResult(0)

    monkeypatch.setattr(mod, "_pg_table_exists", lambda conn, t: t != "bank_accounts")

    conn = _FakeConn()
    existing = mod._check_existing_tenant_rows(conn, uuid.uuid4())
    assert existing == {}
    assert not any("FROM bank_accounts" in sql for sql in executed_sql)

    executed_sql.clear()
    mod._sync_sequences(conn)
    assert not any("FROM bank_accounts" in sql for sql in executed_sql)


def test_compute_pg_summary_composes_missing_columns_pre_0012(monkeypatch):
    """Pre-0012 / 0002 PG targets missing multiple columns per table must backfill all missing keys with None."""
    import uuid
    import app.migrate_sqlite_to_pg as mod

    selected_cols_by_table: dict[str, list[str]] = {}
    captured_tables: dict[str, list[dict]] = {}

    class _FakeMappings:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def mappings(self):
            return _FakeMappings(self._rows)

    class _FakeConn:
        def execute(self, stmt, params=None):
            table_name = stmt.get_final_froms()[0].name
            col_names = [c.name for c in stmt.selected_columns]
            selected_cols_by_table[table_name] = col_names
            if table_name == "uploads":
                return _FakeResult([{"id": 10, "filename": "stmt.pdf"}])
            if table_name == "transactions":
                return _FakeResult([{"id": 20, "dedup_key": "tx-1"}])
            return _FakeResult([])

    monkeypatch.setattr(mod, "_pg_table_exists", lambda conn, t: t != "bank_accounts")
    monkeypatch.setattr(mod, "_pg_column_exists", lambda conn, t, c: False)

    def _capture_summary(tables):
        captured_tables.update(tables)
        return object()

    monkeypatch.setattr(mod, "_compute_summary_from_tables", _capture_summary)

    mod.compute_pg_summary(_FakeConn(), uuid.uuid4())

    assert "bank_accounts" not in selected_cols_by_table
    assert captured_tables["bank_accounts"] == []

    # uploads SELECT omits both R2 cols and bank_account_id, and backfills all of them
    assert "bank_account_id" not in selected_cols_by_table["uploads"]
    for col in mod._R2_UPLOAD_COLS:
        assert col not in selected_cols_by_table["uploads"]
    upload_row = captured_tables["uploads"][0]
    assert upload_row["bank_account_id"] is None
    for col in mod._R2_UPLOAD_COLS:
        assert col in upload_row and upload_row[col] is None

    # transactions SELECT omits both parent_tx_id and bank_account_id, and backfills both
    assert "parent_tx_id" not in selected_cols_by_table["transactions"]
    assert "bank_account_id" not in selected_cols_by_table["transactions"]
    tx_row = captured_tables["transactions"][0]
    assert "parent_tx_id" in tx_row and tx_row["parent_tx_id"] is None
    assert "bank_account_id" in tx_row and tx_row["bank_account_id"] is None


def test_migrate_pre_0012_pg_missing_bank_accounts_and_columns(tmp_path, monkeypatch):
    """migrate_sqlite_to_pg rejects non-null bank_accounts/bank_account_id and strips nulls on pre-0012 PG."""
    import uuid
    from datetime import date, datetime, timezone
    import app.migrate_sqlite_to_pg as mod

    now = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
    uid = uuid.uuid4()

    def _make_snapshot(
        *,
        bank_accounts=None,
        upload_bank_account_id=None,
        tx_bank_account_id=None,
    ):
        tables = {t: [] for t in mod.TABLES}
        tables["bank_accounts"] = bank_accounts or []
        tables["uploads"] = [
            {
                "id": 1,
                "filename": "u.pdf",
                "account_type": "debit",
                "credit_card_id": None,
                "bank_account_id": upload_bank_account_id,
                "statement_date": None,
                "next_billing_date": None,
                "billing_cycle": "2026-02",
                "card_last4": None,
                "account_number": None,
                "saldo_disponible": None,
                "total_rows": 0,
                "inserted_rows": 0,
                "updated_rows": 0,
                "skipped_rows": 0,
                "storage_key": None,
                "storage_bucket": None,
                "file_size_bytes": None,
                "file_sha256": None,
                "content_type": None,
                "uploaded_at": now,
            }
        ]
        tables["transactions"] = [
            {
                "id": 2,
                "dedup_key": "k-1",
                "occurrence_index": 1,
                "account_type": "debit",
                "purchase_date": date(2026, 2, 1),
                "purchase_month": "2026-02",
                "billing_cycle": "2026-02",
                "description_raw": "X",
                "description_clean": "X",
                "titular_adicional": None,
                "monto": 1000,
                "saldo": None,
                "is_income": False,
                "cuotas_pendientes": 0,
                "valor_cuota": 1000,
                "tx_type": "gasto",
                "category_id": None,
                "subcategory_id": None,
                "third_party_name": None,
                "notes": None,
                "exclude_from_summary": False,
                "categorized_by": None,
                "rule_id": None,
                "upload_id": 1,
                "credit_card_id": None,
                "bank_account_id": tx_bank_account_id,
                "parent_tx_id": None,
                "created_at": now,
                "updated_at": now,
            }
        ]
        return mod.SqliteSnapshot(
            sqlite_path=tmp_path / "dummy.db",
            user_version=mod.CURRENT_SCHEMA_VERSION,
            tables=tables,
            nullified_orphans=0,
        )

    class _FakeTx:
        def commit(self):
            pass

        def rollback(self):
            pass

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return _FakeTx()

        def execute(self, stmt, params=None):
            return None

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

        def dispose(self):
            pass

    inserted_payloads: dict[str, list[dict]] = {}

    def _fake_insert_batches(conn, tbl, rows, *, batch_size, returning_id):
        inserted_payloads[tbl.name] = [dict(r) for r in rows]
        if returning_id:
            return [i + 100 for i in range(len(rows))]
        return []

    monkeypatch.setattr(mod, "create_engine", lambda *a, **kw: _FakeEngine())
    monkeypatch.setattr(mod, "_check_pg_schema", lambda conn: None)
    monkeypatch.setattr(mod, "_resolve_or_provision_user", lambda conn, **kw: (uid, "u@test.cl"))
    monkeypatch.setattr(mod, "_check_existing_tenant_rows", lambda conn, user_id: {})
    monkeypatch.setattr(mod, "_insert_batches", _fake_insert_batches)
    monkeypatch.setattr(mod, "compute_pg_summary", lambda conn, user_id: object())
    monkeypatch.setattr(mod, "_assert_parity", lambda src, tgt: None)
    monkeypatch.setattr(mod, "_pg_table_exists", lambda conn, t: t != "bank_accounts")
    monkeypatch.setattr(
        mod,
        "_pg_column_exists",
        lambda conn, t, c: c not in ("bank_account_id", "parent_tx_id", "storage_key"),
    )

    cfg = mod.MigrationConfig(
        sqlite_path=tmp_path / "dummy.db",
        database_url="postgresql+psycopg://fake/db",
        user_id=uid,
        dry_run=False,
    )

    # A) Non-empty bank_accounts fails fast when table is missing
    snap_a = _make_snapshot(
        bank_accounts=[
            {
                "id": 1,
                "name": "CC",
                "bank": "Banco",
                "account_type": "corriente",
                "account_number": None,
                "last4": "1234",
                "initial_balance": 0,
                "color": "#000000",
                "is_active": True,
                "created_at": now,
            }
        ]
    )
    monkeypatch.setattr(mod, "extract_sqlite_snapshot", lambda *a, **kw: snap_a)
    with pytest.raises(mod.SchemaValidationError, match="bank_accounts"):
        mod.migrate_sqlite_to_pg(cfg)

    # B) Non-null uploads.bank_account_id fails fast when column is missing (partial schema)
    monkeypatch.setattr(mod, "_pg_table_exists", lambda conn, t: True)
    snap_b_with_acct = _make_snapshot(
        bank_accounts=[
            {
                "id": 1,
                "name": "CC",
                "bank": "Banco",
                "account_type": "corriente",
                "account_number": None,
                "last4": "1234",
                "initial_balance": 0,
                "color": "#000000",
                "is_active": True,
                "created_at": now,
            }
        ],
        upload_bank_account_id=1,
    )
    monkeypatch.setattr(mod, "extract_sqlite_snapshot", lambda *a, **kw: snap_b_with_acct)
    with pytest.raises(mod.SchemaValidationError, match="uploads.bank_account_id"):
        mod.migrate_sqlite_to_pg(cfg)

    # C) Non-null transactions.bank_account_id fails fast when column is missing
    snap_c_with_acct = _make_snapshot(
        bank_accounts=[
            {
                "id": 1,
                "name": "CC",
                "bank": "Banco",
                "account_type": "corriente",
                "account_number": None,
                "last4": "1234",
                "initial_balance": 0,
                "color": "#000000",
                "is_active": True,
                "created_at": now,
            }
        ],
        tx_bank_account_id=1,
    )
    monkeypatch.setattr(mod, "extract_sqlite_snapshot", lambda *a, **kw: snap_c_with_acct)
    with pytest.raises(mod.SchemaValidationError, match="transactions.bank_account_id"):
        mod.migrate_sqlite_to_pg(cfg)

    # D) When bank_accounts table is missing and all bank_account_id are None, columns are stripped cleanly
    monkeypatch.setattr(mod, "_pg_table_exists", lambda conn, t: t != "bank_accounts")
    inserted_payloads.clear()
    snap_d = _make_snapshot(bank_accounts=[], upload_bank_account_id=None, tx_bank_account_id=None)
    monkeypatch.setattr(mod, "extract_sqlite_snapshot", lambda *a, **kw: snap_d)
    report = mod.migrate_sqlite_to_pg(cfg)
    assert report.committed is True
    assert "bank_accounts" not in inserted_payloads
    assert "bank_account_id" not in inserted_payloads["uploads"][0]
    assert "bank_account_id" not in inserted_payloads["transactions"][0]
    assert "parent_tx_id" not in inserted_payloads["transactions"][0]
    for col in mod._R2_UPLOAD_COLS:
        assert col not in inserted_payloads["uploads"][0]
