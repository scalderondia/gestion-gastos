from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "gastos.db"


def get_db_path() -> Path:
    env_path = os.environ.get("GASTOS_DB_PATH")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


@contextmanager
def get_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    if os.environ.get("GASTOS_FAST_TEST") == "1":
        conn.execute("PRAGMA synchronous = OFF;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL DEFAULT '#64748b',
    monthly_budget INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS subcategories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    UNIQUE(category_id, name)
);

CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL,
    match_type TEXT NOT NULL DEFAULT 'contains', -- contains | exact | regex
    titular_filter TEXT NOT NULL DEFAULT 'all',  -- all | Titular | Adicional
    tx_type TEXT NOT NULL DEFAULT 'gasto',       -- gasto | terceros | pago_tarjeta
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    subcategory_id INTEGER REFERENCES subcategories(id) ON DELETE SET NULL,
    third_party_name TEXT,
    min_amount INTEGER,
    max_amount INTEGER,
    priority INTEGER NOT NULL DEFAULT 10,
    exclude_from_summary INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS credit_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    bank TEXT NOT NULL DEFAULT 'Falabella',
    last4 TEXT,
    credit_limit INTEGER NOT NULL DEFAULT 0,
    billing_day INTEGER,
    due_day INTEGER,
    color TEXT NOT NULL DEFAULT '#ef4444',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS bank_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    bank TEXT NOT NULL DEFAULT 'Falabella',
    account_type TEXT NOT NULL DEFAULT 'checking',
    account_number TEXT,
    last4 TEXT,
    initial_balance INTEGER NOT NULL DEFAULT 0,
    color TEXT NOT NULL DEFAULT '#0f766e',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    account_type TEXT NOT NULL DEFAULT 'credit_cmr', -- credit_cmr | debit_checking
    credit_card_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL,
    bank_account_id INTEGER REFERENCES bank_accounts(id) ON DELETE SET NULL,
    statement_date TEXT,
    next_billing_date TEXT,
    billing_cycle TEXT,
    card_last4 TEXT,
    account_number TEXT,
    saldo_disponible INTEGER,
    total_rows INTEGER NOT NULL DEFAULT 0,
    inserted_rows INTEGER NOT NULL DEFAULT 0,
    updated_rows INTEGER NOT NULL DEFAULT 0,
    skipped_rows INTEGER NOT NULL DEFAULT 0,
    storage_key TEXT,
    storage_bucket TEXT,
    file_size_bytes INTEGER,
    file_sha256 TEXT,
    content_type TEXT,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL UNIQUE,
    occurrence_index INTEGER NOT NULL DEFAULT 1,
    account_type TEXT NOT NULL DEFAULT 'credit_cmr', -- credit_cmr | debit_checking
    purchase_date TEXT NOT NULL,                 -- YYYY-MM-DD
    purchase_month TEXT NOT NULL,                -- YYYY-MM
    billing_cycle TEXT NOT NULL,                 -- YYYY-MM
    description_raw TEXT NOT NULL,
    description_clean TEXT NOT NULL,
    titular_adicional TEXT NOT NULL DEFAULT 'Titular',
    monto INTEGER NOT NULL,                      -- monto total / cargo / abono
    saldo INTEGER,                               -- saldo después del movimiento (solo débito)
    is_income INTEGER NOT NULL DEFAULT 0,        -- 1 = abono/ingreso (solo débito)
    cuotas_pendientes INTEGER NOT NULL DEFAULT 0,
    valor_cuota INTEGER NOT NULL,
    tx_type TEXT NOT NULL DEFAULT 'gasto',       -- gasto | terceros | pago_tarjeta | ingreso | transferencia
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    subcategory_id INTEGER REFERENCES subcategories(id) ON DELETE SET NULL,
    third_party_name TEXT,
    notes TEXT,
    exclude_from_summary INTEGER NOT NULL DEFAULT 0,
    categorized_by TEXT NOT NULL DEFAULT 'uncategorized',
    rule_id INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    upload_id INTEGER REFERENCES uploads(id) ON DELETE SET NULL,
    credit_card_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL,
    bank_account_id INTEGER REFERENCES bank_accounts(id) ON DELETE SET NULL,
    parent_tx_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fixed_expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 0,
    entry_type TEXT NOT NULL DEFAULT 'expense', -- expense | income | variable
    is_active INTEGER NOT NULL DEFAULT 1,
    active_months TEXT,                         -- NULL = todos los meses, o "7,8,9"
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    subcategory_id INTEGER REFERENCES subcategories(id) ON DELETE SET NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS pending_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    month TEXT NOT NULL,                        -- YYYY-MM
    name TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 0,
    direction TEXT NOT NULL DEFAULT 'payable',  -- payable | receivable
    is_done INTEGER NOT NULL DEFAULT 0,
    settled_month TEXT,                         -- YYYY-MM en que se pagó/cobró (congela meses pasados)
    origin_month TEXT,                          -- YYYY-MM de origen si se movió manualmente a otro mes
    notes TEXT
);

CREATE TABLE IF NOT EXISTS projection_partner_incomes (
    month TEXT PRIMARY KEY,                     -- YYYY-MM
    amount INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS monthly_category_budgets (
    month TEXT NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    budget INTEGER NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (month, category_id)
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name TEXT,
    stripe_customer_id TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    family_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    user_agent TEXT,
    ip_address TEXT
);

CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    file_sha256 TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    storage_bucket TEXT NOT NULL,
    notes TEXT,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    stripe_customer_id TEXT NOT NULL,
    stripe_subscription_id TEXT NOT NULL UNIQUE,
    stripe_price_id TEXT NOT NULL,
    plan_code TEXT NOT NULL,                  -- 'pro_monthly' | 'pro_yearly' | 'unknown'
    status TEXT NOT NULL,                     -- trialing | active | past_due | canceled | unpaid | incomplete | incomplete_expired | paused
    current_period_start TEXT,
    current_period_end TEXT,
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    canceled_at TEXT,
    trial_end TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS stripe_webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'processing', -- 'processing' | 'processed' | 'failed'
    payload_hash TEXT NOT NULL,
    error_message TEXT,
    received_at TEXT NOT NULL DEFAULT (datetime('now')),
    processed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tx_purchase_month ON transactions(purchase_month);
CREATE INDEX IF NOT EXISTS idx_tx_billing_cycle ON transactions(billing_cycle);
CREATE INDEX IF NOT EXISTS idx_tx_type ON transactions(tx_type);
CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category_id);

CREATE TABLE IF NOT EXISTS transaction_reconciliations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_tx_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    target_tx_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                  -- 'card_payment' | 'internal_transfer'
    status TEXT NOT NULL DEFAULT 'confirmed', -- 'suggested' | 'confirmed' | 'rejected'
    confidence INTEGER NOT NULL DEFAULT 100,
    match_reason TEXT,
    prev_source_tx_type TEXT,
    prev_target_tx_type TEXT,
    created_by TEXT NOT NULL DEFAULT 'auto', -- 'auto' | 'manual'
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source_tx_id, target_tx_id),
    CHECK(source_tx_id != target_tx_id)
);

CREATE INDEX IF NOT EXISTS idx_tr_rec_status ON transaction_reconciliations(status);
CREATE INDEX IF NOT EXISTS idx_tr_rec_source ON transaction_reconciliations(source_tx_id);
CREATE INDEX IF NOT EXISTS idx_tr_rec_target ON transaction_reconciliations(target_tx_id);

CREATE TABLE IF NOT EXISTS net_worth_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    month TEXT NOT NULL UNIQUE,
    debit_balance INTEGER NOT NULL DEFAULT 0,
    mercado_pago_balance INTEGER NOT NULL DEFAULT 0,
    cash_balance INTEGER NOT NULL DEFAULT 0,
    fintual_balance INTEGER NOT NULL DEFAULT 0,
    liquid_cash INTEGER NOT NULL DEFAULT 0,
    third_party_receivable INTEGER NOT NULL DEFAULT 0,
    total_assets INTEGER NOT NULL DEFAULT 0,
    own_installments_debt INTEGER NOT NULL DEFAULT 0,
    third_party_installments_debt INTEGER NOT NULL DEFAULT 0,
    cmr_current_1c INTEGER NOT NULL DEFAULT 0,
    total_liabilities INTEGER NOT NULL DEFAULT 0,
    net_worth INTEGER NOT NULL DEFAULT 0,
    monthly_base_burn INTEGER NOT NULL DEFAULT 0,
    emergency_months REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'manual',
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_nw_snapshots_month ON net_worth_snapshots(month);
"""


def init_db(db_path: Path | None = None) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        if "credit_card_id" in cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_credit_card ON transactions(credit_card_id)")
        if "bank_account_id" in cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_bank_account ON transactions(bank_account_id)")
        if "parent_tx_id" in cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_parent ON transactions(parent_tx_id)")
        up_cols = {r[1] for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
        if "bank_account_id" in up_cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_uploads_bank_account ON uploads(bank_account_id)")


def backup_database(db_path: Path | None = None, reason: str = "auto", keep: int = 10) -> Path | None:
    """Crea un respaldo seguro usando sqlite3.backup() en data/backups/ con rotación."""
    from datetime import datetime

    src_path = db_path or get_db_path()
    if not src_path.exists() or src_path.stat().st_size == 0:
        return None
    backups_dir = src_path.parent / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    safe_reason = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in reason)[:24] or "auto"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst_path = backups_dir / f"{src_path.stem}_{stamp}_{safe_reason}.db"

    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(dst_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    existing = sorted(backups_dir.glob(f"{src_path.stem}_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in existing[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    return dst_path
