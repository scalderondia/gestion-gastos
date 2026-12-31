"""Deterministic, atomic SQLite -> PostgreSQL migration tool.

Migrates an existing single-user SQLite database into the multi-tenant
PostgreSQL schema provisioned by Alembic (at least 0002_rls_policies, up to head).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sqlite3
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
    create_engine,
    delete,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.pool import NullPool

from app.migrations import CURRENT_SCHEMA_VERSION

logger = logging.getLogger(__name__)

# Fixed UUIDv5 namespace for deterministic user UUID derivation from email.
MIGRATION_USER_NAMESPACE = uuid.UUID("7f3b8c2e-5a1d-4e9b-9c3f-1a2b3c4d5e6f")
MIN_ALEMBIC_REVISION = "0002"
EXPECTED_ALEMBIC_REVISION = MIN_ALEMBIC_REVISION  # backwards-compatible alias
_ALEMBIC_DIR = Path(__file__).resolve().parent.parent / "alembic"

# Topological order matching alembic/versions/0001_baseline_schema.py:TABLES.
TABLES: tuple[str, ...] = (
    "categories",
    "subcategories",
    "rules",
    "credit_cards",
    "bank_accounts",
    "uploads",
    "transactions",
    "receipts",
    "transaction_reconciliations",
    "app_settings",
    "fixed_expenses",
    "pending_items",
    "projection_partner_incomes",
    "monthly_category_budgets",
    "net_worth_snapshots",
)

ID_TABLES: tuple[str, ...] = (
    "categories",
    "subcategories",
    "rules",
    "credit_cards",
    "bank_accounts",
    "uploads",
    "transactions",
    "receipts",
    "transaction_reconciliations",
    "fixed_expenses",
    "pending_items",
    "net_worth_snapshots",
)

_CANONICAL_ORDER_BY: dict[str, str] = {
    "categories": "id ASC",
    "subcategories": "id ASC",
    "rules": "id ASC",
    "credit_cards": "id ASC",
    "bank_accounts": "id ASC",
    "uploads": "id ASC",
    "transactions": "id ASC",
    "receipts": "id ASC",
    "transaction_reconciliations": "id ASC",
    "app_settings": "key ASC",
    "fixed_expenses": "id ASC",
    "pending_items": "id ASC",
    "projection_partner_incomes": "month ASC",
    "monthly_category_budgets": "month ASC, category_id ASC",
    "net_worth_snapshots": "id ASC",
}

_OPTIONAL_PG_TABLES: tuple[str, ...] = (
    "bank_accounts",
    "receipts",
    "transaction_reconciliations",
    "net_worth_snapshots",
)

_R2_UPLOAD_COLS: tuple[str, ...] = (
    "storage_key",
    "storage_bucket",
    "file_size_bytes",
    "file_sha256",
    "content_type",
)


# ---------------- Exceptions ----------------

class MigrationError(Exception):
    """Base error for SQLite -> PostgreSQL migration failures."""


class SchemaValidationError(MigrationError):
    """Raised when source SQLite or target PostgreSQL schema is invalid/outdated."""


class DataValidationError(MigrationError):
    """Raised when a source SQLite value cannot be safely converted for PostgreSQL."""


class ForeignKeyIntegrityError(MigrationError):
    """Raised when source SQLite rows contain dangling foreign-key references."""


class TenantNotEmptyError(MigrationError):
    """Raised when target tenant already has rows and --replace is not set."""


class MigrationVerificationError(MigrationError):
    """Raised when pre-commit parity verification detects a mismatch."""


# ---------------- SQLAlchemy Core Schema ----------------

metadata = MetaData()

users_tbl = Table(
    "users",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("email", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=True),
)

categories_tbl = Table(
    "categories",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("name", Text, nullable=False),
    Column("color", Text, nullable=False),
    Column("monthly_budget", BigInteger, nullable=False),
    Column("sort_order", Integer, nullable=False),
)

subcategories_tbl = Table(
    "subcategories",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("category_id", BigInteger, nullable=False),
    Column("name", Text, nullable=False),
)

rules_tbl = Table(
    "rules",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("pattern", Text, nullable=False),
    Column("match_type", Text, nullable=False),
    Column("titular_filter", Text, nullable=False),
    Column("tx_type", Text, nullable=False),
    Column("category_id", BigInteger, nullable=True),
    Column("subcategory_id", BigInteger, nullable=True),
    Column("third_party_name", Text, nullable=True),
    Column("min_amount", BigInteger, nullable=True),
    Column("max_amount", BigInteger, nullable=True),
    Column("priority", Integer, nullable=False),
    Column("exclude_from_summary", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

credit_cards_tbl = Table(
    "credit_cards",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("name", Text, nullable=False),
    Column("bank", Text, nullable=False),
    Column("last4", Text, nullable=True),
    Column("credit_limit", BigInteger, nullable=False),
    Column("billing_day", Integer, nullable=True),
    Column("due_day", Integer, nullable=True),
    Column("color", Text, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

bank_accounts_tbl = Table(
    "bank_accounts",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("name", Text, nullable=False),
    Column("bank", Text, nullable=False),
    Column("account_type", Text, nullable=False),
    Column("account_number", Text, nullable=True),
    Column("last4", Text, nullable=True),
    Column("initial_balance", BigInteger, nullable=False),
    Column("color", Text, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

uploads_tbl = Table(
    "uploads",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("filename", Text, nullable=False),
    Column("account_type", Text, nullable=False),
    Column("credit_card_id", BigInteger, nullable=True),
    Column("bank_account_id", BigInteger, nullable=True),
    Column("statement_date", Date, nullable=True),
    Column("next_billing_date", Date, nullable=True),
    Column("billing_cycle", Text, nullable=True),
    Column("card_last4", Text, nullable=True),
    Column("account_number", Text, nullable=True),
    Column("saldo_disponible", BigInteger, nullable=True),
    Column("total_rows", Integer, nullable=False),
    Column("inserted_rows", Integer, nullable=False),
    Column("updated_rows", Integer, nullable=False),
    Column("skipped_rows", Integer, nullable=False),
    Column("storage_key", Text, nullable=True),
    Column("storage_bucket", Text, nullable=True),
    Column("file_size_bytes", BigInteger, nullable=True),
    Column("file_sha256", Text, nullable=True),
    Column("content_type", Text, nullable=True),
    Column("uploaded_at", DateTime(timezone=True), nullable=False),
)

transactions_tbl = Table(
    "transactions",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("dedup_key", Text, nullable=False),
    Column("occurrence_index", Integer, nullable=False),
    Column("account_type", Text, nullable=False),
    Column("purchase_date", Date, nullable=False),
    Column("purchase_month", Text, nullable=False),
    Column("billing_cycle", Text, nullable=False),
    Column("description_raw", Text, nullable=False),
    Column("description_clean", Text, nullable=False),
    Column("titular_adicional", Text, nullable=False),
    Column("monto", BigInteger, nullable=False),
    Column("saldo", BigInteger, nullable=True),
    Column("is_income", Boolean, nullable=False),
    Column("cuotas_pendientes", Integer, nullable=False),
    Column("valor_cuota", BigInteger, nullable=False),
    Column("tx_type", Text, nullable=False),
    Column("category_id", BigInteger, nullable=True),
    Column("subcategory_id", BigInteger, nullable=True),
    Column("third_party_name", Text, nullable=True),
    Column("notes", Text, nullable=True),
    Column("exclude_from_summary", Boolean, nullable=False),
    Column("categorized_by", Text, nullable=False),
    Column("rule_id", BigInteger, nullable=True),
    Column("upload_id", BigInteger, nullable=True),
    Column("credit_card_id", BigInteger, nullable=True),
    Column("bank_account_id", BigInteger, nullable=True),
    Column("parent_tx_id", BigInteger, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

receipts_tbl = Table(
    "receipts",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("transaction_id", BigInteger, nullable=True),
    Column("filename", Text, nullable=False),
    Column("content_type", Text, nullable=False),
    Column("file_size_bytes", BigInteger, nullable=False),
    Column("file_sha256", Text, nullable=False),
    Column("storage_key", Text, nullable=False),
    Column("storage_bucket", Text, nullable=False),
    Column("notes", Text, nullable=True),
    Column("uploaded_at", DateTime(timezone=True), nullable=False),
)

app_settings_tbl = Table(
    "app_settings",
    metadata,
    Column("user_id", Uuid(as_uuid=True), primary_key=True),
    Column("key", Text, primary_key=True),
    Column("value", Text, nullable=False),
)

fixed_expenses_tbl = Table(
    "fixed_expenses",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("name", Text, nullable=False),
    Column("amount", BigInteger, nullable=False),
    Column("entry_type", Text, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("active_months", Text, nullable=True),
    Column("notes", Text, nullable=True),
)

pending_items_tbl = Table(
    "pending_items",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("month", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("amount", BigInteger, nullable=False),
    Column("direction", Text, nullable=False),
    Column("is_done", Boolean, nullable=False),
    Column("settled_month", Text, nullable=True),
    Column("origin_month", Text, nullable=True),
    Column("notes", Text, nullable=True),
)

projection_partner_incomes_tbl = Table(
    "projection_partner_incomes",
    metadata,
    Column("user_id", Uuid(as_uuid=True), primary_key=True),
    Column("month", Text, primary_key=True),
    Column("amount", BigInteger, nullable=False),
)

monthly_category_budgets_tbl = Table(
    "monthly_category_budgets",
    metadata,
    Column("user_id", Uuid(as_uuid=True), primary_key=True),
    Column("month", Text, primary_key=True),
    Column("category_id", BigInteger, primary_key=True),
    Column("budget", BigInteger, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

transaction_reconciliations_tbl = Table(
    "transaction_reconciliations",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("source_tx_id", BigInteger, nullable=False),
    Column("target_tx_id", BigInteger, nullable=False),
    Column("kind", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("confidence", Integer, nullable=False),
    Column("match_reason", Text, nullable=True),
    Column("prev_source_tx_type", Text, nullable=True),
    Column("prev_target_tx_type", Text, nullable=True),
    Column("created_by", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

net_worth_snapshots_tbl = Table(
    "net_worth_snapshots",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid(as_uuid=True), nullable=False),
    Column("month", Text, nullable=False),
    Column("debit_balance", BigInteger, nullable=False),
    Column("mercado_pago_balance", BigInteger, nullable=False),
    Column("cash_balance", BigInteger, nullable=False),
    Column("fintual_balance", BigInteger, nullable=False),
    Column("liquid_cash", BigInteger, nullable=False),
    Column("third_party_receivable", BigInteger, nullable=False),
    Column("total_assets", BigInteger, nullable=False),
    Column("own_installments_debt", BigInteger, nullable=False),
    Column("third_party_installments_debt", BigInteger, nullable=False),
    Column("cmr_current_1c", BigInteger, nullable=False),
    Column("total_liabilities", BigInteger, nullable=False),
    Column("net_worth", BigInteger, nullable=False),
    Column("monthly_base_burn", BigInteger, nullable=False),
    Column("emergency_months", Float, nullable=False),
    Column("source", Text, nullable=False),
    Column("notes", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

TABLE_MAP: dict[str, Table] = {
    "categories": categories_tbl,
    "subcategories": subcategories_tbl,
    "rules": rules_tbl,
    "credit_cards": credit_cards_tbl,
    "bank_accounts": bank_accounts_tbl,
    "uploads": uploads_tbl,
    "transactions": transactions_tbl,
    "receipts": receipts_tbl,
    "transaction_reconciliations": transaction_reconciliations_tbl,
    "app_settings": app_settings_tbl,
    "fixed_expenses": fixed_expenses_tbl,
    "pending_items": pending_items_tbl,
    "projection_partner_incomes": projection_partner_incomes_tbl,
    "monthly_category_budgets": monthly_category_budgets_tbl,
    "net_worth_snapshots": net_worth_snapshots_tbl,
}

# Expected source SQLite columns (without user_id).
EXPECTED_SQLITE_COLUMNS: dict[str, tuple[str, ...]] = {
    t: tuple(c.name for c in tbl.columns if c.name != "user_id")
    for t, tbl in TABLE_MAP.items()
}


# ---------------- Pure Parsing & Validation Helpers ----------------

def derive_user_uuid(email: str) -> uuid.UUID:
    """Derive a deterministic UUIDv5 from a normalized email address."""
    normalized = email.strip().lower()
    if not normalized:
        raise ValueError("Email cannot be empty")
    return uuid.uuid5(MIGRATION_USER_NAMESPACE, normalized)


def normalize_database_url(url: str) -> str:
    """Normalize postgresql:// or postgres:// URLs to psycopg v3 driver."""
    cleaned = url.strip()
    for prefix in ("postgresql://", "postgres://"):
        if cleaned.startswith(prefix):
            return "postgresql+psycopg://" + cleaned[len(prefix):]
    return cleaned


def parse_sqlite_bool(
    val: Any,
    *,
    default: bool,
    table: str = "",
    row_id: Any = None,
    column: str = "",
) -> bool:
    """Strictly parse SQLite boolean representations (0/1/True/False/'0'/'1'/None)."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, int) and val in (0, 1):
        return bool(val)
    if isinstance(val, str) and val.strip() in ("0", "1"):
        return val.strip() == "1"
    raise DataValidationError(
        f"Invalid boolean in {table}.{column} (row={row_id!r}): {val!r}"
    )


def parse_sqlite_date(
    val: Any,
    *,
    nullable: bool,
    table: str = "",
    row_id: Any = None,
    column: str = "",
) -> date | None:
    """Parse ISO-8601 YYYY-MM-DD date string from SQLite."""
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if val is None or (isinstance(val, str) and not val.strip()):
        if nullable:
            return None
        raise DataValidationError(
            f"Missing required date in {table}.{column} (row={row_id!r})"
        )
    if not isinstance(val, str):
        raise DataValidationError(
            f"Invalid date type in {table}.{column} (row={row_id!r}): {val!r}"
        )
    try:
        return date.fromisoformat(val.strip())
    except ValueError as exc:
        raise DataValidationError(
            f"Invalid ISO date in {table}.{column} (row={row_id!r}): {val!r}"
        ) from exc


def parse_sqlite_timestamptz(
    val: Any,
    *,
    table: str = "",
    row_id: Any = None,
    column: str = "",
) -> datetime:
    """Parse SQLite timestamp into a UTC-aware datetime."""
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if not isinstance(val, str) or not val.strip():
        raise DataValidationError(
            f"Missing required timestamp in {table}.{column} (row={row_id!r})"
        )
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise DataValidationError(
            f"Invalid timestamp in {table}.{column} (row={row_id!r}): {val!r}"
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_int_range(
    val: Any,
    *,
    bits: int,
    nullable: bool,
    table: str = "",
    row_id: Any = None,
    column: str = "",
) -> int | None:
    """Validate signed 32-bit or 64-bit integer bounds."""
    if val is None:
        if nullable:
            return None
        raise DataValidationError(
            f"Missing required integer in {table}.{column} (row={row_id!r})"
        )
    if isinstance(val, bool) or not isinstance(val, int):
        raise DataValidationError(
            f"Expected integer in {table}.{column} (row={row_id!r}), got {val!r}"
        )
    lo = -(2 ** (bits - 1))
    hi = (2 ** (bits - 1)) - 1
    if not (lo <= val <= hi):
        raise DataValidationError(
            f"Integer {val} out of {bits}-bit range in {table}.{column} (row={row_id!r})"
        )
    return val


def validate_text_no_nul(
    val: Any,
    *,
    nullable: bool,
    table: str = "",
    row_id: Any = None,
    column: str = "",
) -> str | None:
    """Validate text field and reject embedded NUL bytes (disallowed in PostgreSQL)."""
    if val is None:
        if nullable:
            return None
        raise DataValidationError(
            f"Missing required text in {table}.{column} (row={row_id!r})"
        )
    s = str(val)
    if "\x00" in s:
        raise DataValidationError(
            f"Embedded NUL byte in {table}.{column} (row={row_id!r})"
        )
    return s


# ---------------- Data Structures ----------------

@dataclass
class SqliteSnapshot:
    sqlite_path: Path
    user_version: int
    tables: dict[str, list[dict[str, Any]]]
    nullified_orphans: int = 0


@dataclass(frozen=True)
class MigrationSummary:
    counts: dict[str, int]
    digests: dict[str, str]
    tx_monto_sum: int
    tx_valor_cuota_sum: int
    tx_saldo_sum: int
    tx_cuotas_pendientes_sum: int
    tx_by_account_type: dict[str, int]
    tx_null_credit_card_count: int
    tx_income_count: int
    tx_exclude_count: int
    categories_budget_sum: int
    credit_cards_limit_sum: int
    fixed_expenses_by_type: dict[str, int]
    pending_items_by_direction: dict[str, int]
    pending_items_done_count: int
    projection_partner_incomes_sum: int
    monthly_category_budgets_sum: int


@dataclass
class MigrationConfig:
    sqlite_path: Path
    database_url: str | None = None
    user_id: uuid.UUID | None = None
    user_email: str | None = None
    dry_run: bool = False
    replace: bool = False
    preserve_ids: bool = False
    nullify_orphans: bool = False
    batch_size: int = 500
    report_json: Path | None = None


@dataclass
class MigrationReport:
    sqlite_path: str
    user_id: str | None
    user_email: str | None
    dry_run: bool
    committed: bool
    replaced_existing: bool
    preserved_ids: bool
    nullified_orphans: int
    counts: dict[str, int]
    source_summary: MigrationSummary
    target_summary: MigrationSummary | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sqlite_path": self.sqlite_path,
            "user_id": self.user_id,
            "user_email": self.user_email,
            "dry_run": self.dry_run,
            "committed": self.committed,
            "replaced_existing": self.replaced_existing,
            "preserved_ids": self.preserved_ids,
            "nullified_orphans": self.nullified_orphans,
            "counts": self.counts,
            "source_summary": asdict(self.source_summary),
            "target_summary": asdict(self.target_summary) if self.target_summary else None,
            "warnings": self.warnings,
        }


# ---------------- Row Conversion ----------------

def _convert_row(table: str, row: dict[str, Any]) -> dict[str, Any]:
    """Convert and validate a single raw SQLite row into typed Python values."""
    rid = row.get("id", row.get("key", row.get("month")))

    def txt(col: str, *, nullable: bool = False) -> str | None:
        return validate_text_no_nul(row[col], nullable=nullable, table=table, row_id=rid, column=col)

    def i32(col: str, *, nullable: bool = False) -> int | None:
        return validate_int_range(row[col], bits=32, nullable=nullable, table=table, row_id=rid, column=col)

    def i64(col: str, *, nullable: bool = False) -> int | None:
        return validate_int_range(row[col], bits=64, nullable=nullable, table=table, row_id=rid, column=col)

    def b(col: str, *, default: bool) -> bool:
        return parse_sqlite_bool(row[col], default=default, table=table, row_id=rid, column=col)

    def dt_d(col: str, *, nullable: bool) -> date | None:
        return parse_sqlite_date(row[col], nullable=nullable, table=table, row_id=rid, column=col)

    def dt_ts(col: str) -> datetime:
        return parse_sqlite_timestamptz(row[col], table=table, row_id=rid, column=col)

    if table == "categories":
        return {
            "id": i64("id"),
            "name": txt("name"),
            "color": txt("color"),
            "monthly_budget": i64("monthly_budget"),
            "sort_order": i32("sort_order"),
        }
    if table == "subcategories":
        return {
            "id": i64("id"),
            "category_id": i64("category_id"),
            "name": txt("name"),
        }
    if table == "rules":
        return {
            "id": i64("id"),
            "pattern": txt("pattern"),
            "match_type": txt("match_type"),
            "titular_filter": txt("titular_filter"),
            "tx_type": txt("tx_type"),
            "category_id": i64("category_id", nullable=True),
            "subcategory_id": i64("subcategory_id", nullable=True),
            "third_party_name": txt("third_party_name", nullable=True),
            "min_amount": i64("min_amount", nullable=True),
            "max_amount": i64("max_amount", nullable=True),
            "priority": i32("priority"),
            "exclude_from_summary": b("exclude_from_summary", default=False),
            "created_at": dt_ts("created_at"),
        }
    if table == "credit_cards":
        return {
            "id": i64("id"),
            "name": txt("name"),
            "bank": txt("bank"),
            "last4": txt("last4", nullable=True),
            "credit_limit": i64("credit_limit"),
            "billing_day": i32("billing_day", nullable=True),
            "due_day": i32("due_day", nullable=True),
            "color": txt("color"),
            "is_active": b("is_active", default=True),
            "created_at": dt_ts("created_at"),
        }
    if table == "bank_accounts":
        return {
            "id": i64("id"),
            "name": txt("name"),
            "bank": txt("bank"),
            "account_type": txt("account_type"),
            "account_number": txt("account_number", nullable=True),
            "last4": txt("last4", nullable=True),
            "initial_balance": i64("initial_balance"),
            "color": txt("color"),
            "is_active": b("is_active", default=True),
            "created_at": dt_ts("created_at"),
        }
    if table == "uploads":
        return {
            "id": i64("id"),
            "filename": txt("filename"),
            "account_type": txt("account_type"),
            "credit_card_id": i64("credit_card_id", nullable=True),
            "bank_account_id": i64("bank_account_id", nullable=True),
            "statement_date": dt_d("statement_date", nullable=True),
            "next_billing_date": dt_d("next_billing_date", nullable=True),
            "billing_cycle": txt("billing_cycle", nullable=True),
            "card_last4": txt("card_last4", nullable=True),
            "account_number": txt("account_number", nullable=True),
            "saldo_disponible": i64("saldo_disponible", nullable=True),
            "total_rows": i32("total_rows"),
            "inserted_rows": i32("inserted_rows"),
            "updated_rows": i32("updated_rows"),
            "skipped_rows": i32("skipped_rows"),
            "storage_key": txt("storage_key", nullable=True),
            "storage_bucket": txt("storage_bucket", nullable=True),
            "file_size_bytes": i64("file_size_bytes", nullable=True),
            "file_sha256": txt("file_sha256", nullable=True),
            "content_type": txt("content_type", nullable=True),
            "uploaded_at": dt_ts("uploaded_at"),
        }
    if table == "transactions":
        return {
            "id": i64("id"),
            "dedup_key": txt("dedup_key"),
            "occurrence_index": i32("occurrence_index"),
            "account_type": txt("account_type"),
            "purchase_date": dt_d("purchase_date", nullable=False),
            "purchase_month": txt("purchase_month"),
            "billing_cycle": txt("billing_cycle"),
            "description_raw": txt("description_raw"),
            "description_clean": txt("description_clean"),
            "titular_adicional": txt("titular_adicional"),
            "monto": i64("monto"),
            "saldo": i64("saldo", nullable=True),
            "is_income": b("is_income", default=False),
            "cuotas_pendientes": i32("cuotas_pendientes"),
            "valor_cuota": i64("valor_cuota"),
            "tx_type": txt("tx_type"),
            "category_id": i64("category_id", nullable=True),
            "subcategory_id": i64("subcategory_id", nullable=True),
            "third_party_name": txt("third_party_name", nullable=True),
            "notes": txt("notes", nullable=True),
            "exclude_from_summary": b("exclude_from_summary", default=False),
            "categorized_by": txt("categorized_by"),
            "rule_id": i64("rule_id", nullable=True),
            "upload_id": i64("upload_id", nullable=True),
            "credit_card_id": i64("credit_card_id", nullable=True),
            "bank_account_id": i64("bank_account_id", nullable=True),
            "parent_tx_id": i64("parent_tx_id", nullable=True),
            "created_at": dt_ts("created_at"),
            "updated_at": dt_ts("updated_at"),
        }
    if table == "receipts":
        return {
            "id": i64("id"),
            "transaction_id": i64("transaction_id", nullable=True),
            "filename": txt("filename"),
            "content_type": txt("content_type"),
            "file_size_bytes": i64("file_size_bytes"),
            "file_sha256": txt("file_sha256"),
            "storage_key": txt("storage_key"),
            "storage_bucket": txt("storage_bucket"),
            "notes": txt("notes", nullable=True),
            "uploaded_at": dt_ts("uploaded_at"),
        }
    if table == "transaction_reconciliations":
        return {
            "id": i64("id"),
            "source_tx_id": i64("source_tx_id"),
            "target_tx_id": i64("target_tx_id"),
            "kind": txt("kind"),
            "status": txt("status"),
            "confidence": i32("confidence"),
            "match_reason": txt("match_reason", nullable=True),
            "prev_source_tx_type": txt("prev_source_tx_type", nullable=True),
            "prev_target_tx_type": txt("prev_target_tx_type", nullable=True),
            "created_by": txt("created_by"),
            "created_at": dt_ts("created_at"),
            "updated_at": dt_ts("updated_at"),
        }
    if table == "net_worth_snapshots":
        return {
            "id": i64("id"),
            "month": txt("month"),
            "debit_balance": i64("debit_balance"),
            "mercado_pago_balance": i64("mercado_pago_balance"),
            "cash_balance": i64("cash_balance"),
            "fintual_balance": i64("fintual_balance"),
            "liquid_cash": i64("liquid_cash"),
            "third_party_receivable": i64("third_party_receivable"),
            "total_assets": i64("total_assets"),
            "own_installments_debt": i64("own_installments_debt"),
            "third_party_installments_debt": i64("third_party_installments_debt"),
            "cmr_current_1c": i64("cmr_current_1c"),
            "total_liabilities": i64("total_liabilities"),
            "net_worth": i64("net_worth"),
            "monthly_base_burn": i64("monthly_base_burn"),
            "emergency_months": float(row["emergency_months"] or 0.0),
            "source": txt("source"),
            "notes": txt("notes", nullable=True),
            "created_at": dt_ts("created_at"),
            "updated_at": dt_ts("updated_at"),
        }
    if table == "app_settings":
        return {
            "key": txt("key"),
            "value": txt("value"),
        }
    if table == "fixed_expenses":
        return {
            "id": i64("id"),
            "name": txt("name"),
            "amount": i64("amount"),
            "entry_type": txt("entry_type"),
            "is_active": b("is_active", default=True),
            "active_months": txt("active_months", nullable=True),
            "notes": txt("notes", nullable=True),
        }
    if table == "pending_items":
        return {
            "id": i64("id"),
            "month": txt("month"),
            "name": txt("name"),
            "amount": i64("amount"),
            "direction": txt("direction"),
            "is_done": b("is_done", default=False),
            "settled_month": txt("settled_month", nullable=True),
            "origin_month": txt("origin_month", nullable=True),
            "notes": txt("notes", nullable=True),
        }
    if table == "projection_partner_incomes":
        return {
            "month": txt("month"),
            "amount": i64("amount"),
        }
    if table == "monthly_category_budgets":
        return {
            "month": txt("month"),
            "category_id": i64("category_id"),
            "budget": i64("budget"),
            "updated_at": dt_ts("updated_at"),
        }
    raise SchemaValidationError(f"Unknown table: {table}")


# ---------------- SQLite Extraction & Validation ----------------

def _open_sqlite_readonly(sqlite_path: Path) -> sqlite3.Connection:
    resolved = sqlite_path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise SchemaValidationError(f"Source SQLite file not found: {sqlite_path}")
    uri = f"file:{quote(str(resolved))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _validate_sqlite_schema(conn: sqlite3.Connection) -> int:
    existing_tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    missing_tables = [t for t in TABLES if t not in existing_tables]
    if missing_tables:
        raise SchemaValidationError(
            "Source SQLite schema is outdated (missing tables: "
            f"{', '.join(missing_tables)}); run 'python -m app.migrations' on a copy first."
        )

    for table in TABLES:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        missing_cols = [c for c in EXPECTED_SQLITE_COLUMNS[table] if c not in cols]
        if missing_cols:
            raise SchemaValidationError(
                f"Source SQLite schema is outdated ({table} missing columns: "
                f"{', '.join(missing_cols)}); run 'python -m app.migrations' on a copy first."
            )

    user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    if user_version < CURRENT_SCHEMA_VERSION:
        logger.warning(
            "Source SQLite PRAGMA user_version=%s < %s, but all required tables/columns exist.",
            user_version,
            CURRENT_SCHEMA_VERSION,
        )
    return int(user_version)


def _validate_and_fix_fks(
    tables: dict[str, list[dict[str, Any]]],
    *,
    nullify_orphans: bool,
) -> int:
    """Verify FK integrity across extracted rows. Hard FKs always fail fast."""
    id_sets: dict[str, set[int]] = {
        t: {r["id"] for r in tables[t]}
        for t in ("categories", "subcategories", "rules", "credit_cards", "bank_accounts", "uploads", "transactions")
    }

    # Hard NOT NULL FKs
    for row in tables["subcategories"]:
        if row["category_id"] not in id_sets["categories"]:
            raise ForeignKeyIntegrityError(
                f"Dangling hard FK in subcategories.category_id={row['category_id']} (row={row['id']})"
            )
    for row in tables["transaction_reconciliations"]:
        if row["source_tx_id"] not in id_sets["transactions"]:
            raise ForeignKeyIntegrityError(
                f"Dangling hard FK in transaction_reconciliations.source_tx_id={row['source_tx_id']} (row={row['id']})"
            )
        if row["target_tx_id"] not in id_sets["transactions"]:
            raise ForeignKeyIntegrityError(
                f"Dangling hard FK in transaction_reconciliations.target_tx_id={row['target_tx_id']} (row={row['id']})"
            )
    for row in tables["monthly_category_budgets"]:
        if row["category_id"] not in id_sets["categories"]:
            raise ForeignKeyIntegrityError(
                f"Dangling hard FK in monthly_category_budgets.category_id={row['category_id']} "
                f"(month={row['month']})"
            )

    # Nullable FKs
    nullable_fk_specs: list[tuple[str, str, str]] = [
        ("rules", "category_id", "categories"),
        ("rules", "subcategory_id", "subcategories"),
        ("uploads", "credit_card_id", "credit_cards"),
        ("uploads", "bank_account_id", "bank_accounts"),
        ("transactions", "category_id", "categories"),
        ("transactions", "subcategory_id", "subcategories"),
        ("transactions", "rule_id", "rules"),
        ("transactions", "upload_id", "uploads"),
        ("transactions", "credit_card_id", "credit_cards"),
        ("transactions", "bank_account_id", "bank_accounts"),
        ("transactions", "parent_tx_id", "transactions"),
        ("receipts", "transaction_id", "transactions"),
    ]
    nullified = 0
    for table, fk_col, parent_table in nullable_fk_specs:
        valid_ids = id_sets[parent_table]
        for row in tables.get(table, ()):
            val = row.get(fk_col)
            is_self_ref = table == "transactions" and fk_col == "parent_tx_id" and val == row["id"]
            if val is not None and (val not in valid_ids or is_self_ref):
                reason = "Self-referencing" if is_self_ref else "Dangling"
                if not nullify_orphans:
                    raise ForeignKeyIntegrityError(
                        f"{reason} FK in {table}.{fk_col}={val} (row={row['id']}). "
                        "Pass --nullify-orphans to coerce dangling nullable FKs to NULL."
                    )
                logger.warning(
                    "Nullifying %s FK %s.%s=%s on row %s",
                    reason.lower(),
                    table,
                    fk_col,
                    val,
                    row["id"],
                )
                row[fk_col] = None
                nullified += 1
    return nullified


def extract_sqlite_snapshot(
    sqlite_path: Path,
    *,
    nullify_orphans: bool = False,
) -> SqliteSnapshot:
    """Open SQLite strictly read-only, validate schema/types/FKs, and return snapshot."""
    conn = _open_sqlite_readonly(sqlite_path)
    try:
        user_version = _validate_sqlite_schema(conn)
        tables: dict[str, list[dict[str, Any]]] = {}
        for table in TABLES:
            cols = EXPECTED_SQLITE_COLUMNS[table]
            order_by = _CANONICAL_ORDER_BY[table]
            sql = f"SELECT {', '.join(cols)} FROM {table} ORDER BY {order_by}"
            raw_rows = conn.execute(sql).fetchall()
            tables[table] = [_convert_row(table, dict(r)) for r in raw_rows]
    finally:
        conn.close()

    nullified = _validate_and_fix_fks(tables, nullify_orphans=nullify_orphans)
    return SqliteSnapshot(
        sqlite_path=sqlite_path,
        user_version=user_version,
        tables=tables,
        nullified_orphans=nullified,
    )


# ---------------- Canonical Summary & SHA-256 Digests ----------------

def _fmt_date(val: date | None) -> str | None:
    return val.isoformat() if val is not None else None


def _fmt_ts(val: datetime) -> str:
    return val.astimezone(timezone.utc).isoformat()


def _sha256_canonical_rows(rows: list[dict[str, Any]]) -> str:
    lines = sorted(
        json.dumps(r, sort_keys=True, ensure_ascii=False)
        for r in rows
    )
    payload = "\n".join(lines).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _compute_summary_from_tables(tables: dict[str, list[dict[str, Any]]]) -> MigrationSummary:
    cat_name_by_id = {r["id"]: r["name"] for r in tables["categories"]}
    sub_key_by_id = {
        r["id"]: (cat_name_by_id[r["category_id"]], r["name"])
        for r in tables["subcategories"]
    }
    card_name_by_id = {r["id"]: r["name"] for r in tables["credit_cards"]}
    bank_account_name_by_id = {r["id"]: r["name"] for r in tables["bank_accounts"]}
    tx_dedup_by_id = {r["id"]: r["dedup_key"] for r in tables["transactions"]}
    rule_canon_by_id = {
        r["id"]: {
            "pattern": r["pattern"],
            "match_type": r["match_type"],
            "titular_filter": r["titular_filter"],
            "tx_type": r["tx_type"],
            "category": cat_name_by_id.get(r["category_id"]) if r["category_id"] is not None else None,
            "subcategory": list(sub_key_by_id[r["subcategory_id"]]) if r["subcategory_id"] is not None else None,
            "third_party_name": r["third_party_name"],
            "min_amount": r["min_amount"],
            "max_amount": r["max_amount"],
            "priority": r["priority"],
            "exclude_from_summary": r["exclude_from_summary"],
            "created_at": _fmt_ts(r["created_at"]),
        }
        for r in tables["rules"]
    }
    upload_canon_by_id = {
        r["id"]: {
            "filename": r["filename"],
            "account_type": r["account_type"],
            "credit_card": card_name_by_id.get(r["credit_card_id"]) if r["credit_card_id"] is not None else None,
            "bank_account": bank_account_name_by_id.get(r["bank_account_id"]) if r["bank_account_id"] is not None else None,
            "statement_date": _fmt_date(r["statement_date"]),
            "next_billing_date": _fmt_date(r["next_billing_date"]),
            "billing_cycle": r["billing_cycle"],
            "card_last4": r["card_last4"],
            "account_number": r["account_number"],
            "saldo_disponible": r["saldo_disponible"],
            "total_rows": r["total_rows"],
            "inserted_rows": r["inserted_rows"],
            "updated_rows": r["updated_rows"],
            "skipped_rows": r["skipped_rows"],
            "storage_key": r["storage_key"],
            "storage_bucket": r["storage_bucket"],
            "file_size_bytes": r["file_size_bytes"],
            "file_sha256": r["file_sha256"],
            "content_type": r["content_type"],
            "uploaded_at": _fmt_ts(r["uploaded_at"]),
        }
        for r in tables["uploads"]
    }

    canonical_rows: dict[str, list[dict[str, Any]]] = {
        "categories": [
            {
                "name": r["name"],
                "color": r["color"],
                "monthly_budget": r["monthly_budget"],
                "sort_order": r["sort_order"],
            }
            for r in tables["categories"]
        ],
        "subcategories": [
            {
                "category": cat_name_by_id[r["category_id"]],
                "name": r["name"],
            }
            for r in tables["subcategories"]
        ],
        "rules": list(rule_canon_by_id.values()),
        "credit_cards": [
            {
                "name": r["name"],
                "bank": r["bank"],
                "last4": r["last4"],
                "credit_limit": r["credit_limit"],
                "billing_day": r["billing_day"],
                "due_day": r["due_day"],
                "color": r["color"],
                "is_active": r["is_active"],
                "created_at": _fmt_ts(r["created_at"]),
            }
            for r in tables["credit_cards"]
        ],
        "bank_accounts": [
            {
                "name": r["name"],
                "bank": r["bank"],
                "account_type": r["account_type"],
                "account_number": r["account_number"],
                "last4": r["last4"],
                "initial_balance": r["initial_balance"],
                "color": r["color"],
                "is_active": r["is_active"],
                "created_at": _fmt_ts(r["created_at"]),
            }
            for r in tables["bank_accounts"]
        ],
        "uploads": list(upload_canon_by_id.values()),
        "transactions": [
            {
                "dedup_key": r["dedup_key"],
                "occurrence_index": r["occurrence_index"],
                "account_type": r["account_type"],
                "purchase_date": _fmt_date(r["purchase_date"]),
                "purchase_month": r["purchase_month"],
                "billing_cycle": r["billing_cycle"],
                "description_raw": r["description_raw"],
                "description_clean": r["description_clean"],
                "titular_adicional": r["titular_adicional"],
                "monto": r["monto"],
                "saldo": r["saldo"],
                "is_income": r["is_income"],
                "cuotas_pendientes": r["cuotas_pendientes"],
                "valor_cuota": r["valor_cuota"],
                "tx_type": r["tx_type"],
                "category": cat_name_by_id.get(r["category_id"]) if r["category_id"] is not None else None,
                "subcategory": list(sub_key_by_id[r["subcategory_id"]]) if r["subcategory_id"] is not None else None,
                "third_party_name": r["third_party_name"],
                "notes": r["notes"],
                "exclude_from_summary": r["exclude_from_summary"],
                "categorized_by": r["categorized_by"],
                "rule": rule_canon_by_id.get(r["rule_id"]) if r["rule_id"] is not None else None,
                "upload": upload_canon_by_id.get(r["upload_id"]) if r["upload_id"] is not None else None,
                "credit_card": card_name_by_id.get(r["credit_card_id"]) if r["credit_card_id"] is not None else None,
                "bank_account": bank_account_name_by_id.get(r["bank_account_id"]) if r["bank_account_id"] is not None else None,
                "parent_dedup_key": tx_dedup_by_id.get(r["parent_tx_id"]) if r["parent_tx_id"] is not None else None,
                "created_at": _fmt_ts(r["created_at"]),
                "updated_at": _fmt_ts(r["updated_at"]),
            }
            for r in tables["transactions"]
        ],
        "receipts": [
            {
                "transaction_dedup_key": (
                    tx_dedup_by_id.get(r["transaction_id"]) if r["transaction_id"] is not None else None
                ),
                "filename": r["filename"],
                "content_type": r["content_type"],
                "file_size_bytes": r["file_size_bytes"],
                "file_sha256": r["file_sha256"],
                "storage_key": r["storage_key"],
                "storage_bucket": r["storage_bucket"],
                "notes": r["notes"],
                "uploaded_at": _fmt_ts(r["uploaded_at"]),
            }
            for r in tables.get("receipts", ())
        ],
        "app_settings": [
            {"key": r["key"], "value": r["value"]}
            for r in tables["app_settings"]
        ],
        "fixed_expenses": [
            {
                "name": r["name"],
                "amount": r["amount"],
                "entry_type": r["entry_type"],
                "is_active": r["is_active"],
                "active_months": r["active_months"],
                "notes": r["notes"],
            }
            for r in tables["fixed_expenses"]
        ],
        "pending_items": [
            {
                "month": r["month"],
                "name": r["name"],
                "amount": r["amount"],
                "direction": r["direction"],
                "is_done": r["is_done"],
                "settled_month": r["settled_month"],
                "origin_month": r["origin_month"],
                "notes": r["notes"],
            }
            for r in tables["pending_items"]
        ],
        "projection_partner_incomes": [
            {"month": r["month"], "amount": r["amount"]}
            for r in tables["projection_partner_incomes"]
        ],
        "monthly_category_budgets": [
            {
                "month": r["month"],
                "category": cat_name_by_id[r["category_id"]],
                "budget": r["budget"],
                "updated_at": _fmt_ts(r["updated_at"]),
            }
            for r in tables["monthly_category_budgets"]
        ],
        "transaction_reconciliations": [
            {
                "source_dedup_key": tx_dedup_by_id.get(r["source_tx_id"]),
                "target_dedup_key": tx_dedup_by_id.get(r["target_tx_id"]),
                "kind": r["kind"],
                "status": r["status"],
                "confidence": r["confidence"],
                "match_reason": r["match_reason"],
                "prev_source_tx_type": r["prev_source_tx_type"],
                "prev_target_tx_type": r["prev_target_tx_type"],
                "created_by": r["created_by"],
                "created_at": _fmt_ts(r["created_at"]),
                "updated_at": _fmt_ts(r["updated_at"]),
            }
            for r in tables["transaction_reconciliations"]
        ],
        "net_worth_snapshots": [
            {
                "month": r["month"],
                "debit_balance": r["debit_balance"],
                "mercado_pago_balance": r["mercado_pago_balance"],
                "cash_balance": r["cash_balance"],
                "fintual_balance": r["fintual_balance"],
                "liquid_cash": r["liquid_cash"],
                "third_party_receivable": r["third_party_receivable"],
                "total_assets": r["total_assets"],
                "own_installments_debt": r["own_installments_debt"],
                "third_party_installments_debt": r["third_party_installments_debt"],
                "cmr_current_1c": r["cmr_current_1c"],
                "total_liabilities": r["total_liabilities"],
                "net_worth": r["net_worth"],
                "monthly_base_burn": r["monthly_base_burn"],
                "emergency_months": round(float(r["emergency_months"] or 0.0), 4),
                "source": r["source"],
                "notes": r["notes"],
                "created_at": _fmt_ts(r["created_at"]),
                "updated_at": _fmt_ts(r["updated_at"]),
            }
            for r in tables["net_worth_snapshots"]
        ],
    }

    counts = {t: len(tables.get(t, ())) for t in TABLES}
    digests = {t: _sha256_canonical_rows(canonical_rows[t]) for t in TABLES}

    txs = tables["transactions"]
    tx_by_account_type: dict[str, int] = {}
    for r in txs:
        key = f"{r['account_type']}:{r['tx_type']}"
        tx_by_account_type[key] = tx_by_account_type.get(key, 0) + 1

    fixed_by_type: dict[str, int] = {}
    for r in tables["fixed_expenses"]:
        et = r["entry_type"]
        fixed_by_type[et] = fixed_by_type.get(et, 0) + r["amount"]

    pending_by_dir: dict[str, int] = {}
    for r in tables["pending_items"]:
        d = r["direction"]
        pending_by_dir[d] = pending_by_dir.get(d, 0) + r["amount"]

    return MigrationSummary(
        counts=counts,
        digests=digests,
        tx_monto_sum=sum(r["monto"] for r in txs),
        tx_valor_cuota_sum=sum(r["valor_cuota"] for r in txs),
        tx_saldo_sum=sum(r["saldo"] or 0 for r in txs),
        tx_cuotas_pendientes_sum=sum(r["cuotas_pendientes"] for r in txs),
        tx_by_account_type=dict(sorted(tx_by_account_type.items())),
        tx_null_credit_card_count=sum(1 for r in txs if r["credit_card_id"] is None),
        tx_income_count=sum(1 for r in txs if r["is_income"]),
        tx_exclude_count=sum(1 for r in txs if r["exclude_from_summary"]),
        categories_budget_sum=sum(r["monthly_budget"] for r in tables["categories"]),
        credit_cards_limit_sum=sum(r["credit_limit"] for r in tables["credit_cards"]),
        fixed_expenses_by_type=dict(sorted(fixed_by_type.items())),
        pending_items_by_direction=dict(sorted(pending_by_dir.items())),
        pending_items_done_count=sum(1 for r in tables["pending_items"] if r["is_done"]),
        projection_partner_incomes_sum=sum(r["amount"] for r in tables["projection_partner_incomes"]),
        monthly_category_budgets_sum=sum(r["budget"] for r in tables["monthly_category_budgets"]),
    )


def compute_snapshot_summary(snapshot: SqliteSnapshot) -> MigrationSummary:
    """Compute counts, financial aggregates, and ID-independent SHA-256 digests."""
    return _compute_summary_from_tables(snapshot.tables)


def _pg_column_exists(conn: Any, table: str, column: str) -> bool:
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        ).first()
    )


def _pg_table_exists(conn: Any, table: str) -> bool:
    return bool(conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"}).scalar_one())


def compute_pg_summary(conn: Any, user_id: uuid.UUID) -> MigrationSummary:
    """Read back all tenant tables from PostgreSQL under RLS and compute summary."""
    tables: dict[str, list[dict[str, Any]]] = {}
    has_parent_tx_id = _pg_column_exists(conn, "transactions", "parent_tx_id")
    has_upload_r2 = _pg_column_exists(conn, "uploads", "storage_key")
    has_upload_bank_account_id = _pg_column_exists(conn, "uploads", "bank_account_id")
    has_tx_bank_account_id = _pg_column_exists(conn, "transactions", "bank_account_id")
    has_pending_origin_month = _pg_column_exists(conn, "pending_items", "origin_month")
    for table in TABLES:
        if table in _OPTIONAL_PG_TABLES and not _pg_table_exists(conn, table):
            tables[table] = []
            continue
        tbl = TABLE_MAP[table]
        col_names = [
            c for c in EXPECTED_SQLITE_COLUMNS[table]
            if not (table == "transactions" and c == "parent_tx_id" and not has_parent_tx_id)
            and not (table == "transactions" and c == "bank_account_id" and not has_tx_bank_account_id)
            and not (table == "uploads" and c in _R2_UPLOAD_COLS and not has_upload_r2)
            and not (table == "uploads" and c == "bank_account_id" and not has_upload_bank_account_id)
            and not (table == "pending_items" and c == "origin_month" and not has_pending_origin_month)
        ]
        cols = [tbl.c[c] for c in col_names]
        order_cols = (
            [tbl.c.id.asc()]
            if table in ID_TABLES
            else [tbl.c[c.split()[0]].asc() for c in _CANONICAL_ORDER_BY[table].split(", ")]
        )
        stmt = select(*cols).where(tbl.c.user_id == user_id).order_by(*order_cols)
        rows = conn.execute(stmt).mappings().all()
        null_backfill: dict[str, Any] = {}
        if table == "transactions":
            if not has_parent_tx_id:
                null_backfill["parent_tx_id"] = None
            if not has_tx_bank_account_id:
                null_backfill["bank_account_id"] = None
        elif table == "uploads":
            if not has_upload_r2:
                null_backfill.update({c: None for c in _R2_UPLOAD_COLS})
            if not has_upload_bank_account_id:
                null_backfill["bank_account_id"] = None
        elif table == "pending_items":
            if not has_pending_origin_month:
                null_backfill["origin_month"] = None
        if null_backfill:
            tables[table] = [{**dict(r), **null_backfill} for r in rows]
        else:
            tables[table] = [dict(r) for r in rows]
    return _compute_summary_from_tables(tables)


# ---------------- PostgreSQL Execution Helpers ----------------

def _resolve_applied_alembic_ancestors(
    revs: set[str],
    alembic_dir: Path | None = None,
) -> set[str]:
    from alembic.script import ScriptDirectory
    from alembic.script.revision import RevisionError
    from alembic.util.exc import CommandError

    script = ScriptDirectory(str(alembic_dir or _ALEMBIC_DIR))
    applied_ancestors: set[str] = set()
    for rev in revs:
        try:
            for script_rev in script.iterate_revisions(rev, "base"):
                applied_ancestors.add(script_rev.revision)
        except (CommandError, RevisionError) as exc:
            raise SchemaValidationError(
                f"Target PostgreSQL has unrecognized Alembic revision {rev!r}: {exc}"
            ) from exc
    return applied_ancestors


def _check_pg_schema(conn: Any) -> None:
    alembic_exists = conn.execute(
        text("SELECT to_regclass('public.alembic_version') IS NOT NULL")
    ).scalar_one()
    if not alembic_exists:
        raise SchemaValidationError(
            "Target PostgreSQL has no Alembic metadata; run 'alembic upgrade head' first."
        )
    revs = {
        r[0]
        for r in conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    }
    if not revs:
        raise SchemaValidationError(
            "Target PostgreSQL has no applied Alembic revision; run 'alembic upgrade head' first."
        )
    applied_ancestors = _resolve_applied_alembic_ancestors(revs)
    if MIN_ALEMBIC_REVISION not in applied_ancestors:
        raise SchemaValidationError(
            f"Target PostgreSQL Alembic revision(s) {sorted(revs)!r} do not include "
            f"required revision {MIN_ALEMBIC_REVISION!r} in their history; "
            "run 'alembic upgrade head' first."
        )


def _resolve_or_provision_user(
    conn: Any,
    *,
    user_id: uuid.UUID | None,
    user_email: str | None,
    dry_run: bool,
) -> tuple[uuid.UUID, str | None]:
    norm_email = user_email.strip().lower() if user_email else None

    if user_id is not None:
        row = conn.execute(
            select(users_tbl.c.id, users_tbl.c.email).where(users_tbl.c.id == user_id)
        ).one_or_none()
        if row is not None:
            existing_email = row.email.strip().lower()
            if norm_email and existing_email != norm_email:
                raise MigrationError(
                    f"User {user_id} already exists with email {row.email!r}, "
                    f"which does not match --user-email {user_email!r}."
                )
            return user_id, row.email
        if not norm_email:
            raise MigrationError(
                f"User {user_id} does not exist in PostgreSQL; --user-email is required to provision it."
            )
        if not dry_run:
            conn.execute(insert(users_tbl).values(id=user_id, email=norm_email))
        return user_id, norm_email

    if not norm_email:
        raise MigrationError("Either --user-id or --user-email must be provided.")

    row = conn.execute(
        select(users_tbl.c.id, users_tbl.c.email).where(
            text("LOWER(email) = :email")
        ),
        {"email": norm_email},
    ).one_or_none()
    if row is not None:
        return row.id, row.email

    derived_id = derive_user_uuid(norm_email)
    if not dry_run:
        conn.execute(insert(users_tbl).values(id=derived_id, email=norm_email))
    return derived_id, norm_email


def _check_existing_tenant_rows(conn: Any, user_id: uuid.UUID) -> dict[str, int]:
    existing: dict[str, int] = {}
    for table in TABLES:
        if table in _OPTIONAL_PG_TABLES and not _pg_table_exists(conn, table):
            continue
        tbl = TABLE_MAP[table]
        cnt = conn.execute(
            text(f"SELECT COUNT(*) FROM {table} WHERE user_id = :uid"),
            {"uid": user_id},
        ).scalar_one()
        if cnt > 0:
            existing[table] = int(cnt)
    return existing


def _insert_batches(
    conn: Any,
    tbl: Table,
    rows: list[dict[str, Any]],
    *,
    batch_size: int,
    returning_id: bool,
) -> list[int]:
    if not rows:
        return []
    returned_ids: list[int] = []
    for i in range(0, len(rows), batch_size):
        chunk = rows[i : i + batch_size]
        if returning_id:
            res = conn.execute(insert(tbl).returning(tbl.c.id), chunk)
            returned_ids.extend(int(r[0]) for r in res.fetchall())
        else:
            conn.execute(insert(tbl), chunk)
    return returned_ids


def _remap_row(
    table: str,
    row: dict[str, Any],
    user_id: uuid.UUID,
    id_map: dict[str, dict[int, int]],
    *,
    preserve_ids: bool,
) -> dict[str, Any]:
    payload = {k: v for k, v in row.items() if (preserve_ids or k != "id")}
    payload["user_id"] = user_id

    if table == "subcategories":
        payload["category_id"] = id_map["categories"][row["category_id"]]
    elif table == "rules":
        if row["category_id"] is not None:
            payload["category_id"] = id_map["categories"][row["category_id"]]
        if row["subcategory_id"] is not None:
            payload["subcategory_id"] = id_map["subcategories"][row["subcategory_id"]]
    elif table == "uploads":
        if row["credit_card_id"] is not None:
            payload["credit_card_id"] = id_map["credit_cards"][row["credit_card_id"]]
        if row["bank_account_id"] is not None:
            payload["bank_account_id"] = id_map["bank_accounts"][row["bank_account_id"]]
    elif table == "transactions":
        if row["category_id"] is not None:
            payload["category_id"] = id_map["categories"][row["category_id"]]
        if row["subcategory_id"] is not None:
            payload["subcategory_id"] = id_map["subcategories"][row["subcategory_id"]]
        if row["rule_id"] is not None:
            payload["rule_id"] = id_map["rules"][row["rule_id"]]
        if row["upload_id"] is not None:
            payload["upload_id"] = id_map["uploads"][row["upload_id"]]
        if row["credit_card_id"] is not None:
            payload["credit_card_id"] = id_map["credit_cards"][row["credit_card_id"]]
        if row["bank_account_id"] is not None:
            payload["bank_account_id"] = id_map["bank_accounts"][row["bank_account_id"]]
    elif table == "receipts":
        if row["transaction_id"] is not None:
            payload["transaction_id"] = id_map["transactions"][row["transaction_id"]]
    elif table == "monthly_category_budgets":
        payload["category_id"] = id_map["categories"][row["category_id"]]
    elif table == "transaction_reconciliations":
        payload["source_tx_id"] = id_map["transactions"][row["source_tx_id"]]
        payload["target_tx_id"] = id_map["transactions"][row["target_tx_id"]]

    return payload


def _sync_sequences(conn: Any) -> None:
    for table in ID_TABLES:
        if table in _OPTIONAL_PG_TABLES and not _pg_table_exists(conn, table):
            continue
        seq_name = conn.execute(
            text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": table}
        ).scalar_one()
        max_id = conn.execute(
            text(f"SELECT COALESCE(MAX(id), 0) FROM {table}")
        ).scalar_one()
        if max_id > 0:
            last_val, is_called = conn.execute(
                text(f"SELECT last_value, is_called FROM {seq_name}")
            ).one()
            target = max(int(max_id), int(last_val) if is_called else 0)
            conn.execute(
                text("SELECT setval(:seq, :val, true)"),
                {"seq": seq_name, "val": target},
            )


def _assert_parity(source: MigrationSummary, target: MigrationSummary) -> None:
    mismatches: list[str] = []
    for t in TABLES:
        if source.counts[t] != target.counts[t]:
            mismatches.append(f"{t}.count: {source.counts[t]} != {target.counts[t]}")
        if source.digests[t] != target.digests[t]:
            mismatches.append(f"{t}.digest: {source.digests[t]} != {target.digests[t]}")

    scalar_fields = (
        "tx_monto_sum",
        "tx_valor_cuota_sum",
        "tx_saldo_sum",
        "tx_cuotas_pendientes_sum",
        "tx_by_account_type",
        "tx_null_credit_card_count",
        "tx_income_count",
        "tx_exclude_count",
        "categories_budget_sum",
        "credit_cards_limit_sum",
        "fixed_expenses_by_type",
        "pending_items_by_direction",
        "pending_items_done_count",
        "projection_partner_incomes_sum",
        "monthly_category_budgets_sum",
    )
    for f_name in scalar_fields:
        sv = getattr(source, f_name)
        tv = getattr(target, f_name)
        if sv != tv:
            mismatches.append(f"{f_name}: {sv!r} != {tv!r}")

    if mismatches:
        raise MigrationVerificationError(
            "Pre-commit parity verification failed:\n  - " + "\n  - ".join(mismatches)
        )


# ---------------- Main Orchestrator ----------------

def migrate_sqlite_to_pg(config: MigrationConfig) -> MigrationReport:
    """Execute deterministic, atomic SQLite -> PostgreSQL migration."""
    if config.batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    snapshot = extract_sqlite_snapshot(
        config.sqlite_path,
        nullify_orphans=config.nullify_orphans,
    )
    source_summary = compute_snapshot_summary(snapshot)

    warnings: list[str] = []
    if snapshot.user_version < CURRENT_SCHEMA_VERSION:
        warnings.append(
            f"Source SQLite user_version={snapshot.user_version} < {CURRENT_SCHEMA_VERSION}"
        )
    if snapshot.nullified_orphans:
        warnings.append(
            f"Nullified {snapshot.nullified_orphans} dangling nullable FK reference(s)"
        )

    # Offline dry-run when no database_url is provided
    if config.dry_run and not config.database_url:
        uid = config.user_id or (derive_user_uuid(config.user_email) if config.user_email else None)
        norm_email = config.user_email.strip().lower() if config.user_email else None
        return MigrationReport(
            sqlite_path=str(config.sqlite_path),
            user_id=str(uid) if uid else None,
            user_email=norm_email,
            dry_run=True,
            committed=False,
            replaced_existing=False,
            preserved_ids=config.preserve_ids,
            nullified_orphans=snapshot.nullified_orphans,
            counts=source_summary.counts,
            source_summary=source_summary,
            target_summary=None,
            warnings=warnings,
        )

    if not config.database_url:
        raise MigrationError("--database-url (or DATABASE_URL env) is required unless --dry-run is used.")

    engine = create_engine(normalize_database_url(config.database_url), poolclass=NullPool)
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                _check_pg_schema(conn)
                target_user_id, resolved_email = _resolve_or_provision_user(
                    conn,
                    user_id=config.user_id,
                    user_email=config.user_email,
                    dry_run=config.dry_run,
                )

                conn.execute(
                    text("SELECT set_config('app.current_user_id', :uid, true)"),
                    {"uid": str(target_user_id)},
                )

                existing = _check_existing_tenant_rows(conn, target_user_id)
                if existing and not config.replace:
                    raise TenantNotEmptyError(
                        f"Target tenant {target_user_id} already has rows in {sorted(existing.keys())}. "
                        "Pass --replace to atomically replace this tenant's data."
                    )

                if config.dry_run:
                    tx.rollback()
                    return MigrationReport(
                        sqlite_path=str(config.sqlite_path),
                        user_id=str(target_user_id),
                        user_email=resolved_email,
                        dry_run=True,
                        committed=False,
                        replaced_existing=bool(existing),
                        preserved_ids=config.preserve_ids,
                        nullified_orphans=snapshot.nullified_orphans,
                        counts=source_summary.counts,
                        source_summary=source_summary,
                        target_summary=None,
                        warnings=warnings,
                    )

                replaced = False
                if existing and config.replace:
                    for table in reversed(TABLES):
                        if table in _OPTIONAL_PG_TABLES and not _pg_table_exists(conn, table):
                            continue
                        tbl = TABLE_MAP[table]
                        conn.execute(delete(tbl).where(tbl.c.user_id == target_user_id))
                    replaced = True

                has_parent_tx_id = _pg_column_exists(conn, "transactions", "parent_tx_id")
                has_upload_r2 = _pg_column_exists(conn, "uploads", "storage_key")
                has_upload_bank_account_id = _pg_column_exists(conn, "uploads", "bank_account_id")
                has_tx_bank_account_id = _pg_column_exists(conn, "transactions", "bank_account_id")
                has_pending_origin_month = _pg_column_exists(conn, "pending_items", "origin_month")
                id_map: dict[str, dict[int, int]] = {t: {} for t in ID_TABLES}
                for table in TABLES:
                    tbl = TABLE_MAP[table]
                    src_rows = snapshot.tables[table]
                    if table in _OPTIONAL_PG_TABLES and not _pg_table_exists(conn, table):
                        if src_rows:
                            raise SchemaValidationError(
                                f"PostgreSQL schema missing table '{table}'; run 'alembic upgrade head'."
                            )
                        continue
                    payloads = [
                        _remap_row(
                            table,
                            r,
                            target_user_id,
                            id_map,
                            preserve_ids=config.preserve_ids,
                        )
                        for r in src_rows
                    ]
                    if table == "uploads":
                        if not has_upload_r2:
                            if any(p.get(col) is not None for p in payloads for col in _R2_UPLOAD_COLS):
                                raise SchemaValidationError(
                                    "PostgreSQL schema missing R2 columns on 'uploads'; run 'alembic upgrade head'."
                                )
                            for p in payloads:
                                for col in _R2_UPLOAD_COLS:
                                    p.pop(col, None)
                        if not has_upload_bank_account_id:
                            if any(p.get("bank_account_id") is not None for p in payloads):
                                raise SchemaValidationError(
                                    "PostgreSQL schema missing column 'uploads.bank_account_id'; run 'alembic upgrade head'."
                                )
                            for p in payloads:
                                p.pop("bank_account_id", None)
                    if table == "pending_items" and not has_pending_origin_month:
                        if any(p.get("origin_month") is not None for p in payloads):
                            raise SchemaValidationError(
                                "PostgreSQL schema missing column 'pending_items.origin_month'; run 'alembic upgrade head'."
                            )
                        for p in payloads:
                            p.pop("origin_month", None)
                    if table == "transactions":
                        if not has_tx_bank_account_id:
                            if any(p.get("bank_account_id") is not None for p in payloads):
                                raise SchemaValidationError(
                                    "PostgreSQL schema missing column 'transactions.bank_account_id'; run 'alembic upgrade head'."
                                )
                            for p in payloads:
                                p.pop("bank_account_id", None)
                        if not has_parent_tx_id:
                            if any(p.get("parent_tx_id") is not None for p in payloads):
                                raise SchemaValidationError(
                                    "PostgreSQL schema missing column 'transactions.parent_tx_id'; run 'alembic upgrade head'."
                                )
                            for p in payloads:
                                p.pop("parent_tx_id", None)
                        else:
                            # Pass 1: insert with parent_tx_id=None so all PG transaction IDs exist in id_map
                            for p in payloads:
                                p["parent_tx_id"] = None
                    if table in ID_TABLES and not config.preserve_ids:
                        pg_ids = _insert_batches(
                            conn, tbl, payloads, batch_size=config.batch_size, returning_id=True
                        )
                        for src_r, pg_id in zip(src_rows, pg_ids):
                            id_map[table][src_r["id"]] = pg_id
                    else:
                        _insert_batches(
                            conn, tbl, payloads, batch_size=config.batch_size, returning_id=False
                        )
                        if table in ID_TABLES:
                            for src_r in src_rows:
                                id_map[table][src_r["id"]] = src_r["id"]

                    if table == "transactions" and has_parent_tx_id:
                        # Pass 2: remap and update parent_tx_id using populated id_map["transactions"]
                        for src_r in src_rows:
                            if src_r["parent_tx_id"] is not None:
                                new_id = id_map["transactions"][src_r["id"]]
                                new_parent_id = id_map["transactions"][src_r["parent_tx_id"]]
                                conn.execute(
                                    update(tbl)
                                    .where(tbl.c.id == new_id, tbl.c.user_id == target_user_id)
                                    .values(parent_tx_id=new_parent_id)
                                )

                if config.preserve_ids:
                    _sync_sequences(conn)

                target_summary = compute_pg_summary(conn, target_user_id)
                _assert_parity(source_summary, target_summary)
                tx.commit()

                return MigrationReport(
                    sqlite_path=str(config.sqlite_path),
                    user_id=str(target_user_id),
                    user_email=resolved_email,
                    dry_run=False,
                    committed=True,
                    replaced_existing=replaced,
                    preserved_ids=config.preserve_ids,
                    nullified_orphans=snapshot.nullified_orphans,
                    counts=source_summary.counts,
                    source_summary=source_summary,
                    target_summary=target_summary,
                    warnings=warnings,
                )
            except Exception:
                tx.rollback()
                raise
    finally:
        engine.dispose()


# ---------------- CLI ----------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.migrate_sqlite_to_pg",
        description="Deterministic, atomic SQLite -> PostgreSQL migration tool.",
    )
    parser.add_argument(
        "--sqlite-path",
        type=Path,
        default=Path("data/gastos.db"),
        help="Path to source SQLite database (default: data/gastos.db)",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Target PostgreSQL URL (defaults to DATABASE_URL env var)",
    )
    parser.add_argument(
        "--user-id",
        default=None,
        help="Target tenant UUID (optional if --user-email is provided)",
    )
    parser.add_argument(
        "--user-email",
        default=None,
        help="Target tenant email (used to resolve or deterministically derive user UUID)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate source SQLite (and target PG if URL given) without committing",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Atomically delete and replace existing rows for the target tenant",
    )
    parser.add_argument(
        "--preserve-ids",
        action="store_true",
        help="Preserve original SQLite surrogate IDs and sync PG sequences",
    )
    parser.add_argument(
        "--nullify-orphans",
        action="store_true",
        help="Coerce dangling nullable FKs in SQLite to NULL instead of failing",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        help="Insert batch size (default: 500)",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Optional path to write JSON migration report",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    import os

    parser = build_parser()
    args = parser.parse_args(argv)

    parsed_uid: uuid.UUID | None = None
    if args.user_id is not None:
        try:
            parsed_uid = uuid.UUID(args.user_id)
        except ValueError:
            print(f"Error: invalid --user-id UUID: {args.user_id!r}", file=sys.stderr)
            return 2

    if parsed_uid is None and not (args.user_email and args.user_email.strip()):
        print("Error: must provide --user-email and/or --user-id", file=sys.stderr)
        return 2

    db_url = args.database_url or (os.environ.get("DATABASE_URL") or "").strip() or None
    config = MigrationConfig(
        sqlite_path=args.sqlite_path,
        database_url=db_url,
        user_id=parsed_uid,
        user_email=args.user_email,
        dry_run=args.dry_run,
        replace=args.replace,
        preserve_ids=args.preserve_ids,
        nullify_orphans=args.nullify_orphans,
        batch_size=args.batch_size,
        report_json=args.report_json,
    )

    try:
        report = migrate_sqlite_to_pg(config)
    except MigrationError as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Unexpected migration error: {exc}", file=sys.stderr)
        return 1

    if config.report_json is not None:
        config.report_json.parent.mkdir(parents=True, exist_ok=True)
        config.report_json.write_text(
            json.dumps(report.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    mode = "DRY-RUN" if report.dry_run else "COMMITTED"
    print(f"[{mode}] SQLite -> PostgreSQL migration complete for user_id={report.user_id}")
    for table in TABLES:
        print(f"  - {table}: {report.counts[table]} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
