from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from datetime import date, datetime

FUTURE_SUMMARY_MONTHS = 12


def add_months(ym: str, offset: int) -> str:
    year, month = map(int, ym.split("-"))
    total = year * 12 + (month - 1) + offset
    new_year = total // 12
    new_month = (total % 12) + 1
    return f"{new_year:04d}-{new_month:02d}"


def _parse_purchase_date(purchase_date: str | date) -> date:
    """Parse a YYYY-MM-DD string or date/datetime into a date object."""
    if isinstance(purchase_date, datetime):
        return purchase_date.date()
    if isinstance(purchase_date, date):
        return purchase_date
    if isinstance(purchase_date, str):
        return date.fromisoformat(purchase_date.strip())
    raise TypeError(f"Unsupported purchase_date type: {type(purchase_date).__name__}")


def clamp_day_to_month(year: int, month: int, billing_day: int) -> int:
    """Clamp a billing day (1..31) to the valid day range of (year, month)."""
    days_in_month = calendar.monthrange(year, month)[1]
    return max(1, min(int(billing_day), days_in_month))


def resolve_billing_cycle(purchase_date: str | date, billing_day: int | None) -> str:
    """Resolve the YYYY-MM billing cycle for a purchase date given a card's billing_day."""
    parsed = _parse_purchase_date(purchase_date)
    ym = f"{parsed.year:04d}-{parsed.month:02d}"
    if billing_day is None:
        return ym
    if billing_day < 1 or billing_day > 31:
        raise ValueError(f"billing_day must be between 1 and 31, got {billing_day}")
    effective_day = clamp_day_to_month(parsed.year, parsed.month, billing_day)
    if parsed.day <= effective_day:
        return ym
    return add_months(ym, 1)


def resolve_salary_billing_cycle(
    purchase_date: str | date,
    description: str | None,
    tx_type: str | None,
    is_income: int | bool,
    default_cycle: str,
) -> str:
    """Sueldo / remuneración recibida desde el día 24 corresponde al mes siguiente."""
    tx_norm = (tx_type or "").strip().lower()
    if not (bool(is_income) or tx_norm == "ingreso"):
        return default_cycle
    try:
        parsed = _parse_purchase_date(purchase_date)
    except (ValueError, TypeError):
        return default_cycle
    if parsed.day < 24:
        return default_cycle
    desc_low = (description or "").lower()
    if "remuneracion" in desc_low or "remuneración" in desc_low or "sueldo" in desc_low:
        return add_months(f"{parsed.year:04d}-{parsed.month:02d}", 1)
    return default_cycle


def _applies_to_month(row: dict, ym: str) -> bool:
    if not row.get("is_active"):
        return False
    am = (row.get("active_months") or "").strip()
    if not am:
        return True
    cal_month = str(int(ym.split("-")[1]))
    return cal_month in {p.strip() for p in am.split(",") if p.strip()}


_MONTH_ABBR_ES = {
    1: "Ene", 2: "Feb", 3: "Mar", 4: "Abr", 5: "May", 6: "Jun",
    7: "Jul", 8: "Ago", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dic",
}


def _format_cycle_range(cycles: list[str]) -> str:
    if not cycles:
        return ""
    first, last = cycles[0], cycles[-1]
    y1, m1 = map(int, first.split("-"))
    y2, m2 = map(int, last.split("-"))
    if first == last:
        return f"{_MONTH_ABBR_ES[m1]} {y1}"
    if y1 == y2:
        return f"{_MONTH_ABBR_ES[m1]}-{_MONTH_ABBR_ES[m2]}"
    return f"{_MONTH_ABBR_ES[m1]} {y1}-{_MONTH_ABBR_ES[m2]} {y2}"


def compute_variable_expenses_from_history(
    conn: sqlite3.Connection,
    reference_cycle: str | None = None,
) -> list[dict]:
    """
    Calcula (sin modificar la BD) los gastos variables por categoría basados en el promedio de compras
    en 1 cuota / débito de todos los meses históricos clasificados (hasta reference_cycle),
    incluyendo estacionalidad histórica y excluyendo categorías fijas.
    """
    current_cal_month = datetime.now().strftime("%Y-%m")
    if not reference_cycle:
        latest = conn.execute(
            "SELECT MAX(billing_cycle) FROM transactions WHERE account_type = 'credit_cmr'"
        ).fetchone()[0]
        reference_cycle = current_cal_month or latest or "2026-11"

    hist_months_rows = conn.execute(
        """
        SELECT billing_cycle
        FROM transactions
        WHERE billing_cycle IS NOT NULL
          AND billing_cycle <= ?
          AND billing_cycle < ?
          AND tx_type = 'gasto'
          AND COALESCE(exclude_from_summary, FALSE) = FALSE
        GROUP BY billing_cycle
        HAVING COUNT(*) > 0
           AND (SUM(CASE WHEN categorized_by = 'uncategorized' THEN 1 ELSE 0 END) * 1.0 / COUNT(*)) <= 0.15
        ORDER BY billing_cycle
        """,
        (reference_cycle, current_cal_month),
    ).fetchall()
    if not hist_months_rows:
        hist_months_rows = conn.execute(
            """
            SELECT billing_cycle
            FROM transactions
            WHERE billing_cycle IS NOT NULL
              AND billing_cycle <= ?
              AND tx_type = 'gasto'
              AND COALESCE(exclude_from_summary, FALSE) = FALSE
            GROUP BY billing_cycle
            HAVING COUNT(*) > 0
               AND (SUM(CASE WHEN categorized_by = 'uncategorized' THEN 1 ELSE 0 END) * 1.0 / COUNT(*)) <= 0.15
            ORDER BY billing_cycle
            """,
            (reference_cycle,),
        ).fetchall()
    hist_cycles = [r[0] for r in hist_months_rows if r[0]]
    if not hist_cycles:
        return []

    num_cycles = len(hist_cycles)
    full_range_label = _format_cycle_range(hist_cycles)
    placeholders = ",".join("?" for _ in hist_cycles)

    has_fixed_psicologo = (
        conn.execute(
            """
            SELECT 1 FROM fixed_expenses
            WHERE entry_type = 'expense'
              AND is_active = TRUE
              AND (LOWER(name) LIKE '%psicolog%' OR LOWER(name) LIKE '%psicólog%')
            LIMIT 1
            """
        ).fetchone()
        is not None
    )
    psicologo_filter_sql = (
        " AND NOT (c.name = 'Salud' AND (LOWER(COALESCE(s.name, '')) LIKE '%psicolog%' OR LOWER(COALESCE(s.name, '')) LIKE '%psicólog%'))"
        if has_fixed_psicologo
        else ""
    )

    rows = conn.execute(
        f"""
        SELECT
            c.id AS cat_id,
            c.name AS cat_name,
            c.color AS cat_color,
            t.billing_cycle,
            SUM(t.valor_cuota) AS total
        FROM transactions t
        JOIN categories c ON c.id = t.category_id
        LEFT JOIN subcategories s ON s.id = t.subcategory_id
        WHERE t.tx_type = 'gasto'
          AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
          AND t.cuotas_pendientes = 0
          AND c.name NOT IN ('Arriendo', 'CAE / Créditos', 'Ingresos', 'Hijos', 'Familia', 'Mamá', 'Cuentas y Suscripciones')
          AND (COALESCE(c.monthly_budget, 0) > 0 OR c.name = 'Viajes / Vacaciones')
          AND t.billing_cycle IN ({placeholders})
          {psicologo_filter_sql}
        GROUP BY c.id, c.name, c.color, t.billing_cycle
        ORDER BY c.name, t.billing_cycle
        """,
        hist_cycles,
    ).fetchall()

    cat_meta: dict[int, tuple[str, str]] = {}
    cat_piv: dict[int, dict[str, int]] = defaultdict(dict)
    for r in rows:
        cid = r["cat_id"]
        cat_meta[cid] = (r["cat_name"], r["cat_color"])
        cat_piv[cid][r["billing_cycle"]] = int(r["total"] or 0)

    new_items: list[dict] = []
    for cid, (cname, color) in sorted(cat_meta.items(), key=lambda x: -sum(cat_piv[x[0]].values())):
        m_vals = [cat_piv[cid].get(m, 0) for m in hist_cycles]
        if cname == "Auto":
            snow_vals = [cat_piv[cid].get(m, 0) for m in hist_cycles if m[5:] in ("07", "08", "09")]
            regular_vals = [cat_piv[cid].get(m, 0) for m in hist_cycles if m[5:] not in ("07", "08", "09")]
            reg_avg = round(sum(regular_vals) / len(regular_vals)) if regular_vals else round(sum(m_vals) / num_cycles)
            snow_avg = round(sum(snow_vals) / len(snow_vals)) if snow_vals else reg_avg
            diff = max(0, snow_avg - reg_avg)
            new_items.append({
                "id": None,
                "name": "Auto (Bencina, Tag, Estac.)",
                "amount": reg_avg,
                "entry_type": "variable",
                "is_active": 1,
                "active_months": None,
                "notes": f"Promedio histórico regular ({len(regular_vals)} meses: {full_range_label})",
            })
            if diff > 10000:
                new_items.append({
                    "id": None,
                    "name": "Auto (Extra Nieve)",
                    "amount": diff,
                    "entry_type": "variable",
                    "is_active": 1,
                    "active_months": "7,8,9",
                    "notes": "Estacional Jul-Sep (temporada nieve)",
                })
        elif cname == "Viajes / Vacaciones":
            snow_vals = [cat_piv[cid].get(m, 0) for m in hist_cycles if m[5:] in ("07", "08")]
            if snow_vals and sum(snow_vals) > 0:
                v_avg = round(sum(snow_vals) / len(snow_vals))
                new_items.append({
                    "id": None,
                    "name": "Vacaciones Invierno",
                    "amount": v_avg,
                    "entry_type": "variable",
                    "is_active": 1,
                    "active_months": "7,8",
                    "notes": "Histórico vacaciones invierno (Jul-Ago)",
                })
        else:
            first_idx = next((i for i, m in enumerate(hist_cycles) if cat_piv[cid].get(m, 0) > 0), 0)
            active_cycles = hist_cycles[first_idx:]
            active_vals = [cat_piv[cid].get(m, 0) for m in active_cycles]
            nonzero_active = sum(1 for v in active_vals if v > 0)
            if first_idx > 0 and len(active_cycles) >= 3 and nonzero_active >= len(active_cycles) / 2:
                used_cycles = active_cycles
                used_vals = active_vals
            else:
                used_cycles = hist_cycles
                used_vals = m_vals

            avg_amt = round(sum(used_vals) / len(used_cycles))
            range_label = _format_cycle_range(used_cycles)
            item_name = "Salud (sin Psicólogo)" if (cname == "Salud" and has_fixed_psicologo) else cname
            item_notes = (
                f"Promedio histórico sin Psicólogo ({len(used_cycles)} meses: {range_label})"
                if (cname == "Salud" and has_fixed_psicologo)
                else f"Promedio histórico ({len(used_cycles)} meses: {range_label})"
            )
            new_items.append({
                "id": None,
                "name": item_name,
                "amount": avg_amt,
                "entry_type": "variable",
                "is_active": 1,
                "active_months": None,
                "notes": item_notes,
            })

    return new_items


def sync_variable_expenses_from_history(
    conn: sqlite3.Connection,
    reference_cycle: str | None = None,
) -> list[dict]:
    """
    Sincroniza los promedios históricos calculados en fixed_expenses con entry_type='variable'.
    """
    new_items = compute_variable_expenses_from_history(conn, reference_cycle=reference_cycle)
    if not new_items:
        return []

    legacy_seeded_names = {
        "Alimentación", "Comida rápida", "Bencina", "Bencina (extra nieve)",
        "Tag y Estacionamiento", "Tag y Estac. (extra nieve)", "Salud / Farmacia",
        "Restaurantes", "Mascotas", "Auto (Extra Nieve)", "Auto (Bencina, Tag, Estac.)",
        "Vacaciones Invierno", "Entretenimiento", "Salud", "Salud (sin Psicólogo)",
        "Transporte", "Hogar", "Otros", "Compras / Personal", "Regalos",
    }
    existing_rows = conn.execute(
        "SELECT name, amount, is_active, active_months, notes FROM fixed_expenses WHERE entry_type = 'variable'"
    ).fetchall()
    custom_rows = [
        r for r in existing_rows
        if r["name"] not in legacy_seeded_names and "histórico" not in (r["notes"] or "").lower()
    ]

    conn.execute("DELETE FROM fixed_expenses WHERE entry_type = 'variable'")
    for it in new_items:
        conn.execute(
            """
            INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes)
            VALUES (?, ?, 'variable', TRUE, ?, ?)
            """,
            (it["name"], it["amount"], it["active_months"], it["notes"]),
        )
    for cr in custom_rows:
        conn.execute(
            """
            INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes)
            VALUES (?, ?, 'variable', ?, ?, ?)
            """,
            (cr["name"], cr["amount"], bool(cr["is_active"]), cr["active_months"], cr["notes"]),
        )
    return new_items


def estimate_installment_financing(
    monto: int,
    valor_cuota: int,
    cuotas_pendientes: int,
    description_raw: str,
    max_seen_cuotas: int | None = None,
) -> dict:
    """Estima el número original de cuotas, interés total y CAE anualizada de un plan en cuotas."""
    import math

    desc_up = (description_raw or "").upper()
    if monto <= 0 or valor_cuota <= 0 or cuotas_pendientes <= 0:
        return {
            "total_installments": max(cuotas_pendientes, 0),
            "interest_total": 0,
            "estimated_cae_pct": 0.0,
            "has_interest": False,
        }

    is_explicit_zero = "SIN INTERES" in desc_up or "SIN INTERÉS" in desc_up
    ratio_n = monto / valor_cuota
    ceil_n = math.ceil(ratio_n - 1e-6)
    n_total = max(cuotas_pendientes, max_seen_cuotas or 0, ceil_n)

    if is_explicit_zero:
        return {
            "total_installments": max(cuotas_pendientes, round(ratio_n)),
            "interest_total": 0,
            "estimated_cae_pct": 0.0,
            "has_interest": False,
        }

    total_paid = valor_cuota * n_total
    interest_total = max(0, total_paid - monto)
    if interest_total <= max(500, round(monto * 0.015)):
        return {
            "total_installments": n_total,
            "interest_total": 0,
            "estimated_cae_pct": 0.0,
            "has_interest": False,
        }

    # Resolver tasa mensual implícita r por bisección: valor_cuota = monto * r / (1 - (1 + r)^(-n))
    lo, hi = 1e-6, 0.25
    for _ in range(40):
        mid = (lo + hi) / 2
        est_pmt = monto * mid / (1.0 - (1.0 + mid) ** (-n_total))
        if est_pmt < valor_cuota:
            lo = mid
        else:
            hi = mid
    monthly_r = (lo + hi) / 2
    cae_pct = round(((1.0 + monthly_r) ** 12 - 1.0) * 100.0, 1)
    return {
        "total_installments": n_total,
        "interest_total": interest_total,
        "estimated_cae_pct": cae_pct,
        "has_interest": True,
    }


def get_plan_variable_expenses(conn: sqlite3.Connection) -> list[dict]:
    """
    Fuente única de verdad para gastos variables del Plan:
    1) Presupuestos base mensuales configurados en categories (monthly_budget > 0)
    2) Provisiones estacionales o extras en fixed_expenses (entry_type='variable')
       que no dupliquen una categoría ya incluida.
    """
    cat_rows = conn.execute(
        """
        SELECT id, name, color, monthly_budget
        FROM categories
        WHERE COALESCE(monthly_budget, 0) > 0
        ORDER BY monthly_budget DESC, name ASC
        """
    ).fetchall()

    items: list[dict] = []
    budgeted_names_low: set[str] = set()
    for r in cat_rows:
        cname = r["name"]
        budgeted_names_low.add(cname.strip().lower())
        items.append({
            "id": None,
            "category_id": r["id"],
            "source": "category_budget",
            "name": cname,
            "color": r["color"],
            "amount": int(r["monthly_budget"] or 0),
            "entry_type": "variable",
            "is_active": 1,
            "active_months": None,
            "notes": "Presupuesto base de categoría",
        })

    extra_rows = conn.execute(
        """
        SELECT id, name, amount, entry_type, is_active, active_months, notes
        FROM fixed_expenses
        WHERE entry_type = 'variable'
        ORDER BY amount DESC, id ASC
        """
    ).fetchall()

    def _is_duplicate_base_cat(name: str, active_months: str | None) -> bool:
        if (active_months or "").strip():
            return False
        low = name.strip().lower()
        if low in budgeted_names_low:
            return True
        if low.startswith("auto") and "auto" in budgeted_names_low:
            return True
        if low.startswith("salud") and "salud" in budgeted_names_low:
            return True
        if "mascota" in low and "mascotas" in budgeted_names_low:
            return True
        return False

    for r in extra_rows:
        rd = dict(r)
        if _is_duplicate_base_cat(rd["name"], rd.get("active_months")):
            continue
        rd["category_id"] = None
        rd["source"] = "seasonal_extra"
        items.append(rd)

    return items


def build_installment_projections(
    conn: sqlite3.Connection,
    reference_cycle: str | None = None,
    months_ahead: int = 12,
    titular_filter: str = "all",
    scenario: str = "plan",
    credit_card_id: int | None = None,
) -> dict:
    """
    Calcula la proyección de cuotas futuras mes a mes.
    scenario:
      - 'plan': usa los presupuestos base de categorías + estacionales/extras en fixed_expenses
      - 'history': calcula en vivo desde el promedio histórico real sin sobrescribir la BD
    """
    params: list = []
    titular_sql = ""
    if titular_filter in ("Titular", "Adicional"):
        titular_sql = " AND t.titular_adicional = ?"
        params.append(titular_filter)
    card_sql = ""
    if credit_card_id is not None:
        card_sql = " AND t.credit_card_id = ?"
        params.append(credit_card_id)

    rows = conn.execute(
        f"""
        SELECT
            t.id, t.purchase_date, t.billing_cycle, t.description_clean, t.description_raw,
            t.titular_adicional, t.monto, t.cuotas_pendientes, t.valor_cuota,
            t.tx_type, t.third_party_name, t.notes,
            t.credit_card_id,
            cc.name AS credit_card_name,
            cc.last4 AS credit_card_last4,
            cc.color AS credit_card_color,
            c.name AS category_name, c.color AS category_color,
            s.name AS subcategory_name
        FROM transactions t
        LEFT JOIN credit_cards cc ON cc.id = t.credit_card_id
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN subcategories s ON s.id = t.subcategory_id
        WHERE t.cuotas_pendientes >= 1
          AND t.tx_type NOT IN ('pago_tarjeta', 'pago_anticipado', 'traspaso_propio', 'ahorro_inversion')
          AND t.valor_cuota > 0
          AND COALESCE(t.categorized_by, '') != 'split_parent'
          AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
          {titular_sql}
          {card_sql}
        ORDER BY t.purchase_date DESC, t.id DESC
        """,
        params,
    ).fetchall()

    # Deduplicar planes repetidos entre PDFs de ciclos distintos, guardando max_seen_cuotas por plan
    seen_plans: list[dict] = []
    dedup_rows = []
    from datetime import date as _date
    for r in sorted(rows, key=lambda x: (x["billing_cycle"], x["id"]), reverse=True):
        d_cur = _date.fromisoformat(r["purchase_date"])
        matched_plan = None
        for sp in seen_plans:
            if (
                sp["credit_card_id"] == r["credit_card_id"]
                and sp["billing_cycle"] != r["billing_cycle"]
                and sp["monto"] == r["monto"]
                and abs(sp["valor_cuota"] - r["valor_cuota"]) <= 10
                and sp["titular"] == r["titular_adicional"]
                and abs((d_cur - sp["purchase_date"]).days) <= 35
            ):
                matched_plan = sp
                break
        if matched_plan is not None:
            matched_plan["max_cuotas"] = max(matched_plan["max_cuotas"], int(r["cuotas_pendientes"]))
        else:
            sp_entry = {
                "credit_card_id": r["credit_card_id"],
                "billing_cycle": r["billing_cycle"],
                "purchase_date": d_cur,
                "monto": r["monto"],
                "valor_cuota": r["valor_cuota"],
                "titular": r["titular_adicional"],
                "max_cuotas": int(r["cuotas_pendientes"]),
                "row": r,
            }
            seen_plans.append(sp_entry)
            dedup_rows.append(sp_entry)

    if not reference_cycle:
        current_cal_month = datetime.now().strftime("%Y-%m")
        if credit_card_id is not None:
            latest = conn.execute(
                "SELECT MAX(billing_cycle) FROM transactions WHERE account_type = 'credit_cmr' AND credit_card_id = ?",
                (credit_card_id,),
            ).fetchone()[0]
        else:
            latest = None
        if not latest:
            latest = conn.execute(
                "SELECT MAX(billing_cycle) FROM transactions WHERE account_type = 'credit_cmr'"
            ).fetchone()[0]
        if not latest:
            latest = conn.execute("SELECT MAX(purchase_month) FROM transactions").fetchone()[0]

        if latest and latest < current_cal_month and int(current_cal_month.split("-")[0]) - int(latest.split("-")[0]) > 1:
            reference_cycle = latest
        else:
            reference_cycle = current_cal_month or latest or datetime.now().strftime("%Y-%m")

    target_months = [add_months(reference_cycle, i) for i in range(1, months_ahead + 1)]
    target_set = set(target_months)

    fixed_rows = conn.execute(
        "SELECT id, name, amount, entry_type, is_active, active_months, notes FROM fixed_expenses ORDER BY amount DESC, id ASC"
    ).fetchall()
    fixed_expenses = [dict(r) for r in fixed_rows if r["entry_type"] == "expense"]
    fixed_incomes = [dict(r) for r in fixed_rows if r["entry_type"] == "income"]
    plan_variable_expenses = get_plan_variable_expenses(conn)
    hist_variable_expenses = compute_variable_expenses_from_history(conn, reference_cycle) or plan_variable_expenses

    active_scenario = "history" if scenario == "history" else "plan"
    variable_expenses = hist_variable_expenses if active_scenario == "history" else plan_variable_expenses

    active_fixed_total = sum(int(f["amount"]) for f in fixed_expenses if f["is_active"] and not (f.get("active_months") or "").strip())
    active_fixed_income_total = sum(int(f["amount"]) for f in fixed_incomes if f["is_active"] and not (f.get("active_months") or "").strip())
    active_variable_total = sum(int(f["amount"]) for f in variable_expenses if f["is_active"] and not (f.get("active_months") or "").strip())
    plan_monthly_var = sum(int(f["amount"]) for f in plan_variable_expenses if f["is_active"] and not (f.get("active_months") or "").strip())
    history_monthly_var = sum(int(f["amount"]) for f in hist_variable_expenses if f["is_active"] and not (f.get("active_months") or "").strip())

    # Cargar posibles topes mensuales específicos (monthly_category_budgets) para los meses proyectados
    ov_rows = conn.execute(
        "SELECT month, category_id, budget FROM monthly_category_budgets"
    ).fetchall()
    monthly_overrides: dict[tuple[str, int], int] = {
        (r["month"], int(r["category_id"])): int(r["budget"]) for r in ov_rows
    }

    def _plan_var_amount_for_month(f: dict, ym: str) -> int:
        if not _applies_to_month(f, ym):
            return 0
        cid = f.get("category_id")
        if cid is not None and (ym, int(cid)) in monthly_overrides:
            return monthly_overrides[(ym, int(cid))]
        return int(f["amount"])

    partner_rows = conn.execute(
        "SELECT month, amount FROM projection_partner_incomes"
    ).fetchall()
    partner_map = {r["month"]: int(r["amount"] or 0) for r in partner_rows}

    monthly_map: dict[str, dict] = {}
    plan_var_sum_horizon = 0
    hist_var_sum_horizon = 0
    for m in target_months:
        yr, mo = map(int, m.split("-"))
        days_in_month = calendar.monthrange(yr, mo)[1]
        m_fixed = sum(int(f["amount"]) for f in fixed_expenses if _applies_to_month(f, m))
        m_var_plan = sum(_plan_var_amount_for_month(f, m) for f in plan_variable_expenses)
        m_var_hist = sum(int(f["amount"]) for f in hist_variable_expenses if _applies_to_month(f, m))
        m_var = m_var_hist if active_scenario == "history" else m_var_plan
        plan_var_sum_horizon += m_var_plan
        hist_var_sum_horizon += m_var_hist
        m_inc = sum(int(f["amount"]) for f in fixed_incomes if _applies_to_month(f, m))
        m_partner = partner_map.get(m, 300000)
        bal_no_vars = (m_inc + m_partner) - m_fixed
        monthly_map[m] = {
            "month": m,
            "days_in_month": days_in_month,
            "is_current_cycle": (m == reference_cycle),
            "own_total": 0,
            "fixed_total": m_fixed,
            "variable_total": m_var,
            "fixed_income_total": m_inc,
            "partner_income": m_partner,
            "third_party_total": 0,
            "total_income": m_inc + m_partner,
            "cmr_total": 0,
            "projected_total": m_fixed + m_var,
            "projected_balance_no_vars": bal_no_vars,
            "daily_balance_no_vars": round(bal_no_vars / days_in_month),
            "projected_balance": bal_no_vars - m_var,
            "items": [],
            "_by_card": {},
        }

    active_plans = []
    total_active_interest = 0

    for entry in dedup_rows:
        r = entry["row"]
        base_cycle = r["billing_cycle"]
        k = int(r["cuotas_pendientes"])
        amount = int(r["valor_cuota"])
        is_third = r["tx_type"] == "terceros"
        cid = r["credit_card_id"]
        cname = r["credit_card_name"] or ("Sin tarjeta asignada" if cid is None else f"Tarjeta #{cid}")
        clast4 = r["credit_card_last4"]
        ccolor = r["credit_card_color"] or "#64748b"

        remaining_from_ref = 0
        for offset in range(k):
            ym = add_months(base_cycle, offset)
            if ym >= reference_cycle:
                remaining_from_ref += 1
            if ym in target_set:
                bucket = monthly_map[ym]
                if is_third:
                    # Pass-through CMR: se cobra y se paga el mismo monto; no infla ingresos propios
                    bucket["third_party_total"] += amount
                else:
                    bucket["own_total"] += amount
                    bucket["projected_total"] += amount
                    bucket["projected_balance_no_vars"] -= amount
                    bucket["daily_balance_no_vars"] = round(
                        bucket["projected_balance_no_vars"] / bucket["days_in_month"]
                    )
                    bucket["projected_balance"] -= amount
                bucket["cmr_total"] += amount
                card_bucket = bucket["_by_card"].get(cid)
                if card_bucket is None:
                    card_bucket = {
                        "credit_card_id": cid,
                        "name": cname,
                        "last4": clast4,
                        "color": ccolor,
                        "own_total": 0,
                        "third_party_total": 0,
                        "total": 0,
                    }
                    bucket["_by_card"][cid] = card_bucket
                if is_third:
                    card_bucket["third_party_total"] += amount
                else:
                    card_bucket["own_total"] += amount
                card_bucket["total"] += amount
                bucket["items"].append({
                    "transaction_id": r["id"],
                    "purchase_date": r["purchase_date"],
                    "description": r["description_clean"],
                    "notes": r["notes"],
                    "titular_adicional": r["titular_adicional"],
                    "tx_type": r["tx_type"],
                    "third_party_name": r["third_party_name"],
                    "category_name": r["category_name"],
                    "subcategory_name": r["subcategory_name"],
                    "cuota_actual_en_mes": offset + 1,
                    "cuotas_pendientes_base": k,
                    "valor_cuota": amount,
                    "credit_card_id": cid,
                    "credit_card_name": cname,
                    "credit_card_last4": clast4,
                    "credit_card_color": ccolor,
                })

        if remaining_from_ref > 0:
            fin = estimate_installment_financing(
                monto=int(r["monto"] or 0),
                valor_cuota=amount,
                cuotas_pendientes=k,
                description_raw=r["description_raw"],
                max_seen_cuotas=entry["max_cuotas"],
            )
            if not is_third:
                total_active_interest += fin["interest_total"]
            active_plans.append({
                "id": r["id"],
                "purchase_date": r["purchase_date"],
                "billing_cycle": base_cycle,
                "description": r["description_clean"],
                "notes": r["notes"],
                "titular_adicional": r["titular_adicional"],
                "monto": r["monto"],
                "valor_cuota": amount,
                "cuotas_pendientes": k,
                "tx_type": r["tx_type"],
                "third_party_name": r["third_party_name"],
                "category_name": r["category_name"],
                "subcategory_name": r["subcategory_name"],
                "end_month": add_months(base_cycle, k - 1),
                "total_installments": fin["total_installments"],
                "interest_total": fin["interest_total"],
                "estimated_cae_pct": fin["estimated_cae_pct"],
                "has_interest": fin["has_interest"],
                "credit_card_id": cid,
                "credit_card_name": cname,
                "credit_card_last4": clast4,
                "credit_card_color": ccolor,
            })

    third_party_summary: dict[str, dict] = {}
    first_target_month = target_months[0] if target_months else reference_cycle
    generic_tp_labels = {"", "avance por cobrar", "por cobrar"}
    for p in active_plans:
        if p["tx_type"] == "terceros":
            raw_tp = (p["third_party_name"] or "").strip()
            label = raw_tp or p["description"]
            key = label.lower()
            is_unassigned = raw_tp.lower() in generic_tp_labels
            if key not in third_party_summary:
                third_party_summary[key] = {
                    "name": label,
                    "current_cycle_amount": 0,
                    "next_cycle_amount": 0,
                    "total_remaining": 0,
                    "count": 0,
                    "end_month": p["end_month"],
                    "is_unassigned": is_unassigned,
                }
            entry_tp = third_party_summary[key]
            entry_tp["count"] += 1
            entry_tp["total_remaining"] += p["valor_cuota"] * p["cuotas_pendientes"]
            if p["end_month"] > entry_tp["end_month"]:
                entry_tp["end_month"] = p["end_month"]
            if p["billing_cycle"] <= reference_cycle <= p["end_month"]:
                entry_tp["current_cycle_amount"] += p["valor_cuota"]
            if p["billing_cycle"] <= first_target_month <= p["end_month"]:
                entry_tp["next_cycle_amount"] += p["valor_cuota"]

    for m in target_months:
        by_card_map = monthly_map[m].pop("_by_card", {})
        monthly_map[m]["by_card"] = sorted(
            by_card_map.values(), key=lambda x: x["total"], reverse=True
        )

    by_card_usage = compute_credit_cards_usage(
        conn,
        reference_cycle=reference_cycle,
        credit_card_id=credit_card_id,
        active_plans=active_plans,
        first_target_month=first_target_month,
    )

    no_vars_total_savings = sum(monthly_map[m]["projected_balance_no_vars"] for m in target_months)
    plan_total_savings = no_vars_total_savings - plan_var_sum_horizon
    history_total_savings = no_vars_total_savings - hist_var_sum_horizon

    return {
        "reference_cycle": reference_cycle,
        "credit_card_id": credit_card_id,
        "scenario": active_scenario,
        "months": [monthly_map[m] for m in target_months],
        "by_card": by_card_usage,
        "active_plans": active_plans,
        "total_active_interest": total_active_interest,
        "fixed_expenses": fixed_expenses,
        "fixed_incomes": fixed_incomes,
        "variable_expenses": variable_expenses,
        "active_fixed_total": active_fixed_total,
        "active_fixed_income_total": active_fixed_income_total,
        "active_variable_total": active_variable_total,
        "comparison": {
            "plan_total_savings": plan_total_savings,
            "history_total_savings": history_total_savings,
            "delta_savings": plan_total_savings - history_total_savings,
            "plan_monthly_var": plan_monthly_var,
            "history_monthly_var": history_monthly_var,
        },
        "third_party_summary": sorted(
            third_party_summary.values(), key=lambda x: x["total_remaining"], reverse=True
        ),
    }


def compute_credit_cards_usage(
    conn: sqlite3.Connection,
    reference_cycle: str | None = None,
    credit_card_id: int | None = None,
    active_plans: list[dict] | None = None,
    first_target_month: str | None = None,
) -> list[dict]:
    """
    Calcula el uso de cupo y deuda por cada tarjeta de crédito.
    Si active_plans es None, los obtiene vía build_installment_projections().
    """
    if active_plans is None:
        proj = build_installment_projections(
            conn,
            reference_cycle=reference_cycle,
            months_ahead=1,
            credit_card_id=credit_card_id,
        )
        return proj["by_card"]

    if first_target_month is None:
        first_target_month = add_months(reference_cycle, 1) if reference_cycle else datetime.now().strftime("%Y-%m")

    plans_by_card: dict[int | None, list[dict]] = {}
    for p in active_plans:
        cid = p.get("credit_card_id")
        plans_by_card.setdefault(cid, []).append(p)

    if credit_card_id is not None:
        card_rows = conn.execute(
            "SELECT id, name, bank, last4, credit_limit, color, is_active FROM credit_cards WHERE id = ?",
            (credit_card_id,),
        ).fetchall()
    else:
        card_rows = conn.execute(
            "SELECT id, name, bank, last4, credit_limit, color, is_active FROM credit_cards ORDER BY is_active DESC, id ASC"
        ).fetchall()

    global_latest_row = conn.execute(
        "SELECT MAX(billing_cycle) FROM transactions WHERE account_type = 'credit_cmr'"
    ).fetchone()
    global_latest_cycle = global_latest_row[0] if global_latest_row and global_latest_row[0] else None
    effective_cycle = global_latest_cycle or reference_cycle

    def _card_cycle_1c_ep(cid: int | None, cycle: str) -> tuple[int, int]:
        cid_sql = "AND credit_card_id IS NULL" if cid is None else "AND credit_card_id = ?"
        cid_params: tuple = () if cid is None else (cid,)
        c1 = conn.execute(
            f"""
            SELECT COALESCE(SUM(valor_cuota), 0)
            FROM transactions
            WHERE account_type = 'credit_cmr'
              {cid_sql}
              AND billing_cycle = ?
              AND cuotas_pendientes = 0
              AND tx_type IN ('gasto', 'terceros')
              AND COALESCE(exclude_from_summary, FALSE) = FALSE
            """,
            (*cid_params, cycle),
        ).fetchone()[0]
        ep = conn.execute(
            f"""
            SELECT COALESCE(SUM(ABS(valor_cuota)), 0)
            FROM transactions
            WHERE account_type = 'credit_cmr'
              {cid_sql}
              AND billing_cycle = ?
              AND tx_type = 'pago_anticipado'
              AND COALESCE(categorized_by, '') != 'split_parent'
            """,
            (*cid_params, cycle),
        ).fetchone()[0]
        return int(c1 or 0), int(ep or 0)

    def _card_billed_unpaid_1c(cid: int | None, open_cycle: str) -> int:
        """1c charges of billed cycles (< open_cycle) not yet settled by payments.

        Each older cycle is netted by its own ``pago_anticipado`` rows; remaining
        ``pago_tarjeta`` / ``pago_anticipado`` rows posted in later cycles are applied
        FIFO (oldest cycle first), clamped at 0 per card.
        """
        cid_sql = "AND credit_card_id IS NULL" if cid is None else "AND credit_card_id = ?"
        cid_params: tuple = () if cid is None else (cid,)
        cycles = [
            r[0]
            for r in conn.execute(
                f"""
                SELECT DISTINCT billing_cycle
                FROM transactions
                WHERE account_type = 'credit_cmr'
                  {cid_sql}
                  AND billing_cycle < ?
                  AND cuotas_pendientes = 0
                  AND tx_type IN ('gasto', 'terceros')
                  AND COALESCE(exclude_from_summary, FALSE) = FALSE
                ORDER BY billing_cycle
                """,
                (*cid_params, open_cycle),
            ).fetchall()
            if r[0]
        ]
        if not cycles:
            return 0
        oldest = cycles[0]
        pay_rows = conn.execute(
            f"""
            SELECT billing_cycle, COALESCE(SUM(ABS(valor_cuota)), 0)
            FROM transactions
            WHERE account_type = 'credit_cmr'
              {cid_sql}
              AND billing_cycle >= ?
              AND billing_cycle <= ?
              AND tx_type = 'pago_tarjeta'
              AND COALESCE(categorized_by, '') != 'split_parent'
            GROUP BY billing_cycle
            """,
            (*cid_params, oldest, open_cycle),
        ).fetchall()
        pay_by_cycle = {r[0]: int(r[1] or 0) for r in pay_rows}
        owed: list[tuple[str, int]] = []
        for cyc in cycles:
            c1, ep = _card_cycle_1c_ep(cid, cyc)
            owed.append((cyc, max(0, c1 - ep)))
        rem_pay = dict(pay_by_cycle)
        pay_cycles = sorted(rem_pay)
        total = 0
        for cyc, amount in owed:
            # pago_tarjeta rows posted after the cycle closes (strictly later cycles),
            # consumed FIFO across older owed cycles first.
            rem_owed = amount
            for k in pay_cycles:
                if rem_owed <= 0:
                    break
                if k <= cyc or rem_pay[k] <= 0:
                    continue
                used = min(rem_owed, rem_pay[k])
                rem_pay[k] -= used
                rem_owed -= used
            total += rem_owed
        return total

    def _card_current_cycle_1c_parts(cid: int | None) -> tuple[int, int, int, str | None]:
        """Returns (open-cycle 1c, open-cycle early payments, billed-unpaid 1c, cycle)."""
        card_cycle = effective_cycle
        if not card_cycle:
            return 0, 0, 0, None
        c1, ep = _card_cycle_1c_ep(cid, card_cycle)
        return c1, ep, _card_billed_unpaid_1c(cid, card_cycle), card_cycle

    def _build_entry(
        cid: int | None,
        name: str,
        bank: str,
        last4: str | None,
        color: str,
        is_active: int,
        credit_limit: int,
    ) -> dict:
        card_plans = plans_by_card.get(cid, [])
        own_debt = sum(
            int(p["valor_cuota"]) * int(p["cuotas_pendientes"])
            for p in card_plans
            if p["tx_type"] != "terceros"
        )
        tp_debt = sum(
            int(p["valor_cuota"]) * int(p["cuotas_pendientes"])
            for p in card_plans
            if p["tx_type"] == "terceros"
        )
        inst_rem = own_debt + tp_debt
        next_cycle_inst = sum(
            int(p["valor_cuota"])
            for p in card_plans
            if p["billing_cycle"] <= first_target_month <= p["end_month"]
        )
        raw_1c, ep, billed_unpaid_1c, card_cycle = _card_current_cycle_1c_parts(cid)
        cur_1c = max(0, raw_1c - ep)
        cycle_ref = reference_cycle or card_cycle
        cur_own_inst = sum(
            int(p["valor_cuota"])
            for p in card_plans
            if p["tx_type"] != "terceros"
            and cycle_ref is not None
            and p["billing_cycle"] <= cycle_ref <= p["end_month"]
        )
        # Excess early payments on this card offset its own cycle installments,
        # while per-card clamping prevents overpayment from bleeding into other cards.
        cur_cycle_due = max(0, raw_1c + cur_own_inst - ep) + billed_unpaid_1c
        used = cur_1c + billed_unpaid_1c + inst_rem
        avail = (credit_limit - used) if credit_limit > 0 else None
        util_pct = round((used / credit_limit) * 100, 1) if credit_limit > 0 else 0.0
        return {
            "credit_card_id": cid,
            "name": name,
            "bank": bank,
            "last4": last4,
            "color": color,
            "is_active": int(is_active),
            "credit_limit": credit_limit,
            "current_cycle_1c": cur_1c,
            "billed_unpaid_1c": billed_unpaid_1c,
            "current_cycle_own_installments": cur_own_inst,
            "current_cycle_due": cur_cycle_due,
            "own_installments_debt": own_debt,
            "third_party_installments_debt": tp_debt,
            "installments_remaining": inst_rem,
            "used_limit": used,
            "available_limit": avail,
            "utilization_pct": util_pct,
            "next_cycle_installments": next_cycle_inst,
            "active_plans_count": len(card_plans),
            "period_spent": 0,
        }

    result: list[dict] = []
    for cr in card_rows:
        entry = _build_entry(
            cid=int(cr["id"]),
            name=cr["name"],
            bank=cr["bank"] or "",
            last4=cr["last4"],
            color=cr["color"] or "#ef4444",
            is_active=int(cr["is_active"]),
            credit_limit=int(cr["credit_limit"] or 0),
        )
        if credit_card_id is not None or entry["is_active"] == 1 or entry["used_limit"] > 0 or entry["active_plans_count"] > 0:
            result.append(entry)

    if credit_card_id is None:
        unassigned = _build_entry(
            cid=None,
            name="Sin tarjeta asignada",
            bank="",
            last4=None,
            color="#64748b",
            is_active=1,
            credit_limit=0,
        )
        if unassigned["used_limit"] > 0 or unassigned["active_plans_count"] > 0:
            result.append(unassigned)

    return result


def _summarize_projection_months(months: list[dict]) -> dict:
    if not months:
        return {
            "total_savings": 0,
            "avg_balance": 0,
            "min_balance": 0,
            "min_balance_month": None,
            "deficit_months": 0,
        }
    balances = [int(m["projected_balance"]) for m in months]
    total_savings = sum(balances)
    avg_balance = round(total_savings / len(months))
    min_idx = min(range(len(months)), key=lambda i: balances[i])
    deficit_months = sum(1 for b in balances if b < 0)
    return {
        "total_savings": total_savings,
        "avg_balance": avg_balance,
        "min_balance": balances[min_idx],
        "min_balance_month": months[min_idx]["month"],
        "deficit_months": deficit_months,
    }


def _recompute_card_usage_metrics(card: dict) -> None:
    limit = int(card.get("credit_limit") or 0)
    used = max(0, int(card.get("used_limit") or 0))
    card["used_limit"] = used
    if limit > 0:
        card["available_limit"] = limit - used
        card["utilization_pct"] = round((used / limit) * 100, 1)
        card["over_limit"] = used > limit
    else:
        card["available_limit"] = None
        card["utilization_pct"] = 0.0
        card["over_limit"] = False


def simulate_what_if_projections(
    baseline: dict,
    new_purchases: list[dict] | None = None,
    prepayments: list[dict] | None = None,
) -> dict:
    """
    Simulador stateless y no destructivo ('What-If') sobre el resultado de
    build_installment_projections(). Soporta compras nuevas en cuotas (con o sin
    interés francés) y prepagos totales o parciales de planes activos.
    """
    import copy

    new_purchases = new_purchases or []
    prepayments = prepayments or []

    base_months = baseline.get("months") or []
    sim_months = copy.deepcopy(base_months)
    sim_by_card = copy.deepcopy(baseline.get("by_card") or [])
    for c in sim_by_card:
        c["over_limit"] = bool(int(c.get("credit_limit") or 0) > 0 and int(c.get("used_limit") or 0) > int(c.get("credit_limit") or 0))

    month_map = {m["month"]: m for m in sim_months}
    for m in sim_months:
        m["prepayment_outflow"] = 0
        m["baseline_projected_balance"] = int(m["projected_balance"])

    card_map = {c.get("credit_card_id"): c for c in sim_by_card}
    plans_by_id = {int(p["id"]): p for p in (baseline.get("active_plans") or []) if p.get("id") is not None}

    default_start = sim_months[0]["month"] if sim_months else add_months(baseline.get("reference_cycle") or "2026-01", 1)

    total_new_debt = 0
    interest_added = 0
    new_purchase_effects: list[dict] = []

    for idx, np in enumerate(new_purchases):
        label = str(np.get("label") or f"Compra simulada #{idx + 1}").strip()
        principal = int(np["total_amount"])
        n = int(np["installments"])
        rate_pct = float(np.get("monthly_interest_rate_pct") or 0.0)
        start_ym = (np.get("start_month") or default_start).strip()
        cid = np.get("credit_card_id")
        card_info = card_map.get(cid)
        cname = card_info["name"] if card_info else ("Sin tarjeta" if cid is None else f"Tarjeta #{cid}")
        ccolor = card_info["color"] if card_info else "#8b5cf6"
        clast4 = card_info.get("last4") if card_info else None

        if rate_pct > 0.0:
            r = rate_pct / 100.0
            quota = round(principal * r / (1.0 - (1.0 + r) ** (-n)))
            total_paid = quota * n
            p_interest = max(0, total_paid - principal)
        else:
            quota = round(principal / n)
            total_paid = principal
            p_interest = 0

        total_new_debt += total_paid
        interest_added += p_interest

        for k in range(n):
            ym = add_months(start_ym, k)
            if rate_pct == 0.0 and k == n - 1:
                inst_amt = max(1, principal - quota * (n - 1))
            else:
                inst_amt = quota

            bucket = month_map.get(ym)
            if bucket is not None:
                bucket["own_total"] += inst_amt
                bucket["cmr_total"] += inst_amt
                bucket["projected_total"] += inst_amt
                bucket["projected_balance_no_vars"] -= inst_amt
                bucket["daily_balance_no_vars"] = round(
                    bucket["projected_balance_no_vars"] / max(1, int(bucket.get("days_in_month") or 30))
                )
                bucket["projected_balance"] -= inst_amt
                bucket["items"].append({
                    "transaction_id": -(idx + 1),
                    "purchase_date": f"{start_ym}-01",
                    "description": label,
                    "notes": "Simulación What-If",
                    "titular_adicional": "Titular",
                    "tx_type": "gasto",
                    "third_party_name": None,
                    "category_name": "Simulación",
                    "subcategory_name": None,
                    "cuota_actual_en_mes": k + 1,
                    "cuotas_pendientes_base": n,
                    "valor_cuota": inst_amt,
                    "credit_card_id": cid,
                    "credit_card_name": cname,
                    "credit_card_last4": clast4,
                    "credit_card_color": ccolor,
                    "is_simulated": True,
                })

        if card_info is not None:
            card_info["used_limit"] = int(card_info.get("used_limit") or 0) + principal
            card_info["own_installments_debt"] = int(card_info.get("own_installments_debt") or 0) + total_paid
            card_info["installments_remaining"] = int(card_info.get("installments_remaining") or 0) + total_paid
            _recompute_card_usage_metrics(card_info)

        new_purchase_effects.append({
            "label": label,
            "total_amount": principal,
            "installments": n,
            "start_month": start_ym,
            "monthly_quota": quota,
            "total_paid": total_paid,
            "interest_added": p_interest,
            "credit_card_id": cid,
        })

    total_prepaid = 0
    interest_saved = 0
    prepayment_effects: list[dict] = []

    for pp in prepayments:
        tx_id = int(pp["transaction_id"])
        plan = plans_by_id.get(tx_id)
        if plan is None:
            continue

        prepay_ym = str(pp["prepay_month"]).strip()
        mode = pp.get("mode") or "full"
        valor_cuota = int(plan["valor_cuota"])
        is_third = plan.get("tx_type") == "terceros"
        cid = plan.get("credit_card_id")
        card_info = card_map.get(cid)

        # Meses restantes del plan desde prepay_ym en adelante
        start_plan_ym = max(prepay_ym, str(plan["billing_cycle"]))
        end_plan_ym = str(plan["end_month"])
        remaining_months: list[str] = []
        if start_plan_ym <= end_plan_ym:
            cur_ym = start_plan_ym
            for _ in range(120):
                remaining_months.append(cur_ym)
                if cur_ym >= end_plan_ym:
                    break
                cur_ym = add_months(cur_ym, 1)

        if not remaining_months:
            continue

        if mode == "full":
            k_rem = len(remaining_months)
            payoff = k_rem * valor_cuota
            total_inst = max(1, int(plan.get("total_installments") or k_rem))
            saved_int = round(int(plan.get("interest_total") or 0) * (k_rem / total_inst))

            for ym in remaining_months:
                bucket = month_map.get(ym)
                if bucket is None:
                    continue
                for it in bucket["items"]:
                    if it.get("transaction_id") == tx_id and not it.get("is_simulated"):
                        amt = int(it["valor_cuota"])
                        it["valor_cuota"] = 0
                        it["is_prepaid"] = True
                        bucket["cmr_total"] = max(0, bucket["cmr_total"] - amt)
                        if is_third:
                            bucket["third_party_total"] = max(0, bucket["third_party_total"] - amt)
                        else:
                            bucket["own_total"] = max(0, bucket["own_total"] - amt)
                            bucket["projected_total"] = max(0, bucket["projected_total"] - amt)
                            bucket["projected_balance_no_vars"] += amt
                            bucket["daily_balance_no_vars"] = round(
                                bucket["projected_balance_no_vars"] / max(1, int(bucket.get("days_in_month") or 30))
                            )
                            bucket["projected_balance"] += amt

            prepay_bucket = month_map.get(prepay_ym)
            if prepay_bucket is not None:
                prepay_bucket["prepayment_outflow"] += payoff
                prepay_bucket["projected_balance_no_vars"] -= payoff
                prepay_bucket["daily_balance_no_vars"] = round(
                    prepay_bucket["projected_balance_no_vars"] / max(1, int(prepay_bucket.get("days_in_month") or 30))
                )
                prepay_bucket["projected_balance"] -= payoff

            if card_info is not None:
                card_info["used_limit"] = max(0, int(card_info.get("used_limit") or 0) - payoff)
                if is_third:
                    card_info["third_party_installments_debt"] = max(0, int(card_info.get("third_party_installments_debt") or 0) - payoff)
                else:
                    card_info["own_installments_debt"] = max(0, int(card_info.get("own_installments_debt") or 0) - payoff)
                card_info["installments_remaining"] = max(0, int(card_info.get("installments_remaining") or 0) - payoff)
                _recompute_card_usage_metrics(card_info)

            total_prepaid += payoff
            interest_saved += saved_int
            prepayment_effects.append({
                "transaction_id": tx_id,
                "description": plan.get("description"),
                "mode": "full",
                "prepay_month": prepay_ym,
                "amount_prepaid": payoff,
                "months_saved": k_rem,
                "freed_monthly_cashflow": valor_cuota,
                "interest_saved": saved_int,
            })
        else:
            extra = int(pp.get("extra_amount") or 0)
            if extra <= 0:
                continue
            rem_extra = extra
            months_saved = 0
            applied_total = 0

            # Recortar desde la última cuota hacia atrás
            for ym in reversed(remaining_months):
                if rem_extra <= 0:
                    break
                bucket = month_map.get(ym)
                cut_here = min(rem_extra, valor_cuota)
                if cut_here >= valor_cuota:
                    months_saved += 1
                rem_extra -= cut_here
                applied_total += cut_here
                if bucket is None:
                    continue
                for it in bucket["items"]:
                    if it.get("transaction_id") == tx_id and not it.get("is_simulated"):
                        amt = min(cut_here, int(it["valor_cuota"]))
                        it["valor_cuota"] = max(0, int(it["valor_cuota"]) - amt)
                        if it["valor_cuota"] == 0:
                            it["is_prepaid"] = True
                        bucket["cmr_total"] = max(0, bucket["cmr_total"] - amt)
                        if is_third:
                            bucket["third_party_total"] = max(0, bucket["third_party_total"] - amt)
                        else:
                            bucket["own_total"] = max(0, bucket["own_total"] - amt)
                            bucket["projected_total"] = max(0, bucket["projected_total"] - amt)
                            bucket["projected_balance_no_vars"] += amt
                            bucket["daily_balance_no_vars"] = round(
                                bucket["projected_balance_no_vars"] / max(1, int(bucket.get("days_in_month") or 30))
                            )
                            bucket["projected_balance"] += amt

            prepay_bucket = month_map.get(prepay_ym)
            if prepay_bucket is not None:
                prepay_bucket["prepayment_outflow"] += extra
                prepay_bucket["projected_balance_no_vars"] -= extra
                prepay_bucket["daily_balance_no_vars"] = round(
                    prepay_bucket["projected_balance_no_vars"] / max(1, int(prepay_bucket.get("days_in_month") or 30))
                )
                prepay_bucket["projected_balance"] -= extra

            if card_info is not None:
                card_info["used_limit"] = max(0, int(card_info.get("used_limit") or 0) - applied_total)
                if is_third:
                    card_info["third_party_installments_debt"] = max(0, int(card_info.get("third_party_installments_debt") or 0) - applied_total)
                else:
                    card_info["own_installments_debt"] = max(0, int(card_info.get("own_installments_debt") or 0) - applied_total)
                card_info["installments_remaining"] = max(0, int(card_info.get("installments_remaining") or 0) - applied_total)
                _recompute_card_usage_metrics(card_info)

            total_inst = max(1, int(plan.get("total_installments") or len(remaining_months)))
            saved_int = round(int(plan.get("interest_total") or 0) * (months_saved / total_inst))
            total_prepaid += extra
            interest_saved += saved_int
            prepayment_effects.append({
                "transaction_id": tx_id,
                "description": plan.get("description"),
                "mode": "partial",
                "prepay_month": prepay_ym,
                "amount_prepaid": extra,
                "months_saved": months_saved,
                "freed_monthly_cashflow": valor_cuota if months_saved > 0 else 0,
                "interest_saved": saved_int,
            })

    for m in sim_months:
        m["delta_balance"] = int(m["projected_balance"]) - int(m["baseline_projected_balance"])

    baseline_summary = _summarize_projection_months(base_months)
    simulated_summary = _summarize_projection_months(sim_months)

    baseline_months_light = [
        {
            "month": m["month"],
            "projected_balance": int(m["projected_balance"]),
            "projected_total": int(m["projected_total"]),
            "own_total": int(m["own_total"]),
        }
        for m in base_months
    ]

    return {
        "reference_cycle": baseline.get("reference_cycle"),
        "credit_card_id": baseline.get("credit_card_id"),
        "scenario": baseline.get("scenario"),
        "baseline_summary": baseline_summary,
        "simulated_summary": simulated_summary,
        "delta": {
            "total_savings": simulated_summary["total_savings"] - baseline_summary["total_savings"],
            "avg_balance": simulated_summary["avg_balance"] - baseline_summary["avg_balance"],
            "total_new_debt": total_new_debt,
            "total_prepaid": total_prepaid,
            "interest_added": interest_added,
            "interest_saved": interest_saved,
        },
        "months": sim_months,
        "baseline_months": baseline_months_light,
        "by_card": sim_by_card,
        "new_purchase_effects": new_purchase_effects,
        "prepayment_effects": prepayment_effects,
    }

