"""Script de migración para agregar soporte de cuenta débito a la BD existente."""
from __future__ import annotations
from pathlib import Path
from app.db import get_conn
from app.utils import account_numbers_match, normalize_account_digits


CURRENT_SCHEMA_VERSION = 17


def migrate(db_path: Path | None = None) -> None:
    with get_conn(db_path) as conn:
        user_ver = conn.execute("PRAGMA user_version").fetchone()[0]
        if user_ver >= CURRENT_SCHEMA_VERSION:
            return

        # Agregar account_type a uploads si no existe
        cols_up = {r[1] for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
        if "account_type" not in cols_up:
            conn.execute("ALTER TABLE uploads ADD COLUMN account_type TEXT NOT NULL DEFAULT 'credit_cmr'")
        if "account_number" not in cols_up:
            conn.execute("ALTER TABLE uploads ADD COLUMN account_number TEXT")
        if "saldo_disponible" not in cols_up:
            conn.execute("ALTER TABLE uploads ADD COLUMN saldo_disponible INTEGER")

        # Agregar min_amount / max_amount a rules si no existen
        cols_rules = {r[1] for r in conn.execute("PRAGMA table_info(rules)").fetchall()}
        if "min_amount" not in cols_rules:
            conn.execute("ALTER TABLE rules ADD COLUMN min_amount INTEGER")
        if "max_amount" not in cols_rules:
            conn.execute("ALTER TABLE rules ADD COLUMN max_amount INTEGER")
        if "exclude_from_summary" not in cols_rules:
            conn.execute("ALTER TABLE rules ADD COLUMN exclude_from_summary INTEGER NOT NULL DEFAULT 0")

        # Agregar columnas a transactions si no existen
        cols_tx = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        if "account_type" not in cols_tx:
            conn.execute("ALTER TABLE transactions ADD COLUMN account_type TEXT NOT NULL DEFAULT 'credit_cmr'")
        if "is_income" not in cols_tx:
            conn.execute("ALTER TABLE transactions ADD COLUMN is_income INTEGER NOT NULL DEFAULT 0")
        if "saldo" not in cols_tx:
            conn.execute("ALTER TABLE transactions ADD COLUMN saldo INTEGER")
        if "exclude_from_summary" not in cols_tx:
            conn.execute("ALTER TABLE transactions ADD COLUMN exclude_from_summary INTEGER NOT NULL DEFAULT 0")

        # Actualizar transacciones existentes que son CMR si aún no tienen el valor correcto
        conn.execute("UPDATE transactions SET account_type='credit_cmr' WHERE account_type IS NULL OR account_type=''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_account_type ON transactions(account_type)")

        # Sueldos / remuneraciones recibidas desde el día 24 corresponden al mes siguiente
        from app.projections import resolve_salary_billing_cycle
        sal_rows = conn.execute(
            """
            SELECT id, purchase_date, purchase_month, billing_cycle, description_clean, tx_type, is_income
            FROM transactions
            WHERE (is_income = 1 OR tx_type = 'ingreso')
              AND billing_cycle = purchase_month
              AND (LOWER(description_clean) LIKE '%remuneracion%'
                   OR LOWER(description_clean) LIKE '%remuneración%'
                   OR LOWER(description_clean) LIKE '%sueldo%')
            """
        ).fetchall()
        for sr in sal_rows:
            new_cycle = resolve_salary_billing_cycle(
                sr["purchase_date"], sr["description_clean"], sr["tx_type"], sr["is_income"], sr["billing_cycle"]
            )
            if new_cycle != sr["billing_cycle"]:
                conn.execute("UPDATE transactions SET billing_cycle = ? WHERE id = ?", (new_cycle, sr["id"]))
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS monthly_category_budgets (
                month TEXT NOT NULL,
                category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
                budget INTEGER NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (month, category_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS fixed_expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                notes TEXT
            )
            """
        )
        cols_fx = {r[1] for r in conn.execute("PRAGMA table_info(fixed_expenses)").fetchall()}
        if "entry_type" not in cols_fx:
            conn.execute("ALTER TABLE fixed_expenses ADD COLUMN entry_type TEXT NOT NULL DEFAULT 'expense'")

        fx_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(fixed_expenses)").fetchall()
        }
        added_active_months = False
        if "active_months" not in fx_cols:
            conn.execute("ALTER TABLE fixed_expenses ADD COLUMN active_months TEXT")
            added_active_months = True

        cnt_fixed = conn.execute("SELECT COUNT(*) FROM fixed_expenses").fetchone()[0]
        if cnt_fixed == 0:
            defaults = [
                ("Arriendo", 550000, "expense", 1, "Vivienda"),
                ("Crédito / CAE", 200000, "expense", 1, "Cuota mensual"),
                ("Seguro Auto", 50000, "expense", 1, "Mensual"),
            ]
            conn.executemany(
                "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, notes) VALUES (?, ?, ?, ?, ?)",
                defaults,
            )

        cnt_inc = conn.execute("SELECT COUNT(*) FROM fixed_expenses WHERE entry_type='income'").fetchone()[0]
        if cnt_inc == 0:
            conn.execute(
                "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, notes) VALUES (?, ?, 'income', 1, ?)",
                ("Sueldo", 1500000, "Ingreso base"),
            )

        has_aguinaldo = conn.execute(
            "SELECT 1 FROM fixed_expenses WHERE entry_type='income' AND LOWER(name) LIKE '%aguinaldo%'"
        ).fetchone()
        if not has_aguinaldo:
            conn.execute(
                "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes) VALUES (?, ?, 'income', 1, ?, ?)",
                ("Aguinaldo", 150000, "9,12", "Septiembre y Diciembre"),
            )

        # Los presupuestos variables base ahora viven en categories.monthly_budget;
        # fixed_expenses (entry_type='variable') queda solo para estacionales/extras.

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                direction TEXT NOT NULL DEFAULT 'payable',
                is_done INTEGER NOT NULL DEFAULT 0,
                settled_month TEXT,
                notes TEXT
            )
            """
        )
        cols_pend = {r[1] for r in conn.execute("PRAGMA table_info(pending_items)").fetchall()}
        if "settled_month" not in cols_pend:
            conn.execute("ALTER TABLE pending_items ADD COLUMN settled_month TEXT")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS projection_partner_incomes (
                month TEXT PRIMARY KEY,
                amount INTEGER NOT NULL DEFAULT 0
            )
            """
        )

        # Migración v2: Integridad contable (Ahorro/Inversión y categoría Arriendo)
        mig_v2 = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'migration_v2_accounting_integrity_done'"
        ).fetchone()
        if not mig_v2:
            tx_cnt = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            if tx_cnt > 0:
                from app.db import backup_database
                backup_database(db_path, reason="pre_migration_v2")

            # 1. Categoría dedicada Arriendo (excluida de variables en Proyecciones)
            arr_row = conn.execute("SELECT id FROM categories WHERE name = 'Arriendo'").fetchone()
            if not arr_row:
                max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM categories").fetchone()[0]
                conn.execute(
                    "INSERT INTO categories (name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?)",
                    ("Arriendo", "#0284c7", 0, max_order + 1),
                )

            # 2. Reclasificar movimientos de ahorro/inversión conocidos (Fintual)
            conn.execute(
                """
                UPDATE transactions
                SET tx_type = 'ahorro_inversion', category_id = NULL, subcategory_id = NULL,
                    updated_at = datetime('now')
                WHERE LOWER(description_clean) LIKE '%fintual%'
                """
            )

            # 3. Asegurar regla automática para aportes a Fintual
            ex = conn.execute(
                "SELECT id FROM rules WHERE UPPER(pattern) = UPPER(?) AND COALESCE(min_amount, -1) = -1",
                ("FINTUAL AGF",),
            ).fetchone()
            if ex:
                conn.execute(
                    "UPDATE rules SET tx_type = 'ahorro_inversion', category_id = NULL, subcategory_id = NULL, priority = 95 WHERE id = ?",
                    (ex["id"],),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO rules (pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, min_amount, priority)
                    VALUES ('FINTUAL AGF', 'contains', 'all', 'ahorro_inversion', NULL, NULL, NULL, 95)
                    """
                )

            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('migration_v2_accounting_integrity_done', '1')"
            )

        # Migración v5 -> v6: Soporte multi-tarjeta de crédito
        conn.execute(
            """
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
            )
            """
        )

        existing_card = conn.execute("SELECT id FROM credit_cards LIMIT 1").fetchone()
        if not existing_card:
            limit_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'cmr_credit_limit'"
            ).fetchone()
            default_limit = 0
            if limit_row and limit_row["value"]:
                try:
                    default_limit = max(0, int(str(limit_row["value"]).strip()))
                except ValueError:
                    default_limit = 0
            conn.execute(
                """
                INSERT INTO credit_cards (name, bank, last4, credit_limit, color, is_active)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("CMR Falabella", "Falabella", None, default_limit, "#ef4444", 1),
            )
        default_card_id = conn.execute(
            "SELECT id FROM credit_cards ORDER BY id ASC LIMIT 1"
        ).fetchone()[0]

        cols_up_v6 = {r[1] for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
        if "credit_card_id" not in cols_up_v6:
            conn.execute(
                "ALTER TABLE uploads ADD COLUMN credit_card_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL"
            )

        cols_tx_v6 = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        if "credit_card_id" not in cols_tx_v6:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN credit_card_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL"
            )

        conn.execute(
            """
            UPDATE transactions
            SET credit_card_id = ?
            WHERE (account_type = 'credit_cmr' OR account_type IS NULL)
              AND credit_card_id IS NULL
            """,
            (default_card_id,),
        )
        conn.execute(
            """
            UPDATE uploads
            SET credit_card_id = ?
            WHERE (account_type = 'credit_cmr' OR account_type IS NULL)
              AND credit_card_id IS NULL
            """,
            (default_card_id,),
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_credit_card ON transactions(credit_card_id)")

        # v6 -> v7: Auth tables (users, refresh_tokens)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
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
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_refresh_tokens_user_id ON refresh_tokens(user_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_refresh_tokens_family_id ON refresh_tokens(family_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_refresh_tokens_expires_at ON refresh_tokens(expires_at)")

        # v7 -> v8: R2 object storage metadata on uploads & receipts table
        cols_up_v8 = {r[1] for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
        for col_name, col_type in (
            ("storage_key", "TEXT"),
            ("storage_bucket", "TEXT"),
            ("file_size_bytes", "INTEGER"),
            ("file_sha256", "TEXT"),
            ("content_type", "TEXT"),
        ):
            if col_name not in cols_up_v8:
                conn.execute(f"ALTER TABLE uploads ADD COLUMN {col_name} {col_type}")

        conn.execute(
            """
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
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_uploads_storage_key ON uploads(storage_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_transaction_id ON receipts(transaction_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_sha256 ON receipts(file_sha256)")

        # v8 -> v9: Stripe Billing tables & users.stripe_customer_id
        cols_users = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "stripe_customer_id" not in cols_users:
            conn.execute("ALTER TABLE users ADD COLUMN stripe_customer_id TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_stripe_customer_id "
            "ON users(stripe_customer_id) WHERE stripe_customer_id IS NOT NULL"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                stripe_customer_id TEXT NOT NULL,
                stripe_subscription_id TEXT NOT NULL UNIQUE,
                stripe_price_id TEXT NOT NULL,
                plan_code TEXT NOT NULL,
                status TEXT NOT NULL,
                current_period_start TEXT,
                current_period_end TEXT,
                cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
                canceled_at TEXT,
                trial_end TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stripe_webhook_events (
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'processing',
                payload_hash TEXT NOT NULL,
                error_message TEXT,
                received_at TEXT NOT NULL DEFAULT (datetime('now')),
                processed_at TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_user_id ON subscriptions(user_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_customer_id ON subscriptions(stripe_customer_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_status ON subscriptions(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stripe_webhook_events_type ON stripe_webhook_events(event_type)")

        # Migración v9 -> v10: Normalizar montos negativos en debit_checking y reconciliar dedup_keys
        from app.utils import make_debit_dedup_key, make_legacy_signed_debit_dedup_key
        neg_debit_rows = conn.execute(
            """
            SELECT id, purchase_date, description_raw, monto, is_income, occurrence_index, dedup_key, valor_cuota
            FROM transactions
            WHERE account_type = 'debit_checking' AND (monto < 0 OR valor_cuota < 0)
            """
        ).fetchall()
        if neg_debit_rows:
            from app.db import backup_database
            backup_database(db_path, reason="pre_migration_v10")
            for row in neg_debit_rows:
                norm_monto = abs(int(row["monto"] or 0))
                norm_vc = abs(int(row["valor_cuota"] or 0))
                norm_income = 1 if row["is_income"] else 0
                new_key = make_debit_dedup_key(
                    row["purchase_date"], row["description_raw"], norm_monto, norm_income, row["occurrence_index"]
                )
                legacy_key = make_legacy_signed_debit_dedup_key(
                    row["purchase_date"], row["description_raw"], row["monto"], norm_income, row["occurrence_index"]
                )
                if row["dedup_key"] == legacy_key:
                    collision = conn.execute(
                        "SELECT 1 FROM transactions WHERE dedup_key = ? AND id != ?",
                        (new_key, row["id"])
                    ).fetchone()
                    target_key = new_key if not collision else legacy_key
                    conn.execute(
                        """
                        UPDATE transactions
                        SET monto = ?, valor_cuota = ?, dedup_key = ?, updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (norm_monto, norm_vc, target_key, row["id"])
                    )
                else:
                    conn.execute(
                        """
                        UPDATE transactions
                        SET monto = ?, valor_cuota = ?, updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (norm_monto, norm_vc, row["id"])
                    )

        # Migración v10 -> v11: Índice en transactions(upload_id) para detalle y rollback
        tx_cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        if "upload_id" in tx_cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_upload_id ON transactions(upload_id)")

        # v12: Soporte de división de movimientos (split transactions) via parent_tx_id
        if "parent_tx_id" not in tx_cols:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN parent_tx_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE"
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_parent ON transactions(parent_tx_id)")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transaction_reconciliations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_tx_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
                target_tx_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'confirmed',
                confidence INTEGER NOT NULL DEFAULT 100,
                match_reason TEXT,
                prev_source_tx_type TEXT,
                prev_target_tx_type TEXT,
                created_by TEXT NOT NULL DEFAULT 'auto',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(source_tx_id, target_tx_id),
                CHECK(source_tx_id != target_tx_id)
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tr_rec_status ON transaction_reconciliations(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tr_rec_source ON transaction_reconciliations(source_tx_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tr_rec_target ON transaction_reconciliations(target_tx_id)")

        # v12: Historial mensual de Patrimonio Neto (snapshots)
        conn.execute(
            """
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
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_nw_snapshots_month ON net_worth_snapshots(month)")

        # v14: Soporte de múltiples cuentas de débito/vista (bank_accounts)
        conn.execute(
            """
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
            )
            """
        )

        cols_up_v14 = {r[1] for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
        if "bank_account_id" not in cols_up_v14:
            conn.execute(
                "ALTER TABLE uploads ADD COLUMN bank_account_id INTEGER REFERENCES bank_accounts(id) ON DELETE SET NULL"
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_uploads_bank_account ON uploads(bank_account_id)")

        cols_tx_v14 = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        if "bank_account_id" not in cols_tx_v14:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN bank_account_id INTEGER REFERENCES bank_accounts(id) ON DELETE SET NULL"
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_bank_account ON transactions(bank_account_id)")

        # Seed + backfill seguro de bank_accounts
        cnt_ba = conn.execute("SELECT COUNT(*) FROM bank_accounts").fetchone()[0]
        if cnt_ba == 0:
            settings_v14 = {
                r["key"]: r["value"]
                for r in conn.execute(
                    "SELECT key, value FROM app_settings WHERE key IN ('primary_bank', 'initial_balance_debit')"
                ).fetchall()
            }
            default_bank = (settings_v14.get("primary_bank") or "").strip() or "Falabella"
            try:
                default_init_bal = int(settings_v14.get("initial_balance_debit") or 0)
            except ValueError:
                default_init_bal = 0

            distinct_nums = [
                (r["account_number"] or "").strip()
                for r in conn.execute(
                    """
                    SELECT DISTINCT account_number
                    FROM uploads
                    WHERE account_type = 'debit_checking'
                      AND account_number IS NOT NULL
                      AND TRIM(account_number) != ''
                    ORDER BY id ASC
                    """
                ).fetchall()
            ]
            groups: list[dict] = []
            for acc_num in distinct_nums:
                acc_digits = normalize_account_digits(acc_num)
                matched = next(
                    (g for g in groups if account_numbers_match(acc_num, g["canonical"])),
                    None,
                )
                if matched is not None:
                    matched["members"].append(acc_num)
                    if len(acc_digits) > len(normalize_account_digits(matched["canonical"])):
                        matched["canonical"] = acc_num
                else:
                    groups.append({"canonical": acc_num, "members": [acc_num]})

            first_num = groups[0]["canonical"] if groups else None
            first_digits = normalize_account_digits(first_num)
            first_last4 = first_digits[-4:] if len(first_digits) >= 4 else None

            cur_ba = conn.execute(
                """
                INSERT INTO bank_accounts (name, bank, account_type, account_number, last4, initial_balance, color, is_active)
                VALUES (?, ?, 'checking', ?, ?, ?, '#0f766e', 1)
                """,
                ("Cuenta Corriente Principal", default_bank, first_num, first_last4, default_init_bal),
            )
            default_ba_id = cur_ba.lastrowid

            # Si existen múltiples cuentas distintas en uploads débito, crear una cuenta adicional por cada grupo
            palette = ["#0284c7", "#7c3aed", "#d97706", "#db2777", "#16a34a", "#475569"]
            num_to_ba_id: dict[str, int] = {}
            if groups:
                for member in groups[0]["members"]:
                    num_to_ba_id[member] = default_ba_id
            for idx, group in enumerate(groups[1:]):
                acc_num = group["canonical"]
                digits = normalize_account_digits(acc_num)
                last4 = digits[-4:] if len(digits) >= 4 else None
                label = f"Cuenta Bancaria *{last4}" if last4 else f"Cuenta Bancaria {idx + 2}"
                # Evitar colisión de nombre si ya existiera
                base_label = label
                suffix = 2
                while conn.execute("SELECT 1 FROM bank_accounts WHERE name = ?", (label,)).fetchone():
                    label = f"{base_label} ({suffix})"
                    suffix += 1
                color = palette[idx % len(palette)]
                cur_extra = conn.execute(
                    """
                    INSERT INTO bank_accounts (name, bank, account_type, account_number, last4, initial_balance, color, is_active)
                    VALUES (?, ?, 'checking', ?, ?, 0, ?, 1)
                    """,
                    (label, default_bank, acc_num, last4, color),
                )
                for member in group["members"]:
                    num_to_ba_id[member] = cur_extra.lastrowid

            for acc_num, ba_id in num_to_ba_id.items():
                conn.execute(
                    """
                    UPDATE uploads
                    SET bank_account_id = ?
                    WHERE account_type = 'debit_checking'
                      AND bank_account_id IS NULL
                      AND TRIM(COALESCE(account_number, '')) = ?
                    """,
                    (ba_id, acc_num),
                )
                conn.execute(
                    """
                    UPDATE transactions
                    SET bank_account_id = ?
                    WHERE account_type = 'debit_checking'
                      AND bank_account_id IS NULL
                      AND upload_id IN (
                          SELECT id FROM uploads WHERE bank_account_id = ?
                      )
                    """,
                    (ba_id, ba_id),
                )

            # Enlazar restantes uploads y transacciones debit_checking con bank_account_id IS NULL a la cuenta por defecto
            conn.execute(
                """
                UPDATE uploads
                SET bank_account_id = ?
                WHERE account_type = 'debit_checking' AND bank_account_id IS NULL
                """,
                (default_ba_id,),
            )
            conn.execute(
                """
                UPDATE transactions
                SET bank_account_id = ?
                WHERE account_type = 'debit_checking' AND bank_account_id IS NULL
                """,
                (default_ba_id,),
            )

        if user_ver < 15:
            cols_pend_v15 = {r[1] for r in conn.execute("PRAGMA table_info(pending_items)").fetchall()}
            if "origin_month" not in cols_pend_v15:
                conn.execute("ALTER TABLE pending_items ADD COLUMN origin_month TEXT")

        # v16: token_version para revocar JWT de acceso/refresh de forma inmediata
        if user_ver < 16:
            cols_users = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if cols_users and "token_version" not in cols_users:
                conn.execute("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")

        # v17: relación opcional category_id / subcategory_id en fixed_expenses
        if user_ver < 17:
            cols_fx = {r[1] for r in conn.execute("PRAGMA table_info(fixed_expenses)").fetchall()}
            if "category_id" not in cols_fx:
                conn.execute(
                    "ALTER TABLE fixed_expenses ADD COLUMN category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL"
                )
            if "subcategory_id" not in cols_fx:
                conn.execute(
                    "ALTER TABLE fixed_expenses ADD COLUMN subcategory_id INTEGER REFERENCES subcategories(id) ON DELETE SET NULL"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fixed_expenses_cat_sub ON fixed_expenses(category_id, subcategory_id)"
            )

        conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


if __name__ == "__main__":
    migrate()
