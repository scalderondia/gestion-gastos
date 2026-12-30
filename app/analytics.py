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


def compute_net_worth(conn: sqlite3.Connection, credit_card_id: int | None = None) -> dict:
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

    # Saldo Débito (último saldo registrado en transacciones de débito; priorizando carga más reciente en la misma fecha)
    deb_tx = conn.execute(
        """
        SELECT saldo FROM transactions
        WHERE account_type = 'debit_checking' AND saldo IS NOT NULL
        ORDER BY purchase_date DESC, COALESCE(upload_id, 0) DESC, id ASC
        LIMIT 1
        """
    ).fetchone()
    if deb_tx and deb_tx["saldo"] is not None:
        debit_balance = int(deb_tx["saldo"])
    else:
        up_deb = conn.execute(
            """
            SELECT saldo_disponible FROM uploads
            WHERE account_type = 'debit_checking' AND saldo_disponible IS NOT NULL
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
        debit_balance = int(up_deb["saldo_disponible"]) if up_deb else 0

    # Saldo Mercado Pago y Efectivo = saldo inicial + abonos - cargos
    def _acct_net(acct: str, init_val: int) -> int:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN is_income = TRUE OR tx_type = 'ingreso' THEN ABS(valor_cuota) ELSE -ABS(valor_cuota) END), 0) AS net
            FROM transactions
            WHERE account_type = ?
              AND COALESCE(categorized_by, '') != 'split_parent'
            """,
            (acct,),
        ).fetchone()
        return init_val + int(row["net"] or 0)

    mp_balance = _acct_net("mercado_pago", init_mp)
    cash_balance = _acct_net("cash", init_cash)

    proj = build_installment_projections(
        conn, months_ahead=12, scenario="plan", credit_card_id=credit_card_id
    )
    ref_cycle = proj["reference_cycle"]
    by_card = proj.get("by_card", [])

    own_installments_debt = sum(int(c["own_installments_debt"]) for c in by_card)
    third_party_installments_debt = sum(int(c["third_party_installments_debt"]) for c in by_card)
    # Las cuotas de terceros también se deben al banco CMR (se compensan con third_party_receivable en Patrimonio Neto)
    third_party_receivable = third_party_installments_debt
    cmr_current_unbilled = sum(int(c["current_cycle_1c"]) for c in by_card)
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
        "assets": {
            "debit_balance": debit_balance,
            "mercado_pago_balance": mp_balance,
            "cash_balance": cash_balance,
            "fintual_balance": fintual_balance,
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

