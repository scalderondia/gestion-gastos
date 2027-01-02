from __future__ import annotations

import csv
from datetime import date, datetime, timezone
import hashlib
import io
import json
import logging
import sqlite3
from typing import Any
from uuid import UUID
import zipfile

from app.auth import AuthUser
from app.billing import BillingPurgeError, cancel_subscriptions_for_purge, is_billing_enabled
from app.db import get_conn, get_db_path
from app.pg import is_postgres_enabled, pg_conn
from app.storage import get_storage_client, is_r2_enabled
from app.utils import sanitize_csv_cell

logger = logging.getLogger("gestion_gastos.privacy")

EXPORT_TABLES: tuple[tuple[str, str], ...] = (
    ("categories", "id ASC"),
    ("subcategories", "id ASC"),
    ("credit_cards", "id ASC"),
    ("bank_accounts", "id ASC"),
    ("uploads", "id ASC"),
    ("transactions", "purchase_date DESC, id DESC"),
    ("transaction_reconciliations", "id ASC"),
    ("rules", "priority DESC, id ASC"),
    ("app_settings", "key ASC"),
    ("fixed_expenses", "id ASC"),
    ("pending_items", "month DESC, id ASC"),
    ("projection_partner_incomes", "month DESC"),
    ("monthly_category_budgets", "month DESC, category_id ASC"),
    ("net_worth_snapshots", "month DESC"),
)

_TABLE_SELECTS: dict[str, tuple[list[str], str]] = {
    "categories": (
        ["id", "name", "color", "monthly_budget", "sort_order"],
        "SELECT id, name, color, monthly_budget, sort_order FROM categories ORDER BY id ASC",
    ),
    "subcategories": (
        ["id", "category_id", "name"],
        "SELECT id, category_id, name FROM subcategories ORDER BY id ASC",
    ),
    "credit_cards": (
        ["id", "name", "bank", "last4", "credit_limit", "billing_day", "due_day", "color", "is_active", "created_at"],
        "SELECT id, name, bank, last4, credit_limit, billing_day, due_day, color, is_active, created_at FROM credit_cards ORDER BY id ASC",
    ),
    "bank_accounts": (
        ["id", "name", "bank", "account_type", "account_number", "last4", "initial_balance", "color", "is_active", "created_at"],
        "SELECT id, name, bank, account_type, account_number, last4, initial_balance, color, is_active, created_at FROM bank_accounts ORDER BY id ASC",
    ),
    "uploads": (
        [
            "id", "filename", "account_type", "credit_card_id", "bank_account_id", "bank_account_name",
            "statement_date", "next_billing_date", "billing_cycle", "card_last4", "account_number",
            "saldo_disponible", "total_rows", "inserted_rows", "updated_rows",
            "skipped_rows", "uploaded_at",
        ],
        """
        SELECT
            u.id, u.filename, u.account_type, u.credit_card_id, u.bank_account_id, ba.name AS bank_account_name,
            u.statement_date, u.next_billing_date, u.billing_cycle, u.card_last4, u.account_number,
            u.saldo_disponible, u.total_rows, u.inserted_rows, u.updated_rows, u.skipped_rows, u.uploaded_at
        FROM uploads u
        LEFT JOIN bank_accounts ba ON ba.id = u.bank_account_id
        ORDER BY u.id ASC
        """,
    ),
    "transactions": (
        [
            "id", "dedup_key", "occurrence_index", "account_type", "purchase_date",
            "purchase_month", "billing_cycle", "description_raw", "description_clean",
            "titular_adicional", "monto", "saldo", "is_income", "cuotas_pendientes",
            "valor_cuota", "tx_type", "category_id", "category_name", "subcategory_id",
            "subcategory_name", "third_party_name", "notes", "exclude_from_summary",
            "categorized_by", "rule_id", "upload_id", "credit_card_id", "credit_card_name",
            "bank_account_id", "bank_account_name", "parent_tx_id", "created_at", "updated_at",
        ],
        """
        SELECT
            t.id, t.dedup_key, t.occurrence_index, t.account_type, t.purchase_date,
            t.purchase_month, t.billing_cycle, t.description_raw, t.description_clean,
            t.titular_adicional, t.monto, t.saldo, t.is_income, t.cuotas_pendientes,
            t.valor_cuota, t.tx_type, t.category_id, c.name AS category_name,
            t.subcategory_id, s.name AS subcategory_name, t.third_party_name, t.notes,
            t.exclude_from_summary, t.categorized_by, t.rule_id, t.upload_id,
            t.credit_card_id, cc.name AS credit_card_name,
            t.bank_account_id, ba.name AS bank_account_name, t.parent_tx_id,
            t.created_at, t.updated_at
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN subcategories s ON s.id = t.subcategory_id
        LEFT JOIN credit_cards cc ON cc.id = t.credit_card_id
        LEFT JOIN bank_accounts ba ON ba.id = t.bank_account_id
        ORDER BY t.purchase_date DESC, t.id DESC
        """,
    ),
    "rules": (
        [
            "id", "pattern", "match_type", "titular_filter", "tx_type", "category_id",
            "subcategory_id", "third_party_name", "min_amount", "max_amount",
            "priority", "exclude_from_summary", "created_at",
        ],
        "SELECT id, pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, third_party_name, min_amount, max_amount, priority, exclude_from_summary, created_at FROM rules ORDER BY priority DESC, id ASC",
    ),
    "app_settings": (
        ["key", "value"],
        "SELECT key, value FROM app_settings ORDER BY key ASC",
    ),
    "fixed_expenses": (
        ["id", "name", "amount", "entry_type", "is_active", "active_months", "notes"],
        "SELECT id, name, amount, entry_type, is_active, active_months, notes FROM fixed_expenses ORDER BY id ASC",
    ),
    "pending_items": (
        ["id", "month", "name", "amount", "direction", "is_done", "settled_month", "origin_month", "notes"],
        "SELECT id, month, name, amount, direction, is_done, settled_month, origin_month, notes FROM pending_items ORDER BY month DESC, id ASC",
    ),
    "projection_partner_incomes": (
        ["month", "amount"],
        "SELECT month, amount FROM projection_partner_incomes ORDER BY month DESC",
    ),
    "monthly_category_budgets": (
        ["month", "category_id", "budget", "updated_at"],
        "SELECT month, category_id, budget, updated_at FROM monthly_category_budgets ORDER BY month DESC, category_id ASC",
    ),
    "transaction_reconciliations": (
        [
            "id", "source_tx_id", "target_tx_id", "kind", "status", "confidence",
            "match_reason", "prev_source_tx_type", "prev_target_tx_type",
            "created_by", "created_at", "updated_at",
        ],
        "SELECT id, source_tx_id, target_tx_id, kind, status, confidence, match_reason, prev_source_tx_type, prev_target_tx_type, created_by, created_at, updated_at FROM transaction_reconciliations ORDER BY id ASC",
    ),
    "net_worth_snapshots": (
        [
            "id", "month", "debit_balance", "mercado_pago_balance", "cash_balance",
            "fintual_balance", "liquid_cash", "third_party_receivable", "total_assets",
            "own_installments_debt", "third_party_installments_debt", "cmr_current_1c",
            "total_liabilities", "net_worth", "monthly_base_burn", "emergency_months",
            "source", "notes", "created_at", "updated_at",
        ],
        "SELECT id, month, debit_balance, mercado_pago_balance, cash_balance, fintual_balance, liquid_cash, third_party_receivable, total_assets, own_installments_debt, third_party_installments_debt, cmr_current_1c, total_liabilities, net_worth, monthly_base_burn, emergency_months, source, notes, created_at, updated_at FROM net_worth_snapshots ORDER BY month DESC",
    ),
}

PURGE_TABLE_ORDER: tuple[str, ...] = (
    "net_worth_snapshots",
    "monthly_category_budgets",
    "projection_partner_incomes",
    "pending_items",
    "fixed_expenses",
    "app_settings",
    "receipts",
    "transaction_reconciliations",
    "transactions",
    "uploads",
    "bank_accounts",
    "credit_cards",
    "rules",
    "subcategories",
    "categories",
)

_README_TEXT = """Exportación de Datos Personales — Gestión Gastos
==================================================

Este archivo ZIP contiene una copia completa, estructurada y portátil de tus datos
almacenados en Gestión Gastos, generada en cumplimiento de la Ley 21.719 sobre
Protección de Datos Personales (Chile) y el Reglamento General de Protección de Datos
(GDPR, Art. 20 — Derecho a la Portabilidad).

Contenido del archivo:
- *.csv: Tablas financieras y de configuración en formato CSV (codificación UTF-8 con BOM,
  separador punto y coma ';'), compatibles con Microsoft Excel y LibreOffice Calc.
- account_profile.csv: Metadatos no sensibles de tu cuenta (sin contraseñas ni tokens).
- manifest.json: Inventario técnico con conteo de filas y sumas de verificación SHA-256.

Para abrir en Excel o LibreOffice:
Haz doble clic sobre cualquier archivo .csv; el marcador UTF-8 BOM garantiza la
correcta visualización de tildes y caracteres en español.
"""


def _serialize_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    return str(sanitize_csv_cell(str(value)))


def _rows_to_csv_bytes(columns: list[str], rows: list[tuple[Any, ...]]) -> bytes:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_serialize_cell(v) for v in row])
    return buf.getvalue().encode("utf-8")


def build_user_export_zip(user: AuthUser | None) -> tuple[bytes, str]:
    """Generate a Ley 21.719 compliant ZIP export of all tenant data and non-sensitive profile."""
    use_pg = is_postgres_enabled() and user is not None
    backend = "postgres" if use_pg else "sqlite"
    exported_at = datetime.now(timezone.utc)
    manifest_files: list[dict[str, Any]] = []
    zip_entries: list[tuple[str, bytes]] = []

    if use_pg:
        from sqlalchemy import text

        assert user is not None
        with pg_conn(user.id) as conn:
            for table_name, _ in EXPORT_TABLES:
                cols, sql = _TABLE_SELECTS[table_name]
                rows = [tuple(r) for r in conn.execute(text(sql)).fetchall()]
                csv_bytes = _rows_to_csv_bytes(cols, rows)
                filename = f"{table_name}.csv"
                zip_entries.append((filename, csv_bytes))
                manifest_files.append({
                    "filename": filename,
                    "table": table_name,
                    "row_count": len(rows),
                    "sha256": hashlib.sha256(csv_bytes).hexdigest(),
                })

            profile_rows = [
                tuple(r)
                for r in conn.execute(
                    text("SELECT id, email, display_name, is_active, created_at, updated_at FROM users WHERE id = :uid"),
                    {"uid": user.id},
                ).fetchall()
            ]
    else:
        with get_conn() as conn:
            for table_name, _ in EXPORT_TABLES:
                cols, sql = _TABLE_SELECTS[table_name]
                rows = [tuple(r) for r in conn.execute(sql).fetchall()]
                csv_bytes = _rows_to_csv_bytes(cols, rows)
                filename = f"{table_name}.csv"
                zip_entries.append((filename, csv_bytes))
                manifest_files.append({
                    "filename": filename,
                    "table": table_name,
                    "row_count": len(rows),
                    "sha256": hashlib.sha256(csv_bytes).hexdigest(),
                })

            profile_rows = []
            if user is not None:
                profile_rows = [
                    tuple(r)
                    for r in conn.execute(
                        "SELECT id, email, display_name, is_active, created_at, updated_at FROM users WHERE id = ?",
                        (user.id,),
                    ).fetchall()
                ]

    if user is not None:
        profile_cols = ["id", "email", "display_name", "is_active", "created_at", "updated_at"]
        profile_bytes = _rows_to_csv_bytes(profile_cols, profile_rows)
        zip_entries.append(("account_profile.csv", profile_bytes))
        manifest_files.append({
            "filename": "account_profile.csv",
            "table": "users",
            "row_count": len(profile_rows),
            "sha256": hashlib.sha256(profile_bytes).hexdigest(),
        })

    manifest = {
        "format_version": "1.0",
        "exported_at": exported_at.isoformat(),
        "compliance": ["Ley 21.719 (Chile)", "GDPR Art. 20"],
        "backend": backend,
        "user": (
            {"id": user.id, "email": user.email, "display_name": user.display_name}
            if user is not None
            else None
        ),
        "files": manifest_files,
    }
    zip_entries.append(("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")))
    zip_entries.append(("README.txt", _README_TEXT.encode("utf-8")))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for entry_name, entry_bytes in zip_entries:
            zf.writestr(entry_name, entry_bytes)

    stamp = exported_at.strftime("%Y%m%d-%H%M%S")
    return buf.getvalue(), f"gestion-gastos-export-{stamp}.zip"


def _collect_r2_keys_pg(conn: Any) -> list[str]:
    from sqlalchemy import text

    keys: list[str] = []
    seen: set[str] = set()
    for table_name in ("receipts", "uploads"):
        rows = conn.execute(
            text(f"SELECT DISTINCT storage_key FROM {table_name} WHERE storage_key IS NOT NULL AND storage_key != ''")
        ).fetchall()
        for row in rows:
            key = str(row[0]).strip()
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _collect_r2_keys_sqlite(conn: sqlite3.Connection) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for table_name in ("receipts", "uploads"):
        rows = conn.execute(
            f"SELECT DISTINCT storage_key FROM {table_name} WHERE storage_key IS NOT NULL AND storage_key != ''"
        ).fetchall()
        for row in rows:
            key = str(row[0]).strip()
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def purge_account(user: AuthUser | None) -> dict[str, Any]:
    """Atomically purge all tenant data, Stripe subscriptions, R2 objects, user record, and local backups."""
    use_pg = is_postgres_enabled() and user is not None
    backend = "postgres" if use_pg else "sqlite"
    purged_at = datetime.now(timezone.utc).isoformat()
    deleted_counts: dict[str, int] = {}
    backups_removed = 0
    stripe_subscriptions_canceled = 0
    r2_keys: list[str] = []
    r2_objects_deleted = 0
    r2_objects_failed = 0

    actor_hash = (
        hashlib.sha256(user.id.encode("utf-8")).hexdigest()[:16]
        if user is not None
        else "local-single-tenant"
    )

    # Phase 1: Cancel active Stripe subscriptions before any DB deletion (no long-held DB tx during HTTP).
    if user is not None and is_billing_enabled():
        sub_ids: list[str] = []
        if use_pg:
            from sqlalchemy import text

            with pg_conn(user.id) as conn:
                rows = conn.execute(
                    text(
                        "SELECT DISTINCT stripe_subscription_id FROM subscriptions "
                        "WHERE status NOT IN ('canceled', 'incomplete_expired')"
                    )
                ).fetchall()
                sub_ids = [str(r[0]) for r in rows if r[0]]
        else:
            db_path = get_db_path()
            with get_conn(db_path) as conn:
                rows = conn.execute(
                    "SELECT DISTINCT stripe_subscription_id FROM subscriptions "
                    "WHERE user_id = ? AND status NOT IN ('canceled', 'incomplete_expired')",
                    (user.id,),
                ).fetchall()
                sub_ids = [str(r[0]) for r in rows if r[0]]

        stripe_subscriptions_canceled = cancel_subscriptions_for_purge(sub_ids, user_id=user.id)

    # Phase 2: Atomic DB purge + collect R2 storage keys.
    if use_pg:
        from sqlalchemy import text

        assert user is not None
        with pg_conn(user.id) as conn:
            r2_keys = _collect_r2_keys_pg(conn)
            for table_name in PURGE_TABLE_ORDER:
                res = conn.execute(text(f"DELETE FROM {table_name}"))
                deleted_counts[table_name] = max(int(res.rowcount or 0), 0)
            sub_res = conn.execute(text("DELETE FROM subscriptions"))
            deleted_counts["subscriptions"] = max(int(sub_res.rowcount or 0), 0)
            tok_res = conn.execute(
                text("DELETE FROM refresh_tokens WHERE user_id = :uid"),
                {"uid": user.id},
            )
            deleted_counts["refresh_tokens"] = max(int(tok_res.rowcount or 0), 0)
            usr_res = conn.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": user.id},
            )
            deleted_counts["users"] = max(int(usr_res.rowcount or 0), 0)
    else:
        db_path = get_db_path()
        with get_conn(db_path) as conn:
            r2_keys = _collect_r2_keys_sqlite(conn)
            for table_name in PURGE_TABLE_ORDER:
                cur = conn.execute(f"DELETE FROM {table_name}")
                deleted_counts[table_name] = max(int(cur.rowcount or 0), 0)
            if user is not None:
                sub_cur = conn.execute("DELETE FROM subscriptions WHERE user_id = ?", (user.id,))
                deleted_counts["subscriptions"] = max(int(sub_cur.rowcount or 0), 0)
                tok_cur = conn.execute("DELETE FROM refresh_tokens WHERE user_id = ?", (user.id,))
                deleted_counts["refresh_tokens"] = max(int(tok_cur.rowcount or 0), 0)
                usr_cur = conn.execute("DELETE FROM users WHERE id = ?", (user.id,))
                deleted_counts["users"] = max(int(usr_cur.rowcount or 0), 0)
            else:
                sub_cur = conn.execute("DELETE FROM subscriptions")
                deleted_counts["subscriptions"] = max(int(sub_cur.rowcount or 0), 0)

        if db_path.exists():
            vac_conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
            try:
                vac_conn.execute("VACUUM")
            finally:
                vac_conn.close()

        backups_dir = db_path.parent / "backups"
        if backups_dir.is_dir():
            for backup_file in backups_dir.glob(f"{db_path.stem}_*.db"):
                try:
                    backup_file.unlink()
                    backups_removed += 1
                except OSError:
                    pass

    # Phase 3: Post-commit R2 object deletion (best-effort per key).
    if r2_keys and is_r2_enabled():
        try:
            storage_client = get_storage_client()
        except Exception as exc:
            logger.warning(
                "privacy_r2_client_init_failed actor_hash=%s keys=%d err=%s",
                actor_hash,
                len(r2_keys),
                exc,
            )
            r2_objects_failed = len(r2_keys)
        else:
            for key in r2_keys:
                try:
                    storage_client.delete_object(key)
                    r2_objects_deleted += 1
                except Exception as exc:
                    r2_objects_failed += 1
                    logger.warning(
                        "privacy_r2_delete_failed actor_hash=%s key=%s err=%s",
                        actor_hash,
                        key,
                        exc,
                    )

    logger.info(
        "privacy_account_purged actor_hash=%s backend=%s deleted=%s backups_removed=%d "
        "stripe_subscriptions_canceled=%d r2_objects_deleted=%d r2_objects_failed=%d",
        actor_hash,
        backend,
        deleted_counts,
        backups_removed,
        stripe_subscriptions_canceled,
        r2_objects_deleted,
        r2_objects_failed,
    )

    return {
        "purged": True,
        "purged_at": purged_at,
        "backend": backend,
        "deleted_counts": deleted_counts,
        "backups_removed": backups_removed,
        "stripe_subscriptions_canceled": stripe_subscriptions_canceled,
        "r2_objects_deleted": r2_objects_deleted,
        "r2_objects_failed": r2_objects_failed,
    }
