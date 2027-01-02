from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from datetime import date, datetime

from app.projections import build_installment_projections


def compute_month_pacing(selected_month: str | None, today: date | None = None) -> dict | None:
    """
    Calcula el progreso del mes calendario cuando selected_month es el mes actual.
    Devuelve None para meses cerrados pasados o futuros.
    """
    if not selected_month or len(selected_month) != 7:
        return None
    ref = today or date.today()
    current_ym = f"{ref.year:04d}-{ref.month:02d}"
    if selected_month != current_ym:
        return None
    days_in_month = calendar.monthrange(ref.year, ref.month)[1]
    day = min(max(ref.day, 1), days_in_month)
    elapsed_ratio = day / days_in_month
    return {
        "day_of_month": day,
        "days_in_month": days_in_month,
        "elapsed_pct": round(elapsed_ratio * 100, 1),
        "can_project": day >= 3,
    }


def compute_bank_accounts_balances(
    conn: sqlite3.Connection,
    *,
    selected_month: str | None = None,
    month_col: str = "t.billing_cycle",
    bank_account_id: int | None = None,
) -> dict:
    """
    Calcula el saldo independiente de cada cuenta bancaria (debit_checking)
    sin colisión entre cuentas, manteniendo compatibilidad con filas legadas
    donde bank_account_id IS NULL.
    """
    if bank_account_id is not None:
        accounts = conn.execute(
            "SELECT * FROM bank_accounts WHERE id = ? ORDER BY id ASC",
            (bank_account_id,),
        ).fetchall()
        include_legacy_null = False
    else:
        accounts = conn.execute("SELECT * FROM bank_accounts ORDER BY id ASC").fetchall()
        has_legacy_tx = (
            conn.execute(
                "SELECT 1 FROM transactions WHERE account_type = 'debit_checking' AND bank_account_id IS NULL LIMIT 1"
            ).fetchone()
            is not None
        )
        has_legacy_up = (
            conn.execute(
                "SELECT 1 FROM uploads WHERE account_type = 'debit_checking' AND bank_account_id IS NULL LIMIT 1"
            ).fetchone()
            is not None
        )
        include_legacy_null = has_legacy_tx or has_legacy_up

    buckets: list[dict] = []
    for a in accounts:
        buckets.append(
            {
                "bank_account_id": int(a["id"]),
                "name": a["name"],
                "bank": a["bank"] or "Falabella",
                "account_type": a["account_type"] or "checking",
                "last4": a["last4"],
                "color": a["color"] or "#0f766e",
                "is_active": bool(a["is_active"]),
                "initial_balance": int(a["initial_balance"] or 0),
            }
        )
    if include_legacy_null:
        buckets.append(
            {
                "bank_account_id": None,
                "name": "Cuenta Débito (Sin asignar)",
                "bank": "Histórico",
                "account_type": "checking",
                "last4": None,
                "color": "#64748b",
                "is_active": True,
                "initial_balance": 0,
            }
        )

    upload_is_desc: dict[int, bool] = {}

    def _is_upload_newest_first(up_id: int) -> bool:
        if up_id not in upload_is_desc:
            bounds = conn.execute(
                """
                SELECT
                    (SELECT purchase_date FROM transactions WHERE upload_id = ? ORDER BY id ASC LIMIT 1) AS first_dt,
                    (SELECT purchase_date FROM transactions WHERE upload_id = ? ORDER BY id DESC LIMIT 1) AS last_dt
                """,
                (up_id, up_id),
            ).fetchone()
            if bounds and bounds["first_dt"] and bounds["last_dt"]:
                if bounds["first_dt"] > bounds["last_dt"]:
                    upload_is_desc[up_id] = True
                elif bounds["first_dt"] < bounds["last_dt"]:
                    upload_is_desc[up_id] = False
                else:
                    # Same-day upload: infer row order from saldo progression.
                    rows = conn.execute(
                        """
                        SELECT monto, is_income, tx_type, saldo
                        FROM transactions
                        WHERE upload_id = ? AND saldo IS NOT NULL
                        ORDER BY id ASC
                        """,
                        (up_id,),
                    ).fetchall()
                    desc_votes = 0
                    asc_votes = 0
                    for i in range(len(rows) - 1):
                        a, b = rows[i], rows[i + 1]
                        diff = int(b["saldo"]) - int(a["saldo"])
                        signed_a = (
                            int(a["monto"])
                            if (a["is_income"] == 1 or a["tx_type"] == "ingreso")
                            else -int(a["monto"])
                        )
                        signed_b = (
                            int(b["monto"])
                            if (b["is_income"] == 1 or b["tx_type"] == "ingreso")
                            else -int(b["monto"])
                        )
                        if diff == -signed_a:
                            desc_votes += 1
                        if diff == signed_b:
                            asc_votes += 1
                    upload_is_desc[up_id] = desc_votes > asc_votes
            else:
                upload_is_desc[up_id] = False
        return upload_is_desc[up_id]

    by_bank_account: list[dict] = []
    total_balance = 0
    total_raw_balance = 0
    total_future_income = 0
    total_future_expense = 0
    has_debit_data = False

    for b in buckets:
        ba_id = b["bank_account_id"]
        if ba_id is None:
            ba_where_t = "t.bank_account_id IS NULL"
            ba_where = "bank_account_id IS NULL"
            ba_params: list = []
        else:
            ba_where_t = "t.bank_account_id = ?"
            ba_where = "bank_account_id = ?"
            ba_params = [ba_id]

        # 1. Último saldo no nulo en transactions de esta cuenta
        if selected_month:
            tx_bal_row = conn.execute(
                f"""
                SELECT t.id, t.upload_id, t.purchase_date, t.saldo
                FROM transactions t
                WHERE t.account_type = 'debit_checking'
                  AND {ba_where_t}
                  AND t.saldo IS NOT NULL
                  AND {month_col} <= ?
                ORDER BY {month_col} DESC, t.purchase_date DESC, COALESCE(t.upload_id, 0) DESC, t.id ASC
                LIMIT 1
                """,
                (*ba_params, selected_month),
            ).fetchone()
            if tx_bal_row is None and month_col != "t.purchase_month":
                tx_bal_row = conn.execute(
                    f"""
                    SELECT t.id, t.upload_id, t.purchase_date, t.saldo
                    FROM transactions t
                    WHERE t.account_type = 'debit_checking'
                      AND {ba_where_t}
                      AND t.saldo IS NOT NULL
                      AND t.purchase_month <= ?
                    ORDER BY t.purchase_date DESC, COALESCE(t.upload_id, 0) DESC, t.id ASC
                    LIMIT 1
                    """,
                    (*ba_params, selected_month),
                ).fetchone()
        else:
            tx_bal_row = conn.execute(
                f"""
                SELECT t.id, t.upload_id, t.purchase_date, t.saldo
                FROM transactions t
                WHERE t.account_type = 'debit_checking'
                  AND {ba_where_t}
                  AND t.saldo IS NOT NULL
                ORDER BY t.purchase_date DESC, COALESCE(t.upload_id, 0) DESC, t.id ASC
                LIMIT 1
                """,
                tuple(ba_params),
            ).fetchone()

        raw_balance: int | None = int(tx_bal_row["saldo"]) if tx_bal_row and tx_bal_row["saldo"] is not None else None
        last_tx_date: str | None = str(tx_bal_row["purchase_date"]) if tx_bal_row and tx_bal_row["purchase_date"] else None
        account_has_data = raw_balance is not None

        # 2. Fallback 1: último uploads.saldo_disponible de esta cuenta
        if raw_balance is None:
            up_deb = conn.execute(
                f"""
                SELECT saldo_disponible, statement_date
                FROM uploads
                WHERE account_type = 'debit_checking'
                  AND {ba_where}
                  AND saldo_disponible IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """,
                tuple(ba_params),
            ).fetchone()
            if up_deb and up_deb["saldo_disponible"] is not None:
                raw_balance = int(up_deb["saldo_disponible"])
                last_tx_date = str(up_deb["statement_date"]) if up_deb["statement_date"] else last_tx_date
                account_has_data = True

        # 3. Fallback 2: cuenta manual sin cartola = initial_balance + SUM(abonos - cargos)
        if raw_balance is None:
            month_clause = f"AND {month_col} <= ?" if selected_month else ""
            net_params = (*ba_params, selected_month) if selected_month else tuple(ba_params)
            net_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS cnt,
                    MAX(t.purchase_date) AS max_dt,
                    COALESCE(SUM(CASE WHEN t.is_income = TRUE OR t.tx_type = 'ingreso' THEN ABS(t.monto) ELSE -ABS(t.monto) END), 0) AS net
                FROM transactions t
                WHERE t.account_type = 'debit_checking'
                  AND {ba_where_t}
                  AND t.tx_type != 'pago_tarjeta'
                  AND COALESCE(t.categorized_by, '') != 'split_parent'
                  {month_clause}
                """,
                net_params,
            ).fetchone()
            tx_cnt = int(net_row["cnt"] or 0) if net_row else 0
            init_bal = b["initial_balance"]
            if tx_cnt > 0 or init_bal != 0:
                raw_balance = init_bal + int(net_row["net"] or 0)
                if net_row and net_row["max_dt"]:
                    last_tx_date = str(net_row["max_dt"])
                account_has_data = True
            else:
                raw_balance = 0

        future_income = 0
        future_expense = 0
        if tx_bal_row and selected_month:
            future_rows = conn.execute(
                f"""
                SELECT id, upload_id, purchase_date, monto, is_income, tx_type
                FROM transactions
                WHERE account_type = 'debit_checking'
                  AND {ba_where}
                  AND billing_cycle > ?
                  AND purchase_date <= ?
                  AND COALESCE(categorized_by, '') != 'split_parent'
                """,
                (*ba_params, selected_month, tx_bal_row["purchase_date"]),
            ).fetchall()

            for fr in future_rows:
                already_in_balance = False
                if tx_bal_row["purchase_date"] > fr["purchase_date"]:
                    already_in_balance = True
                elif tx_bal_row["purchase_date"] == fr["purchase_date"]:
                    bal_up = tx_bal_row["upload_id"] or 0
                    fr_up = fr["upload_id"] or 0
                    if bal_up > fr_up:
                        already_in_balance = True
                    elif bal_up == fr_up:
                        if bal_up > 0 and _is_upload_newest_first(bal_up):
                            already_in_balance = tx_bal_row["id"] <= fr["id"]
                        else:
                            already_in_balance = tx_bal_row["id"] >= fr["id"]

                if already_in_balance:
                    if fr["is_income"] == 1 or fr["tx_type"] == "ingreso":
                        future_income += int(fr["monto"])
                    else:
                        future_expense += int(fr["monto"])

        adjusted_balance = raw_balance - future_income + future_expense
        if account_has_data:
            has_debit_data = True
        total_raw_balance += raw_balance
        total_future_income += future_income
        total_future_expense += future_expense
        total_balance += adjusted_balance

        by_bank_account.append(
            {
                "bank_account_id": ba_id,
                "name": b["name"],
                "bank": b["bank"],
                "account_type": b["account_type"],
                "last4": b["last4"],
                "color": b["color"],
                "is_active": b["is_active"],
                "balance": adjusted_balance,
                "raw_balance": raw_balance,
                "future_income": future_income,
                "future_expense": future_expense,
                "last_tx_date": last_tx_date,
            }
        )

    return {
        "by_bank_account": by_bank_account,
        "debit_balance": total_balance,
        "debit_raw_balance": total_raw_balance,
        "debit_future_income": total_future_income,
        "debit_future_expense": total_future_expense,
        "has_debit_data": has_debit_data,
    }


def compute_wallet_balance(
    conn: sqlite3.Connection,
    acct: str,
    init_val: int,
    *,
    selected_month: str | None = None,
    month_col: str = "t.billing_cycle",
) -> int:
    """Saldo de billetera (mercado_pago/cash): inicial + abonos - cargos (incluye pago_tarjeta)."""
    month_sql = f" AND {month_col} <= ?" if selected_month else ""
    params: list = [acct]
    if selected_month:
        params.append(selected_month)
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(CASE WHEN t.is_income = TRUE OR t.tx_type = 'ingreso' THEN ABS(t.valor_cuota) ELSE -ABS(t.valor_cuota) END), 0) AS net
        FROM transactions t
        WHERE t.account_type = ?
          AND COALESCE(t.categorized_by, '') != 'split_parent'
          {month_sql}
        """,
        params,
    ).fetchone()
    return int(init_val) + int(row["net"] or 0)


def compute_net_worth(
    conn: sqlite3.Connection,
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
) -> dict:
    """
    Calcula el Patrimonio Neto y la cobertura del Fondo de Emergencia (en meses de gasto base).
    """
    settings = {
        r["key"]: r["value"]
        for r in conn.execute("SELECT key, value FROM app_settings").fetchall()
    }
    fintual_balance = int(settings.get("investment_balance_fintual", "0") or 0)
    emergency_target_months = int(settings.get("emergency_fund_target_months", "6") or 6)
    init_mp = int(settings.get("initial_balance_mercado_pago", "0") or 0)
    init_cash = int(settings.get("initial_balance_cash", "0") or 0)

    # Saldos independientes por cuenta bancaria (evita colisión de LIMIT 1 global)
    ba_balances = compute_bank_accounts_balances(conn, bank_account_id=bank_account_id)
    debit_balance = int(ba_balances["debit_balance"])
    by_bank_account = ba_balances["by_bank_account"]

    # Saldo Mercado Pago y Efectivo = saldo inicial + abonos - cargos
    mp_balance = compute_wallet_balance(conn, "mercado_pago", init_mp)
    cash_balance = compute_wallet_balance(conn, "cash", init_cash)

    proj = build_installment_projections(
        conn, months_ahead=12, scenario="plan", credit_card_id=credit_card_id
    )
    ref_cycle = proj["reference_cycle"]
    by_card = proj.get("by_card", [])

    own_installments_debt = sum(int(c["own_installments_debt"]) for c in by_card)
    third_party_installments_debt = sum(int(c["third_party_installments_debt"]) for c in by_card)
    # Las cuotas de terceros también se deben al banco CMR (se compensan con third_party_receivable en Patrimonio Neto)
    third_party_receivable = third_party_installments_debt
    # Includes 1c charges of billed-but-unpaid cycles so liabilities match used_limit (#153).
    cmr_current_unbilled = sum(
        int(c["current_cycle_1c"]) + int(c.get("billed_unpaid_1c", 0)) for c in by_card
    )
    current_cycle_own_installments = sum(int(c.get("current_cycle_own_installments", 0)) for c in by_card)
    current_cycle_due = sum(int(c.get("current_cycle_due", 0)) for c in by_card)
    total_credit_limit = sum(int(c["credit_limit"]) for c in by_card)
    total_credit_used = sum(int(c["used_limit"]) for c in by_card)

    liquid_cash = debit_balance + mp_balance + cash_balance + fintual_balance
    net_liquid_cash = liquid_cash - current_cycle_due
    emergency_liquid_cash = max(0, net_liquid_cash)
    total_assets = liquid_cash + third_party_receivable
    total_liabilities = own_installments_debt + third_party_installments_debt + cmr_current_unbilled
    net_worth = total_assets - total_liabilities

    monthly_base_burn = max(1, int(proj["active_fixed_total"]) + int(proj["active_variable_total"]))
    emergency_months = round(emergency_liquid_cash / monthly_base_burn, 2)

    return {
        "reference_cycle": ref_cycle,
        "credit_card_id": credit_card_id,
        "bank_account_id": bank_account_id,
        "assets": {
            "debit_balance": debit_balance,
            "by_bank_account": by_bank_account,
            "mercado_pago_balance": mp_balance,
            "cash_balance": cash_balance,
            "fintual_balance": fintual_balance,
            "investment_account_label": settings.get("investment_account_label") or "Inversiones",
            "liquid_cash": liquid_cash,
            "net_liquid_cash": net_liquid_cash,
            "emergency_liquid_cash": emergency_liquid_cash,
            "third_party_receivable": third_party_receivable,
            "total_assets": total_assets,
        },
        "liabilities": {
            "own_installments_debt": own_installments_debt,
            "third_party_installments_debt": third_party_installments_debt,
            "cmr_current_1c": cmr_current_unbilled,
            "current_cycle_own_installments": current_cycle_own_installments,
            "current_cycle_due": current_cycle_due,
            "total_liabilities": total_liabilities,
            "by_card": by_card,
            "total_credit_limit": total_credit_limit,
            "total_credit_used": total_credit_used,
        },
        "net_worth": net_worth,
        "active_fixed_total": int(proj["active_fixed_total"]),
        "active_variable_total": int(proj["active_variable_total"]),
        "monthly_base_burn": monthly_base_burn,
        "emergency_months": emergency_months,
        "emergency_target_months": emergency_target_months,
        "emergency_target_amount": monthly_base_burn * emergency_target_months,
    }


def suggest_rules_from_manual(conn: sqlite3.Connection, min_count: int = 2, limit: int = 25) -> list[dict]:
    """
    Analiza movimientos categorizados manualmente para sugerir reglas automáticas
    en comercios repetidos (>= min_count veces) con clasificación consistente
    que aún no tengan una regla equivalente.
    """
    existing_patterns = [
        (r["pattern"] or "").upper().strip()
        for r in conn.execute("SELECT pattern FROM rules").fetchall()
        if (r["pattern"] or "").strip()
    ]

    rows = conn.execute(
        """
        SELECT
            MIN(t.description_clean) AS description_clean,
            t.tx_type,
            t.category_id,
            t.subcategory_id,
            MIN(t.third_party_name) AS third_party_name,
            MIN(c.name) AS category_name,
            MIN(c.color) AS category_color,
            MIN(s.name) AS subcategory_name,
            COUNT(*) AS cnt,
            SUM(ABS(t.valor_cuota)) AS total_amount
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN subcategories s ON s.id = t.subcategory_id
        WHERE t.categorized_by = 'manual'
          AND TRIM(COALESCE(t.description_clean, '')) != ''
          AND (t.category_id IS NOT NULL OR t.tx_type != 'gasto')
        GROUP BY UPPER(TRIM(t.description_clean)), t.tx_type, t.category_id, t.subcategory_id, COALESCE(t.third_party_name, '')
        ORDER BY cnt DESC, total_amount DESC
        """
    ).fetchall()

    # Agrupar por comercio normalizado para verificar consistencia (>= 75% a la misma clasificación)
    generic_blocklist = {
        "EN CUOTAS",
        "CUOTAS SIN INTERES",
        "CUOTAS SIN INTERÉS",
        "CUOTIFICACION",
        "AVANCE EN CUOTAS",
        "COMPRA",
        "TRANSF.",
    }
    by_merchant: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        key = " ".join((r["description_clean"] or "").upper().split())
        if len(key) < 4 or key in generic_blocklist:
            continue
        by_merchant[key].append(dict(r))

    suggestions: list[dict] = []
    for key, entries in by_merchant.items():
        total_cnt = sum(e["cnt"] for e in entries)
        top = entries[0]
        if top["cnt"] < min_count:
            continue
        consistency = top["cnt"] / total_cnt
        if consistency < 0.75:
            continue
        # Omitir si ya existe una regla que contenga o sea contenida por el patrón
        if any(pat == key or (len(pat) >= 5 and pat in key) for pat in existing_patterns):
            continue
        suggestions.append({
            "pattern": top["description_clean"].strip(),
            "tx_type": top["tx_type"],
            "category_id": top["category_id"],
            "category_name": top["category_name"],
            "category_color": top["category_color"] or "#64748b",
            "subcategory_id": top["subcategory_id"],
            "subcategory_name": top["subcategory_name"],
            "third_party_name": top["third_party_name"],
            "count": int(top["cnt"]),
            "total_amount": int(top["total_amount"] or 0),
            "consistency_pct": round(consistency * 100),
        })

    suggestions.sort(key=lambda x: (x["count"], x["total_amount"]), reverse=True)
    return suggestions[:limit]


def _snapshot_row_to_dict(row) -> dict:
    d = dict(row)
    d["emergency_months"] = float(d.get("emergency_months") or 0.0)
    return d


def upsert_net_worth_snapshot(
    conn: sqlite3.Connection,
    month: str | None = None,
    notes: str | None = None,
    source: str = "manual",
) -> dict:
    """
    Captura y persiste una instantánea mensual global del Patrimonio Neto.
    """
    target_month = (month or datetime.now().strftime("%Y-%m")).strip()
    nw = compute_net_worth(conn, credit_card_id=None)
    assets = nw["assets"]
    liabilities = nw["liabilities"]
    clean_notes = notes.strip() if isinstance(notes, str) and notes.strip() else None
    src = "auto" if source == "auto" else "manual"
    conflict_cols = conn.upsert_conflict_cols("month") if hasattr(conn, "upsert_conflict_cols") else "month"

    conn.execute(
        f"""
        INSERT INTO net_worth_snapshots (
            month, debit_balance, mercado_pago_balance, cash_balance, fintual_balance,
            liquid_cash, third_party_receivable, total_assets,
            own_installments_debt, third_party_installments_debt, cmr_current_1c,
            total_liabilities, net_worth, monthly_base_burn, emergency_months,
            source, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT({conflict_cols}) DO UPDATE SET
            debit_balance = excluded.debit_balance,
            mercado_pago_balance = excluded.mercado_pago_balance,
            cash_balance = excluded.cash_balance,
            fintual_balance = excluded.fintual_balance,
            liquid_cash = excluded.liquid_cash,
            third_party_receivable = excluded.third_party_receivable,
            total_assets = excluded.total_assets,
            own_installments_debt = excluded.own_installments_debt,
            third_party_installments_debt = excluded.third_party_installments_debt,
            cmr_current_1c = excluded.cmr_current_1c,
            total_liabilities = excluded.total_liabilities,
            net_worth = excluded.net_worth,
            monthly_base_burn = excluded.monthly_base_burn,
            emergency_months = excluded.emergency_months,
            source = excluded.source,
            notes = COALESCE(excluded.notes, net_worth_snapshots.notes),
            updated_at = CURRENT_TIMESTAMP
        """,
        (
            target_month,
            int(assets["debit_balance"]),
            int(assets["mercado_pago_balance"]),
            int(assets["cash_balance"]),
            int(assets["fintual_balance"]),
            int(assets["liquid_cash"]),
            int(assets["third_party_receivable"]),
            int(assets["total_assets"]),
            int(liabilities["own_installments_debt"]),
            int(liabilities["third_party_installments_debt"]),
            int(liabilities["cmr_current_1c"]),
            int(liabilities["total_liabilities"]),
            int(nw["net_worth"]),
            int(nw["monthly_base_burn"]),
            float(nw["emergency_months"]),
            src,
            clean_notes,
        ),
    )
    row = conn.execute(
        "SELECT * FROM net_worth_snapshots WHERE month = ?",
        (target_month,),
    ).fetchone()
    return _snapshot_row_to_dict(row)


def ensure_current_month_net_worth_snapshot(conn: sqlite3.Connection) -> None:
    """
    Captura automática idempotente del mes actual (source='auto') cuando existen
    transacciones o saldos registrados y aún no hay snapshot para el mes.
    """
    current_ym = datetime.now().strftime("%Y-%m")
    exists = conn.execute(
        "SELECT 1 FROM net_worth_snapshots WHERE month = ?",
        (current_ym,),
    ).fetchone()
    if exists is not None:
        return

    has_tx = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
    has_upload = conn.execute("SELECT 1 FROM uploads LIMIT 1").fetchone() is not None
    has_balance_setting = (
        conn.execute(
            """
            SELECT 1 FROM app_settings
            WHERE key IN ('investment_balance_fintual', 'initial_balance_mercado_pago', 'initial_balance_cash')
              AND CAST(COALESCE(NULLIF(value, ''), '0') AS INTEGER) != 0
            LIMIT 1
            """
        ).fetchone()
        is not None
    )
    if has_tx or has_upload or has_balance_setting:
        upsert_net_worth_snapshot(conn, month=current_ym, source="auto")


def list_net_worth_snapshots(conn: sqlite3.Connection, limit: int = 24) -> dict:
    """
    Retorna los snapshots mensuales ordenados ascendentemente para graficar,
    junto con métricas de variación MoM y del período.
    """
    rows = conn.execute(
        "SELECT * FROM net_worth_snapshots ORDER BY month DESC LIMIT ?",
        (limit,),
    ).fetchall()
    items = [_snapshot_row_to_dict(r) for r in reversed(rows)]
    count = len(items)
    latest_month = items[-1]["month"] if count else None

    mom_delta: int | None = None
    mom_pct: float | None = None
    if count >= 2:
        prev_nw = int(items[-2]["net_worth"])
        curr_nw = int(items[-1]["net_worth"])
        mom_delta = curr_nw - prev_nw
        if prev_nw != 0:
            mom_pct = round((mom_delta / abs(prev_nw)) * 100, 1)

    period_delta: int | None = None
    if count >= 2:
        period_delta = int(items[-1]["net_worth"]) - int(items[0]["net_worth"])
    elif count == 1:
        period_delta = 0

    return {
        "items": items,
        "count": count,
        "latest_month": latest_month,
        "mom_delta": mom_delta,
        "mom_pct": mom_pct,
        "period_delta": period_delta,
    }


def delete_net_worth_snapshot(conn: sqlite3.Connection, month: str) -> bool:
    cur = conn.execute("DELETE FROM net_worth_snapshots WHERE month = ?", (month,))
    return int(cur.rowcount or 0) > 0

