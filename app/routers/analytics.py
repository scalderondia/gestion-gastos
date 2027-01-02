from __future__ import annotations

import calendar as _cal
from collections import defaultdict
from datetime import date as _date, datetime as _dt
import re as _re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.analytics import (
    compute_bank_accounts_balances,
    compute_month_pacing,
    compute_net_worth,
    compute_wallet_balance,
    delete_net_worth_snapshot,
    ensure_current_month_net_worth_snapshot,
    list_net_worth_snapshots,
    upsert_net_worth_snapshot,
)
from app.auth import require_auth
from app.db_runtime import get_tenant_user_id, runtime_conn
from app.helpers import (
    _has_fixed_psicologo,
    _read_settings,
    _resolve_credit_card_id,
)
from app.projections import (
    FUTURE_SUMMARY_MONTHS,
    _applies_to_month,
    add_months,
    build_installment_projections,
    compute_credit_cards_usage,
    get_plan_variable_expenses,
)
from app.schemas import AccountFilter, NetWorthSnapshotCreate

router = APIRouter(tags=["analytics"], dependencies=[Depends(require_auth)])


def _get_duplicate_installment_ids_for_monto(conn) -> set[int]:
    """
    En modo 'Compra Total' (amount_mode='monto'), una compra CMR en cuotas aparece
    repetida en cada ciclo facturado con el mismo monto total.
    Devuelve los IDs de las apariciones repetidas (ciclos posteriores al primero)
    para evitar contar el monto total de la misma compra múltiples veces.
    """
    rows = conn.execute(
        """
        SELECT id, billing_cycle, purchase_date, titular_adicional,
               monto, valor_cuota, cuotas_pendientes, credit_card_id
        FROM transactions
        WHERE account_type = 'credit_cmr'
          AND tx_type NOT IN ('pago_tarjeta', 'pago_anticipado')
          AND COALESCE(categorized_by, '') != 'split_parent'
          AND (cuotas_pendientes >= 1 OR ABS(monto - ABS(valor_cuota)) > 10)
          AND EXISTS (
              SELECT 1 FROM transactions o
              WHERE o.account_type = 'credit_cmr'
                AND o.id != transactions.id
                AND o.billing_cycle != transactions.billing_cycle
                AND COALESCE(o.monto, 0) = COALESCE(transactions.monto, 0)
                AND (
                    o.credit_card_id = transactions.credit_card_id
                    OR (o.credit_card_id IS NULL AND transactions.credit_card_id IS NULL)
                )
          )
        ORDER BY billing_cycle ASC, id ASC
        """
    ).fetchall()

    groups: list[dict] = []
    skip_ids: set[int] = set()
    for r in rows:
        try:
            d = _date.fromisoformat(r["purchase_date"])
        except (ValueError, TypeError):
            continue
        m_val = int(r["monto"] or 0)
        vc_val = int(r["valor_cuota"] or 0)
        cid_val = r["credit_card_id"]
        matched = None
        for g in groups:
            if (
                g["credit_card_id"] == cid_val
                and r["billing_cycle"] not in g["cycles"]
                and g["monto"] == m_val
                and g["titular"] == r["titular_adicional"]
                and abs(g["valor_cuota"] - vc_val) <= 10
                and abs((d - g["purchase_date"]).days) <= 35
            ):
                matched = g
                break
        if matched is not None:
            matched["cycles"].add(r["billing_cycle"])
            skip_ids.add(int(r["id"]))
        else:
            groups.append({
                "credit_card_id": cid_val,
                "cycles": {r["billing_cycle"]},
                "purchase_date": d,
                "monto": m_val,
                "valor_cuota": vc_val,
                "titular": r["titular_adicional"],
            })
    return skip_ids


@router.get("/api/analytics/summary")
def analytics_summary(
    month: str | None = None,
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    amount_mode: Literal["valor_cuota", "monto"] = "valor_cuota",
    titular: Literal["all", "Titular", "Adicional"] = "all",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    month_col = "t.billing_cycle" if month_mode == "billing_cycle" else "t.purchase_month"
    amount_col = (
        "t.valor_cuota"
        if amount_mode == "valor_cuota"
        else "CASE WHEN t.valor_cuota < 0 AND t.monto > 0 THEN -t.monto ELSE t.monto END"
    )
    acct_sql = "" if account_type == "all" else " AND t.account_type = ?"
    acct_params: list = [] if account_type == "all" else [account_type]
    if credit_card_id is not None:
        acct_sql += " AND t.credit_card_id = ?"
        acct_params.append(credit_card_id)
    if bank_account_id is not None:
        acct_sql += " AND t.bank_account_id = ?"
        acct_params.append(bank_account_id)

    with runtime_conn(tenant_id) as conn:
        months_rows = conn.execute(
            f"SELECT DISTINCT {month_col} AS m FROM transactions t WHERE 1=1{acct_sql} ORDER BY m DESC",
            acct_params,
        ).fetchall()
        db_months = [r["m"] for r in months_rows if r["m"]]

        current_ym = _dt.now().strftime("%Y-%m")
        future_months = {add_months(current_ym, i) for i in range(1, FUTURE_SUMMARY_MONTHS + 1)}

        if db_months:
            available_months = sorted(set(db_months) | {current_ym} | future_months, reverse=True)
        else:
            available_months = []

        if month and month != "latest":
            selected_month = month
            if available_months and selected_month not in available_months:
                available_months.append(selected_month)
                available_months.sort(reverse=True)
        elif db_months:
            if current_ym in db_months:
                selected_month = current_ym
            else:
                past_or_cur = [m for m in db_months if m <= current_ym]
                selected_month = past_or_cur[0] if past_or_cur else db_months[0]
        else:
            selected_month = None

        categories = conn.execute(
            "SELECT * FROM categories ORDER BY sort_order ASC, id ASC"
        ).fetchall()

        if not selected_month:
            return {
                "available_months": [],
                "selected_month": None,
                "current_month": current_ym,
                "kpis": {
                    "own_spent": 0,
                    "credit_spent": 0,
                    "debit_spent": 0,
                    "income_total": 0,
                    "transfers_total": 0,
                    "total_budget": sum(c["monthly_budget"] for c in categories),
                    "third_party_total": 0,
                    "payments_total": 0,
                    "early_payments_total": 0,
                    "ignored_credit_total": 0,
                    "ignored_count": 0,
                    "uncategorized_count": 0,
                    "titular_spent": 0,
                    "adicional_spent": 0,
                    "tx_count": 0,
                    "pending_reconciliations_count": int(
                        conn.execute(
                            "SELECT COUNT(*) FROM transaction_reconciliations WHERE status = 'suggested'"
                        ).fetchone()[0]
                    ),
                },
                "by_category": [],
                "income_by_category": [],
                "income_items": [],
                "monthly_history": [],
                "top_expenses": [],
                "credit_cards_breakdown": [],
            }

        skip_monto_ids: set[int] = (
            _get_duplicate_installment_ids_for_monto(conn) if amount_mode == "monto" else set()
        )

        titular_sql = ""
        params_month: list = [selected_month]
        if titular in ("Titular", "Adicional"):
            titular_sql = " AND t.titular_adicional = ?"
            params_month.append(titular)
        params_month.extend(acct_params)

        tx_rows = conn.execute(
            f"""
            SELECT
                t.*,
                {amount_col} AS effective_amount,
                c.name AS category_name,
                c.color AS category_color,
                s.name AS subcategory_name
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            WHERE {month_col} = ? {titular_sql} {acct_sql}
              AND COALESCE(t.categorized_by, '') != 'split_parent'
            """,
            params_month,
        ).fetchall()
        if skip_monto_ids:
            tx_rows = [r for r in tx_rows if int(r["id"]) not in skip_monto_ids]

        own_spent = 0
        credit_spent = 0
        debit_spent = 0
        income_total = 0
        transfers_total = 0
        savings_in_total = 0
        savings_out_total = 0
        self_transfers_total = 0
        isapre_reimbursements_total = 0
        third_party_total = 0
        payments_total = 0
        early_payments_total = 0
        ignored_credit_total = 0
        ignored_count = 0
        uncategorized_count = 0
        titular_spent = 0
        adicional_spent = 0
        own_count = 0

        cat_totals: dict[int | None, int] = defaultdict(int)
        cat_totals_1c: dict[int | None, int] = defaultdict(int)
        cat_totals_inst: dict[int | None, int] = defaultdict(int)
        cat_fixed_excluded: dict[int | None, int] = defaultdict(int)
        cat_counts: dict[int | None, int] = defaultdict(int)
        cat_counts_1c: dict[int | None, int] = defaultdict(int)
        cat_counts_budget: dict[int | None, int] = defaultdict(int)
        sub_totals: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_totals_1c: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_totals_budget: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_totals_inst: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_totals_fixed_excl: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_counts: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_counts_1c: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_counts_budget: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_counts_inst: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        sub_counts_fixed_excl: dict[int | None, dict[tuple[int | None, str], int]] = defaultdict(lambda: defaultdict(int))
        own_list: list[dict] = []
        income_groups: dict[str, dict] = {}
        income_items: list[dict] = []

        has_fixed_psicologo = _has_fixed_psicologo(conn)

        row_ids_in_scope = {int(r["id"]) for r in tx_rows}
        confirmed_rec_rows = conn.execute(
            """
            SELECT source_tx_id, target_tx_id, kind
            FROM transaction_reconciliations
            WHERE status = 'confirmed'
            """
        ).fetchall()
        dedup_payment_target_ids: set[int] = set()
        dedup_transfer_target_ids: set[int] = set()
        if account_type == "all":
            for rr in confirmed_rec_rows:
                s_id = int(rr["source_tx_id"])
                t_id = int(rr["target_tx_id"])
                if t_id not in row_ids_in_scope:
                    continue
                if rr["kind"] == "card_payment":
                    # Pagos inter-ciclo: la pata destino se descarta aunque el origen caiga en otro mes.
                    dedup_payment_target_ids.add(t_id)
                elif rr["kind"] == "internal_transfer" and s_id in row_ids_in_scope:
                    dedup_transfer_target_ids.add(t_id)

        for r in tx_rows:
            if r["exclude_from_summary"]:
                if r["tx_type"] in ("gasto", "terceros"):
                    ignored_count += 1
                    if r["account_type"] == "credit_cmr":
                        ignored_credit_total += int(r["effective_amount"])
                elif r["tx_type"] == "pago_anticipado" and r["account_type"] == "credit_cmr":
                    early_payments_total += abs(int(r["valor_cuota"]))
                continue
            if r["tx_type"] == "pago_tarjeta":
                if int(r["id"]) not in dedup_payment_target_ids:
                    payments_total += abs(int(r["valor_cuota"]))
                continue
            if r["tx_type"] == "pago_anticipado":
                amt_ep = abs(int(r["valor_cuota"]))
                if int(r["id"]) not in dedup_payment_target_ids:
                    payments_total += amt_ep
                if r["account_type"] == "credit_cmr":
                    early_payments_total += amt_ep
                continue
            if r["tx_type"] == "terceros":
                third_party_total += int(r["effective_amount"])
                continue
            if r["tx_type"] == "traspaso_propio":
                if int(r["id"]) not in dedup_transfer_target_ids:
                    self_transfers_total += abs(int(r["effective_amount"]))
                continue
            if r["tx_type"] == "ahorro_inversion":
                amt_sav = abs(int(r["effective_amount"]))
                if r["is_income"]:
                    savings_out_total += amt_sav
                else:
                    savings_in_total += amt_sav
                continue
            if r["tx_type"] == "ingreso":
                amt_inc = int(r["effective_amount"])
                income_total += amt_inc
                cat_lbl = r["category_name"] or "Ingresos"
                sub_lbl = r["subcategory_name"] or "Sin clasificar"
                if "isapre" in sub_lbl.lower() or "reembolso" in sub_lbl.lower() or "isapre" in (r["description_clean"] or "").lower():
                    isapre_reimbursements_total += amt_inc
                g_key = f"{r['category_id']}:{r['subcategory_id']}"
                if g_key not in income_groups:
                    income_groups[g_key] = {
                        "label": f"{cat_lbl} / {sub_lbl}",
                        "category_id": r["category_id"],
                        "subcategory_id": r["subcategory_id"],
                        "category_name": cat_lbl,
                        "subcategory_name": sub_lbl,
                        "color": r["category_color"] or "#059669",
                        "amount": 0,
                        "count": 0,
                    }
                income_groups[g_key]["amount"] += amt_inc
                income_groups[g_key]["count"] += 1
                income_items.append({
                    "id": r["id"],
                    "purchase_date": r["purchase_date"],
                    "description": r["description_clean"],
                    "amount": amt_inc,
                    "category_name": cat_lbl,
                    "subcategory_name": sub_lbl,
                })
                continue
            if r["tx_type"] == "transferencia":
                transfers_total += int(r["effective_amount"])
                if r["account_type"] not in ("debit_checking", "mercado_pago", "cash") or r["is_income"]:
                    continue
                # Transferencia saliente de débito sin regla: cuenta como gasto propio.

            amt = int(r["effective_amount"])
            own_spent += amt
            if r["account_type"] in ("debit_checking", "mercado_pago", "cash"):
                debit_spent += amt
            else:
                credit_spent += amt
            own_count += 1
            if r["titular_adicional"] == "Adicional":
                adicional_spent += amt
            else:
                titular_spent += amt

            if r["categorized_by"] == "uncategorized" or r["category_id"] is None:
                uncategorized_count += 1

            cid = r["category_id"]
            is_inst = int(r["cuotas_pendientes"] or 0) > 0
            sub_low = (r["subcategory_name"] or "").lower()
            is_fixed_psico = (
                has_fixed_psicologo
                and not is_inst
                and (r["category_name"] or "") == "Salud"
                and ("psicolog" in sub_low or "psicólog" in sub_low)
            )
            cat_totals[cid] += amt
            cat_counts[cid] += 1
            if is_inst:
                cat_totals_inst[cid] += amt
            else:
                cat_totals_1c[cid] += amt
                cat_counts_1c[cid] += 1
                if is_fixed_psico:
                    cat_fixed_excluded[cid] += amt
                else:
                    cat_counts_budget[cid] += 1
            sub_key = (r["subcategory_id"], r["subcategory_name"] or "Sin subcategoría")
            sub_totals[cid][sub_key] += amt
            sub_counts[cid][sub_key] += 1
            if is_inst:
                sub_totals_inst[cid][sub_key] += amt
                sub_counts_inst[cid][sub_key] += 1
            else:
                sub_totals_1c[cid][sub_key] += amt
                sub_counts_1c[cid][sub_key] += 1
                if is_fixed_psico:
                    sub_totals_fixed_excl[cid][sub_key] += amt
                    sub_counts_fixed_excl[cid][sub_key] += 1
                else:
                    sub_totals_budget[cid][sub_key] += amt
                    sub_counts_budget[cid][sub_key] += 1

            own_list.append({
                "id": r["id"],
                "account_type": r["account_type"],
                "purchase_date": r["purchase_date"],
                "description": r["description_clean"],
                "titular_adicional": r["titular_adicional"],
                "amount": amt,
                "cuotas_pendientes": r["cuotas_pendientes"],
                "category_id": r["category_id"],
                "category_name": r["category_name"] or "Sin categorizar",
                "category_color": r["category_color"] or "#94a3b8",
                "subcategory_id": r["subcategory_id"],
                "subcategory_name": r["subcategory_name"],
                "notes": r["notes"],
            })

        pacing = compute_month_pacing(selected_month)
        month_overrides = {
            int(r["category_id"]): int(r["budget"])
            for r in conn.execute(
                "SELECT category_id, budget FROM monthly_category_budgets WHERE month = ?",
                (selected_month,),
            ).fetchall()
        }
        by_category = []
        cat_by_name: dict[str, dict] = {}
        for c in categories:
            cid = c["id"]
            spent = cat_totals.get(cid, 0)
            spent_1c = cat_totals_1c.get(cid, 0)
            spent_inst = cat_totals_inst.get(cid, 0)
            fixed_excl = cat_fixed_excluded.get(cid, 0)
            spent_budget = max(0, spent_1c - fixed_excl)
            base_budget = int(c["monthly_budget"])
            has_override = cid in month_overrides
            budget = month_overrides.get(cid, base_budget)
            cat_entry = {
                "category_id": cid,
                "name": c["name"],
                "color": c["color"],
                "spent": spent,
                "spent_1c": spent_1c,
                "spent_installments": spent_inst,
                "spent_budget": spent_budget,
                "spent_fixed_excluded": fixed_excl,
                "budget": budget,
                "base_budget": base_budget,
                "has_monthly_override": has_override,
            }
            cat_by_name[c["name"]] = cat_entry
            if spent == 0 and budget == 0:
                continue
            subs_list = [
                {
                    "subcategory_id": s_id,
                    "name": s_name,
                    "spent": s_amt,
                    "spent_1c": sub_totals_1c[cid].get((s_id, s_name), 0),
                    "spent_budget": sub_totals_budget[cid].get((s_id, s_name), 0),
                    "spent_installments": sub_totals_inst[cid].get((s_id, s_name), 0),
                    "spent_fixed_excluded": sub_totals_fixed_excl[cid].get((s_id, s_name), 0),
                    "count": sub_counts[cid][(s_id, s_name)],
                    "count_1c": sub_counts_1c[cid].get((s_id, s_name), 0),
                    "count_budget": sub_counts_budget[cid].get((s_id, s_name), 0),
                    "count_installments": sub_counts_inst[cid].get((s_id, s_name), 0),
                    "count_fixed_excluded": sub_counts_fixed_excl[cid].get((s_id, s_name), 0),
                }
                for (s_id, s_name), s_amt in sorted(sub_totals.get(cid, {}).items(), key=lambda x: x[1], reverse=True)
            ]
            projected_end = None
            projected_end_1c = None
            if pacing and pacing["can_project"] and budget > 0:
                if spent > 0:
                    projected_end = round(spent / (pacing["elapsed_pct"] / 100.0))
                if spent_budget > 0:
                    projected_end_1c = round(spent_budget / (pacing["elapsed_pct"] / 100.0))
            isapre_reimb = isapre_reimbursements_total if c["name"] == "Salud" else 0
            by_category.append({
                "category_id": cid,
                "name": c["name"],
                "color": c["color"],
                "spent": spent,
                "spent_1c": spent_1c,
                "spent_installments": spent_inst,
                "spent_budget": spent_budget,
                "spent_fixed_excluded": fixed_excl,
                "budget": budget,
                "base_budget": base_budget,
                "has_monthly_override": has_override,
                "remaining": budget - spent,
                "remaining_1c": budget - spent_budget,
                "pct_used": round((spent / budget) * 100, 1) if budget > 0 else None,
                "pct_used_1c": round((spent_budget / budget) * 100, 1) if budget > 0 else None,
                "projected_month_end": projected_end,
                "projected_month_end_1c": projected_end_1c,
                "isapre_reimbursement": isapre_reimb,
                "net_spent": max(0, spent - isapre_reimb) if isapre_reimb > 0 else spent,
                "count": cat_counts.get(cid, 0),
                "count_1c": cat_counts_1c.get(cid, 0),
                "count_budget": cat_counts_budget.get(cid, 0),
                "subcategories": subs_list,
            })

        if cat_totals.get(None, 0) > 0:
            by_category.append({
                "category_id": None,
                "name": "Sin categorizar",
                "color": "#94a3b8",
                "spent": cat_totals[None],
                "spent_1c": cat_totals_1c.get(None, 0),
                "spent_installments": cat_totals_inst.get(None, 0),
                "spent_budget": cat_totals_1c.get(None, 0),
                "spent_fixed_excluded": 0,
                "budget": 0,
                "remaining": -cat_totals[None],
                "remaining_1c": -cat_totals_1c.get(None, 0),
                "pct_used": None,
                "pct_used_1c": None,
                "count": cat_counts[None],
                "count_1c": cat_counts_1c.get(None, 0),
                "count_budget": cat_counts_budget.get(None, 0),
                "subcategories": [],
            })

        by_category.sort(key=lambda x: x["spent"], reverse=True)

        # Indicador de cómo va el mes (variables estimados vs gasto real 1 cuota del mes)
        today_dt = _dt.now()
        current_ym_now = today_dt.strftime("%Y-%m")
        month_forecast = None
        if selected_month and len(selected_month) == 7 and "-" in selected_month:
            try:
                fy, fm = map(int, selected_month.split("-"))
                days_in_m = _cal.monthrange(fy, fm)[1]
            except ValueError:
                days_in_m = 30
            is_cur_m = selected_month == current_ym_now
            is_future_m = selected_month > current_ym_now
            if is_cur_m:
                day_of_m = today_dt.day
                days_rem = max(1, days_in_m - day_of_m + 1)
            elif is_future_m:
                day_of_m = 0
                days_rem = days_in_m
            else:
                day_of_m = days_in_m
                days_rem = 0

            # Unificado: base desde categorías con monthly_budget > 0 + estacionales/extras activos en fixed_expenses
            plan_vars = get_plan_variable_expenses(conn)
            cat_names_set = set(cat_by_name.keys())

            def _map_var_cat(vname: str) -> str | None:
                if vname in cat_names_set:
                    return vname
                low = vname.strip().lower()
                if low.startswith("auto"):
                    return "Auto" if "Auto" in cat_names_set else None
                if low.startswith("salud"):
                    return "Salud" if "Salud" in cat_names_set else None
                if "vacaciones" in low or "viaje" in low:
                    return "Viajes / Vacaciones" if "Viajes / Vacaciones" in cat_names_set else None
                if "mascota" in low:
                    return "Mascotas" if "Mascotas" in cat_names_set else None
                for cn in cat_names_set:
                    if cn.lower() == low:
                        return cn
                return None

            var_grouped: dict[str, dict] = {}
            for vd in plan_vars:
                if not _applies_to_month(vd, selected_month):
                    continue
                mapped = vd["name"] if vd.get("source") == "category_budget" else _map_var_cat(vd["name"])
                key = mapped or vd["name"]
                if key not in var_grouped:
                    meta = cat_by_name.get(mapped) if mapped else None
                    var_grouped[key] = {
                        "name": mapped or vd["name"],
                        "category_id": vd.get("category_id") if vd.get("category_id") is not None else (meta["category_id"] if meta else None),
                        "color": meta["color"] if meta else (vd.get("color") or "#64748b"),
                        "estimated": 0,
                        "spent": meta["spent_budget"] if meta else 0,
                        "installments": meta["spent_installments"] if meta else 0,
                    }
                var_grouped[key]["estimated"] += int(vd["amount"] or 0)

            for c_meta in cat_by_name.values():
                cid = c_meta["category_id"]
                if cid in month_overrides and month_overrides[cid] > 0 and c_meta["name"] not in var_grouped:
                    var_grouped[c_meta["name"]] = {
                        "name": c_meta["name"],
                        "category_id": cid,
                        "color": c_meta["color"],
                        "estimated": 0,
                        "spent": c_meta["spent_budget"],
                        "installments": c_meta["spent_installments"],
                    }

            forecast_cats = []
            for entry in var_grouped.values():
                cid = entry["category_id"]
                has_ov = cid is not None and cid in month_overrides
                est = month_overrides[cid] if has_ov else entry["estimated"]
                sp = entry["spent"]
                rem = max(0, est - sp)
                over = max(0, sp - est)
                pct = round((sp / est) * 100, 1) if est > 0 else 0.0
                forecast_cats.append({
                    **entry,
                    "estimated": est,
                    "base_estimated": entry["estimated"],
                    "has_monthly_override": has_ov,
                    "remaining": rem,
                    "overspent": over,
                    "pct": pct,
                })
            forecast_cats.sort(key=lambda x: (-x["remaining"], -x["estimated"]))

            month_forecast = {
                "month": selected_month,
                "is_current_month": is_cur_m,
                "is_future_month": is_future_m,
                "day_of_month": day_of_m,
                "days_in_month": days_in_m,
                "days_remaining": days_rem,
                "estimated_total": sum(x["estimated"] for x in forecast_cats),
                "spent_total": sum(x["spent"] for x in forecast_cats),
                "remaining_total": sum(x["remaining"] for x in forecast_cats),
                "overspent_total": sum(x["overspent"] for x in forecast_cats),
                "uncategorized_1c": cat_totals_1c.get(None, 0),
                "categories": forecast_cats,
            }

        # Histórico mensual (todos los meses cargados en la BD)
        hist_params: list = []
        hist_titular_sql = ""
        if titular in ("Titular", "Adicional"):
            hist_titular_sql = " AND t.titular_adicional = ?"
            hist_params.append(titular)
        hist_params.extend(acct_params)
        hist_skip_sql = ""
        if skip_monto_ids:
            placeholders = ",".join("?" for _ in skip_monto_ids)
            hist_skip_sql = f" AND t.id NOT IN ({placeholders})"
            hist_params.extend(skip_monto_ids)

        hist_rows = conn.execute(
            f"""
            SELECT
                {month_col} AS m,
                t.tx_type,
                t.account_type,
                SUM({amount_col}) AS total
            FROM transactions t
            WHERE t.tx_type NOT IN ('pago_tarjeta', 'pago_anticipado')
              AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
              {hist_titular_sql} {acct_sql} {hist_skip_sql}
            GROUP BY m, t.tx_type, t.account_type
            ORDER BY m ASC
            """,
            hist_params,
        ).fetchall()

        hist_map: dict[str, dict] = {}
        for hr in hist_rows:
            m = hr["m"]
            if m not in hist_map:
                hist_map[m] = {
                    "month": m,
                    "own_spent": 0,
                    "credit_spent": 0,
                    "debit_spent": 0,
                    "income_total": 0,
                    "third_party_total": 0,
                }
            val = int(hr["total"] or 0)
            if hr["tx_type"] == "terceros":
                hist_map[m]["third_party_total"] += val
            elif hr["tx_type"] == "ingreso":
                hist_map[m]["income_total"] += val
            elif hr["tx_type"] == "gasto":
                hist_map[m]["own_spent"] += val
                if hr["account_type"] in ("debit_checking", "mercado_pago", "cash"):
                    hist_map[m]["debit_spent"] += val
                else:
                    hist_map[m]["credit_spent"] += val

        top_expenses = sorted(
            [x for x in own_list if x["amount"] > 0], key=lambda x: x["amount"], reverse=True
        )[:8]
        total_budget = sum(month_overrides.get(c["id"], int(c["monthly_budget"])) for c in categories)

        ba_balances = compute_bank_accounts_balances(
            conn,
            selected_month=selected_month,
            month_col=month_col,
            bank_account_id=bank_account_id,
        )
        has_debit_data = bool(ba_balances["has_debit_data"])
        debit_balance = int(ba_balances["debit_balance"]) if has_debit_data else None
        debit_raw_balance = int(ba_balances["debit_raw_balance"]) if has_debit_data else None
        debit_future_income = int(ba_balances["debit_future_income"])
        debit_future_expense = int(ba_balances["debit_future_expense"])
        by_bank_account = ba_balances["by_bank_account"]

        period_spent_by_ba: dict[int | None, int] = defaultdict(int)
        period_income_by_ba: dict[int | None, int] = defaultdict(int)
        for r in tx_rows:
            if r["account_type"] != "debit_checking" or r["exclude_from_summary"]:
                continue
            r_ba_id = r["bank_account_id"] if "bank_account_id" in r.keys() else None
            if r["is_income"] == 1 or r["tx_type"] == "ingreso":
                period_income_by_ba[r_ba_id] += abs(int(r["effective_amount"] or 0))
            elif r["tx_type"] == "gasto":
                period_spent_by_ba[r_ba_id] += abs(int(r["effective_amount"] or 0))
        for ba in by_bank_account:
            ba["period_spent"] = period_spent_by_ba.get(ba["bank_account_id"], 0)
            ba["period_income"] = period_income_by_ba.get(ba["bank_account_id"], 0)

        total_uncategorized_count = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE categorized_by = 'uncategorized' AND COALESCE(exclude_from_summary, FALSE) = FALSE"
        ).fetchone()[0]

        settings = _read_settings(conn)

        mercado_pago_balance = compute_wallet_balance(
            conn, "mercado_pago", settings["initial_balance_mercado_pago"],
            selected_month=selected_month, month_col=month_col,
        )
        cash_balance = compute_wallet_balance(
            conn, "cash", settings["initial_balance_cash"],
            selected_month=selected_month, month_col=month_col,
        )

        by_card = compute_credit_cards_usage(conn, credit_card_id=credit_card_id)
        period_spent_by_card: dict[int | None, int] = defaultdict(int)
        for r in tx_rows:
            if (
                r["account_type"] == "credit_cmr"
                and r["tx_type"] == "gasto"
                and not r["exclude_from_summary"]
            ):
                period_spent_by_card[r["credit_card_id"]] += int(r["effective_amount"] or 0)
        for c in by_card:
            c["period_spent"] = period_spent_by_card.get(c["credit_card_id"], 0)

        cmr_credit_used = sum(int(c["used_limit"]) for c in by_card)
        cards_limit_sum = sum(int(c["credit_limit"]) for c in by_card)
        if cards_limit_sum > 0 or credit_card_id is not None:
            cmr_credit_limit = cards_limit_sum
        else:
            cmr_credit_limit = settings["cmr_credit_limit"]

        projected_cmr_own = 0
        projected_cmr_third_party = 0
        projected_cmr_total = 0
        if selected_month > current_ym and account_type in ("all", "credit_cmr"):
            uploaded_card_rows = conn.execute(
                """
                SELECT DISTINCT credit_card_id
                FROM uploads
                WHERE account_type = 'credit_cmr'
                  AND billing_cycle = ?
                """,
                (selected_month,),
            ).fetchall()
            uploaded_card_ids = {r["credit_card_id"] for r in uploaded_card_rows}
            default_card_id = _resolve_credit_card_id(conn) if uploaded_card_ids else None

            proj_sel = build_installment_projections(
                conn,
                reference_cycle=add_months(selected_month, -1),
                months_ahead=1,
                titular_filter=titular,
                credit_card_id=credit_card_id,
            )
            bucket_sel = next((b for b in proj_sel["months"] if b["month"] == selected_month), None)
            if bucket_sel:
                for item in bucket_sel.get("items") or []:
                    item_card_id = item.get("credit_card_id")
                    if item_card_id in uploaded_card_ids or (
                        item_card_id is None and default_card_id in uploaded_card_ids
                    ):
                        continue
                    if int(item["transaction_id"]) in row_ids_in_scope:
                        continue
                    if int(item.get("cuota_actual_en_mes") or 0) <= 1:
                        continue
                    val = int(item.get("valor_cuota") or 0)
                    if item.get("tx_type") == "terceros":
                        projected_cmr_third_party += val
                    else:
                        projected_cmr_own += val
                projected_cmr_total = projected_cmr_own + projected_cmr_third_party

        prev_candidates = [m for m in sorted(hist_map.keys()) if m < selected_month and hist_map[m]["own_spent"] > 0]
        prev_month = prev_candidates[-1] if prev_candidates else None
        prev_own_spent = hist_map[prev_month]["own_spent"] if prev_month else None

        savings_rate_pct = (
            round(((income_total - own_spent) / income_total) * 100, 1)
            if income_total > 0
            else None
        )

        return {
            "available_months": available_months,
            "selected_month": selected_month,
            "current_month": current_ym,
            "pacing": pacing,
            "kpis": {
                "own_spent": own_spent,
                "prev_month": prev_month,
                "prev_own_spent": prev_own_spent,
                "credit_spent": credit_spent,
                "projected_cmr_own": projected_cmr_own,
                "projected_cmr_third_party": projected_cmr_third_party,
                "projected_cmr_total": projected_cmr_total,
                "debit_spent": debit_spent,
                "debit_balance": debit_balance,
                "debit_raw_balance": debit_raw_balance,
                "debit_future_income": debit_future_income,
                "debit_future_expense": debit_future_expense,
                "mercado_pago_balance": mercado_pago_balance,
                "cash_balance": cash_balance,
                "initial_balance_mercado_pago": settings["initial_balance_mercado_pago"],
                "initial_balance_cash": settings["initial_balance_cash"],
                "investment_balance_fintual": settings["investment_balance_fintual"],
                "cmr_credit_limit": cmr_credit_limit,
                "cmr_credit_used": cmr_credit_used,
                "income_total": income_total,
                "transfers_total": transfers_total,
                "savings_in_total": savings_in_total,
                "savings_out_total": savings_out_total,
                "net_savings_flow": savings_in_total - savings_out_total,
                "self_transfers_total": self_transfers_total,
                "isapre_reimbursements_total": isapre_reimbursements_total,
                "savings_rate_pct": savings_rate_pct,
                "total_budget": total_budget,
                "third_party_total": third_party_total,
                "payments_total": payments_total,
                "early_payments_total": early_payments_total,
                "ignored_credit_total": ignored_credit_total,
                "ignored_count": ignored_count,
                "uncategorized_count": uncategorized_count,
                "total_uncategorized_count": total_uncategorized_count,
                "titular_spent": titular_spent,
                "adicional_spent": adicional_spent,
                "tx_count": own_count,
                "pending_reconciliations_count": int(
                    conn.execute("SELECT COUNT(*) FROM transaction_reconciliations WHERE status = 'suggested'").fetchone()[0]
                ),
            },
            "by_category": by_category,
            "month_forecast": month_forecast,
            "income_by_category": sorted(income_groups.values(), key=lambda x: x["amount"], reverse=True),
            "income_items": sorted(income_items, key=lambda x: x["amount"], reverse=True),
            "monthly_history": list(hist_map.values()),
            "current_month": current_ym_now,
            "top_expenses": top_expenses,
            "credit_cards_breakdown": by_card,
            "bank_accounts_breakdown": by_bank_account,
        }


@router.get("/api/analytics/category-matrix")
def analytics_category_matrix(
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    amount_mode: Literal["valor_cuota", "monto"] = "valor_cuota",
    titular: Literal["all", "Titular", "Adicional"] = "all",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    months: str | None = None,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    month_col = "t.billing_cycle" if month_mode == "billing_cycle" else "t.purchase_month"
    amount_col = (
        "t.valor_cuota"
        if amount_mode == "valor_cuota"
        else "CASE WHEN t.valor_cuota < 0 AND t.monto > 0 THEN -t.monto ELSE t.monto END"
    )
    acct_sql = ""
    titular_sql = ""
    params: list = []
    if titular in ("Titular", "Adicional"):
        titular_sql = " AND t.titular_adicional = ?"
        params.append(titular)
    if account_type != "all":
        acct_sql = " AND t.account_type = ?"
        params.append(account_type)
    if credit_card_id is not None:
        acct_sql += " AND t.credit_card_id = ?"
        params.append(credit_card_id)
    if bank_account_id is not None:
        acct_sql += " AND t.bank_account_id = ?"
        params.append(bank_account_id)

    with runtime_conn(tenant_id) as conn:
        categories = conn.execute(
            "SELECT id, name, color, monthly_budget, sort_order FROM categories ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        skip_monto_ids: set[int] = (
            _get_duplicate_installment_ids_for_monto(conn) if amount_mode == "monto" else set()
        )
        skip_sql = ""
        if skip_monto_ids:
            placeholders = ",".join("?" for _ in skip_monto_ids)
            skip_sql = f" AND t.id NOT IN ({placeholders})"
            params.extend(skip_monto_ids)
        raw = conn.execute(
            f"""
            SELECT
                {month_col} AS m,
                t.category_id,
                t.subcategory_id,
                s.name AS subcategory_name,
                t.account_type,
                SUM({amount_col}) AS total,
                SUM(CASE WHEN COALESCE(t.cuotas_pendientes, 0) = 0 THEN {amount_col} ELSE 0 END) AS total_no_inst
            FROM transactions t
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            WHERE (t.tx_type = 'gasto'
                   OR (t.tx_type = 'transferencia' AND t.is_income = FALSE
                       AND t.account_type IN ('debit_checking', 'mercado_pago', 'cash')))
              AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
              {titular_sql} {acct_sql} {skip_sql}
            GROUP BY m, t.category_id, t.subcategory_id, s.name, t.account_type
            ORDER BY m ASC
            """,
            params,
        ).fetchall()

    months_set: set[str] = set()
    month_totals: dict[str, int] = defaultdict(int)
    month_totals_no_inst: dict[str, int] = defaultdict(int)
    cat_month: dict[int | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cat_month_no_inst: dict[int | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cat_month_cred: dict[int | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cat_month_deb: dict[int | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    sub_month: dict[int | None, dict[tuple[int | None, str], dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    sub_month_no_inst: dict[int | None, dict[tuple[int | None, str], dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    sub_month_cred: dict[int | None, dict[tuple[int | None, str], dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    sub_month_deb: dict[int | None, dict[tuple[int | None, str], dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )

    for r in raw:
        m = r["m"]
        if not m:
            continue
        val = int(r["total"] or 0)
        val_no_inst = int(r["total_no_inst"] or 0)
        cid = r["category_id"]
        sid = r["subcategory_id"]
        sname = r["subcategory_name"] or "Sin subcategoría"
        months_set.add(m)
        month_totals[m] += val
        month_totals_no_inst[m] += val_no_inst
        cat_month[cid][m] += val
        cat_month_no_inst[cid][m] += val_no_inst
        if r["account_type"] in ("debit_checking", "mercado_pago", "cash"):
            cat_month_deb[cid][m] += val
            sub_month_deb[cid][(sid, sname)][m] += val
        else:
            cat_month_cred[cid][m] += val
            sub_month_cred[cid][(sid, sname)][m] += val
        sub_month[cid][(sid, sname)][m] += val
        sub_month_no_inst[cid][(sid, sname)][m] += val_no_inst

    all_months = sorted(months_set)
    current_cal_month = _dt.now().strftime("%Y-%m")
    all_closed_months = [m for m in all_months if m < current_cal_month]
    if not all_closed_months:
        all_closed_months = [m for m in all_months if m <= current_cal_month] or all_months
    all_partial_months = [m for m in all_months if m >= current_cal_month and m not in all_closed_months]

    if months is not None:
        req_set = {
            m.strip()
            for m in months.split(",")
            if len(m.strip()) == 7 and m.strip()[4] == "-" and m.strip()[:4].isdigit() and m.strip()[5:].isdigit()
        }
        selected_months = [m for m in all_months if m in req_set]
        closed_months = selected_months
        partial_months = [m for m in selected_months if m in all_partial_months]
    else:
        selected_months = all_months
        closed_months = all_closed_months
        partial_months = all_partial_months

    months_list = selected_months
    n_closed = max(len(closed_months), 1)
    overrides_by_month: dict[str, dict[int, int]] = defaultdict(dict)
    with runtime_conn(tenant_id) as conn_ov:
        for orow in conn_ov.execute("SELECT month, category_id, budget FROM monthly_category_budgets").fetchall():
            overrides_by_month[str(orow["month"])][int(orow["category_id"])] = int(orow["budget"])

    def _eff_budget(c, m: str) -> int:
        return overrides_by_month.get(m, {}).get(int(c["id"]), int(c["monthly_budget"]))

    budget_months = closed_months or months_list
    if budget_months:
        total_budget = round(
            sum(_eff_budget(c, m) for c in categories for m in budget_months) / len(budget_months)
        )
    else:
        total_budget = sum(int(c["monthly_budget"]) for c in categories)

    def _median_int(vals: list[int]) -> int:
        if not vals:
            return 0
        s = sorted(vals)
        mid = len(s) // 2
        return round((s[mid - 1] + s[mid]) / 2) if len(s) % 2 == 0 else s[mid]

    rows_out = []
    for c in categories:
        cid = c["id"]
        budget_bm = {m: _eff_budget(c, m) for m in months_list}
        budget_vals = [budget_bm[m] for m in budget_months]
        budget = round(sum(budget_vals) / len(budget_vals)) if budget_vals else int(c["monthly_budget"])
        bm = {m: cat_month[cid].get(m, 0) for m in months_list}
        bm_no_inst = {m: cat_month_no_inst[cid].get(m, 0) for m in months_list}
        total_cat = sum(bm.values())
        if total_cat == 0 and budget == 0:
            continue
        closed_vals = [bm[m] for m in closed_months]
        closed_vals_no_inst = [bm_no_inst[m] for m in closed_months]
        avg_cat = round(sum(closed_vals) / n_closed) if closed_months else 0
        avg_no_inst = round(sum(closed_vals_no_inst) / n_closed) if closed_months else 0
        pct_vs = round((avg_cat / budget) * 100, 1) if budget > 0 else None
        pct_no_inst_vs = round((avg_no_inst / budget) * 100, 1) if budget > 0 else None
        subs_out = []
        for (sid, sname), s_bm_raw in sub_month.get(cid, {}).items():
            s_bm = {m: s_bm_raw.get(m, 0) for m in months_list}
            s_bm_ni = {m: sub_month_no_inst.get(cid, {}).get((sid, sname), {}).get(m, 0) for m in months_list}
            s_bm_cred = {m: sub_month_cred.get(cid, {}).get((sid, sname), {}).get(m, 0) for m in months_list}
            s_bm_deb = {m: sub_month_deb.get(cid, {}).get((sid, sname), {}).get(m, 0) for m in months_list}
            s_tot = sum(s_bm.values())
            if s_tot == 0:
                continue
            s_closed_vals = [s_bm[m] for m in closed_months]
            s_closed_ni_vals = [s_bm_ni[m] for m in closed_months]
            s_closed_sum = sum(s_closed_vals)
            s_closed_ni_sum = sum(s_closed_ni_vals)
            subs_out.append({
                "subcategory_id": sid,
                "name": sname,
                "by_month": s_bm,
                "by_month_credit": s_bm_cred,
                "by_month_debit": s_bm_deb,
                "total": s_tot,
                "avg": round(s_closed_sum / n_closed),
                "avg_no_installments": round(s_closed_ni_sum / n_closed),
                "median": _median_int(s_closed_vals),
                "median_no_installments": _median_int(s_closed_ni_vals),
                "min_month": min(s_closed_vals) if s_closed_vals else 0,
                "max_month": max(s_closed_vals) if s_closed_vals else 0,
            })
        subs_out.sort(key=lambda x: x["avg"], reverse=True)
        rows_out.append({
            "category_id": cid,
            "name": c["name"],
            "color": c["color"],
            "budget": budget,
            "budget_by_month": budget_bm,
            "by_month": bm,
            "by_month_no_installments": bm_no_inst,
            "by_month_credit": {m: cat_month_cred[cid].get(m, 0) for m in months_list},
            "by_month_debit": {m: cat_month_deb[cid].get(m, 0) for m in months_list},
            "total": total_cat,
            "avg": avg_cat,
            "avg_no_installments": avg_no_inst,
            "median": _median_int(closed_vals),
            "median_no_installments": _median_int(closed_vals_no_inst),
            "min_month": min(closed_vals) if closed_vals else 0,
            "max_month": max(closed_vals) if closed_vals else 0,
            "min_month_no_installments": min(closed_vals_no_inst) if closed_vals_no_inst else 0,
            "max_month_no_installments": max(closed_vals_no_inst) if closed_vals_no_inst else 0,
            "months_over_budget": sum(1 for m, v in zip(closed_months, closed_vals) if budget_bm[m] > 0 and v > budget_bm[m]),
            "months_over_budget_no_installments": sum(1 for m, v in zip(closed_months, closed_vals_no_inst) if budget_bm[m] > 0 and v > budget_bm[m]),
            "pct_vs_budget": pct_vs,
            "pct_no_installments_vs_budget": pct_no_inst_vs,
            "subcategories": subs_out,
        })

    if None in cat_month:
        bm_none = {m: cat_month[None].get(m, 0) for m in months_list}
        bm_none_ni = {m: cat_month_no_inst[None].get(m, 0) for m in months_list}
        tot_none = sum(bm_none.values())
        if tot_none != 0:
            closed_none = [bm_none[m] for m in closed_months]
            closed_none_ni = [bm_none_ni[m] for m in closed_months]
            rows_out.append({
                "category_id": None,
                "name": "Sin categorizar",
                "color": "#94a3b8",
                "budget": 0,
                "by_month": bm_none,
                "by_month_no_installments": bm_none_ni,
                "by_month_credit": {m: cat_month_cred[None].get(m, 0) for m in months_list},
                "by_month_debit": {m: cat_month_deb[None].get(m, 0) for m in months_list},
                "total": tot_none,
                "avg": round(sum(closed_none) / n_closed),
                "avg_no_installments": round(sum(closed_none_ni) / n_closed),
                "median": _median_int(closed_none),
                "median_no_installments": _median_int(closed_none_ni),
                "min_month": min(closed_none) if closed_none else 0,
                "max_month": max(closed_none) if closed_none else 0,
                "min_month_no_installments": min(closed_none_ni) if closed_none_ni else 0,
                "max_month_no_installments": max(closed_none_ni) if closed_none_ni else 0,
                "months_over_budget": 0,
                "months_over_budget_no_installments": 0,
                "pct_vs_budget": None,
                "pct_no_installments_vs_budget": None,
                "subcategories": [],
            })

    rows_out.sort(key=lambda x: x["avg"], reverse=True)
    grand_total = sum(month_totals.get(m, 0) for m in months_list)
    closed_total = sum(month_totals.get(m, 0) for m in closed_months)
    closed_total_no_inst = sum(month_totals_no_inst.get(m, 0) for m in closed_months)
    avg_total = round(closed_total / n_closed) if closed_months else 0
    avg_total_no_inst = round(closed_total_no_inst / n_closed) if closed_months else 0
    median_total = _median_int([month_totals.get(m, 0) for m in closed_months])
    median_total_no_inst = _median_int([month_totals_no_inst.get(m, 0) for m in closed_months])

    return {
        "months": months_list,
        "available_months": all_months,
        "available_closed_months": all_closed_months,
        "available_partial_months": all_partial_months,
        "closed_months": closed_months,
        "partial_months": partial_months,
        "current_month": current_cal_month,
        "credit_card_id": credit_card_id,
        "bank_account_id": bank_account_id,
        "month_totals": {m: month_totals.get(m, 0) for m in months_list},
        "total_budget": total_budget,
        "grand_total": grand_total,
        "avg_total": avg_total,
        "avg_total_no_installments": avg_total_no_inst,
        "median_total": median_total,
        "median_total_no_installments": median_total_no_inst,
        "pct_vs_budget": round((avg_total / total_budget) * 100, 1) if total_budget > 0 else None,
        "pct_no_installments_vs_budget": round((avg_total_no_inst / total_budget) * 100, 1) if total_budget > 0 else None,
        "rows": rows_out,
    }


@router.get("/api/analytics/net-worth")
def get_net_worth(
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        return compute_net_worth(conn, credit_card_id=credit_card_id, bank_account_id=bank_account_id)


@router.get("/api/analytics/net-worth/history")
def get_net_worth_history(
    limit: int = Query(default=24, ge=1, le=120),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        ensure_current_month_net_worth_snapshot(conn)
        return list_net_worth_snapshots(conn, limit=limit)


@router.post("/api/analytics/net-worth/snapshots")
def create_net_worth_snapshot(
    payload: NetWorthSnapshotCreate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        return upsert_net_worth_snapshot(
            conn,
            month=payload.month,
            notes=payload.notes,
            source="manual",
        )


@router.delete("/api/analytics/net-worth/snapshots/{month}")
def remove_net_worth_snapshot(
    month: str,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    ym = month.strip()
    if not _re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", ym):
        raise HTTPException(status_code=400, detail="Formato de mes inválido (use YYYY-MM)")
    with runtime_conn(tenant_id) as conn:
        deleted = delete_net_worth_snapshot(conn, ym)
        if not deleted:
            raise HTTPException(status_code=404, detail="Snapshot no encontrado para ese mes")
        return {"deleted": True, "month": ym}

