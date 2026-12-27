from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from datetime import date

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
