from __future__ import annotations

import csv
from datetime import datetime as _dt
import io
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.auth import require_auth
from app.categorizer import apply_rules_to_existing, validate_regex_pattern
from app.db_runtime import get_tenant_user_id, runtime_conn
from app.helpers import (
    _has_fixed_psicologo,
    _resolve_bank_account_id,
    _resolve_credit_card_id,
    ensure_month_pending_items_seeded,
)
from app.utils import clean_description, make_debit_dedup_key, make_dedup_key, sanitize_csv_cell
from app.projections import add_months, resolve_billing_cycle, resolve_salary_billing_cycle
from app.reconciliation import cleanup_reconciliations_for_deleted_txs, reconcile_transactions
from app.schemas import (
    AccountFilter,
    ManualTransactionCreate,
    TransactionBulkDelete,
    TransactionBulkPatch,
    TransactionPatch,
    TransactionSplitRequest,
)

router = APIRouter(tags=["transactions"], dependencies=[Depends(require_auth)])


def _compute_tx_budget_status(
    tx: dict,
    has_fixed_psicologo: bool,
    base_budgets: dict[int, int],
    month_overrides: dict[tuple[str, int], int],
    month_mode: str = "billing_cycle",
) -> tuple[bool, str | None]:
    if int(tx.get("exclude_from_summary") or 0):
        return (False, "ignorado")
    tx_type = tx.get("tx_type") or "gasto"
    if tx_type != "gasto":
        return (False, tx_type)
    if int(tx.get("cuotas_pendientes") or 0) > 0:
        return (False, "cuota")
    cat_id = tx.get("category_id")
    cat_name = tx.get("category_name") or ""
    sub_low = (tx.get("subcategory_name") or "").lower()
    if (
        has_fixed_psicologo
        and cat_name == "Salud"
        and ("psicolog" in sub_low or "psicólog" in sub_low)
    ):
        return (False, "gasto_fijo")
    if cat_id is None:
        return (False, "sin_categoria")
    ym = (
        tx.get("billing_cycle") or tx.get("purchase_month") or ""
        if month_mode == "billing_cycle"
        else tx.get("purchase_month") or tx.get("billing_cycle") or ""
    )
    eff_budget = month_overrides.get((ym, int(cat_id)), base_budgets.get(int(cat_id), 0))
    if eff_budget <= 0:
        return (False, "sin_presupuesto")
    return (True, None)


def _annotate_tx_budget_rows(conn, rows: list[dict], month_mode: str = "billing_cycle") -> list[dict]:
    if not rows:
        return rows
    has_fixed_psico = _has_fixed_psicologo(conn)
    cat_ids = sorted({int(r["category_id"]) for r in rows if r.get("category_id") is not None})
    months = sorted(
        {str(m) for r in rows for m in (r.get("billing_cycle"), r.get("purchase_month")) if m}
    )
    base_budgets: dict[int, int] = {}
    month_overrides: dict[tuple[str, int], int] = {}
    if cat_ids:
        cat_ph = ",".join("?" for _ in cat_ids)
        base_budgets = {
            int(r["id"]): int(r["monthly_budget"] or 0)
            for r in conn.execute(
                f"SELECT id, monthly_budget FROM categories WHERE id IN ({cat_ph})", cat_ids
            ).fetchall()
        }
        if months:
            mon_ph = ",".join("?" for _ in months)
            month_overrides = {
                (str(r["month"]), int(r["category_id"])): int(r["budget"] or 0)
                for r in conn.execute(
                    "SELECT month, category_id, budget FROM monthly_category_budgets "
                    f"WHERE category_id IN ({cat_ph}) AND month IN ({mon_ph})",
                    [*cat_ids, *months],
                ).fetchall()
            }
    for row in rows:
        in_b, reason = _compute_tx_budget_status(
            row, has_fixed_psico, base_budgets, month_overrides, month_mode=month_mode
        )
        row["in_budget"] = in_b
        row["budget_exclusion_reason"] = reason
    return rows


def _annotate_tx_reconciliations(conn, rows: list[dict]) -> list[dict]:
    if not rows:
        return rows
    rec_rows = conn.execute(
        """
        SELECT
            r.id, r.source_tx_id, r.target_tx_id, r.kind, r.status,
            s.account_type AS source_account, s.description_clean AS source_desc,
            t.account_type AS target_account, t.description_clean AS target_desc
        FROM transaction_reconciliations r
        JOIN transactions s ON s.id = r.source_tx_id
        JOIN transactions t ON t.id = r.target_tx_id
        WHERE r.status IN ('confirmed', 'suggested')
        ORDER BY CASE r.status WHEN 'confirmed' THEN 0 ELSE 1 END, r.confidence DESC, r.id DESC
        """
    ).fetchall()
    by_tx: dict[int, dict] = {}
    for rec in rec_rows:
        s_id = int(rec["source_tx_id"])
        t_id = int(rec["target_tx_id"])
        if s_id not in by_tx:
            by_tx[s_id] = {
                "reconciliation_id": int(rec["id"]),
                "reconciliation_status": rec["status"],
                "reconciliation_kind": rec["kind"],
                "reconciliation_counterpart_id": t_id,
                "reconciliation_counterpart_account": rec["target_account"],
                "reconciliation_counterpart_description": rec["target_desc"],
            }
        if t_id not in by_tx:
            by_tx[t_id] = {
                "reconciliation_id": int(rec["id"]),
                "reconciliation_status": rec["status"],
                "reconciliation_kind": rec["kind"],
                "reconciliation_counterpart_id": s_id,
                "reconciliation_counterpart_account": rec["source_account"],
                "reconciliation_counterpart_description": rec["source_desc"],
            }
    for row in rows:
        meta = by_tx.get(int(row["id"]))
        if meta:
            row.update(meta)
        else:
            row["reconciliation_id"] = None
            row["reconciliation_status"] = None
            row["reconciliation_kind"] = None
            row["reconciliation_counterpart_id"] = None
            row["reconciliation_counterpart_account"] = None
            row["reconciliation_counterpart_description"] = None
    return rows


def _build_tx_filters(
    *, month, months, month_mode, account_type, credit_card_id, bank_account_id, tx_type,
    titular, category_id, subcategory_id, only_uncategorized, upload_id, search,
    include_split_parents,
) -> tuple[list[str], list]:
    """Builder de filtros compartido por list_transactions y export_transactions_csv."""
    clauses = ["1=1"]
    params: list = []

    if not include_split_parents:
        clauses.append("COALESCE(t.categorized_by, '') != 'split_parent'")

    if months is not None and months.strip():
        req_months = [
            m.strip()
            for m in months.split(",")
            if len(m.strip()) == 7 and m.strip()[4] == "-" and m.strip()[:4].isdigit() and m.strip()[5:].isdigit()
        ]
        if req_months:
            col = "t.billing_cycle" if month_mode == "billing_cycle" else "t.purchase_month"
            placeholders = ",".join("?" for _ in req_months)
            clauses.append(f"{col} IN ({placeholders})")
            params.extend(req_months)
        else:
            clauses.append("1=0")
    elif month and month != "all":
        col = "t.billing_cycle" if month_mode == "billing_cycle" else "t.purchase_month"
        clauses.append(f"{col} = ?")
        params.append(month)
    if account_type != "all":
        clauses.append("t.account_type = ?")
        params.append(account_type)
    if credit_card_id is not None:
        clauses.append("t.credit_card_id = ?")
        params.append(credit_card_id)
    if bank_account_id is not None:
        clauses.append("t.bank_account_id = ?")
        params.append(bank_account_id)
    if tx_type != "all":
        clauses.append("t.tx_type = ?")
        params.append(tx_type)
    if titular != "all":
        clauses.append("t.titular_adicional = ?")
        params.append(titular)
    if category_id is not None and category_id != "":
        if category_id == "none":
            clauses.append("t.category_id IS NULL")
        elif category_id.isdigit():
            clauses.append("t.category_id = ?")
            params.append(int(category_id))
    if subcategory_id is not None and subcategory_id != "":
        if subcategory_id == "none":
            clauses.append("t.subcategory_id IS NULL")
        elif subcategory_id.isdigit():
            clauses.append("t.subcategory_id = ?")
            params.append(int(subcategory_id))
    if only_uncategorized:
        clauses.append("t.categorized_by = 'uncategorized'")
    if upload_id is not None:
        clauses.append("t.upload_id = ?")
        params.append(upload_id)
    if search and search.strip():
        q = f"%{search.strip()}%"
        clauses.append(
            "(LOWER(t.description_clean) LIKE LOWER(?) OR LOWER(t.description_raw) LIKE LOWER(?) "
            "OR LOWER(COALESCE(t.third_party_name, '')) LIKE LOWER(?) OR LOWER(COALESCE(t.notes, '')) LIKE LOWER(?))"
        )
        params.extend([q, q, q, q])

    return clauses, params


@router.get("/api/transactions")
def list_transactions(
    month: str | None = None,
    months: str | None = None,
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    tx_type: Literal[
        "all",
        "gasto",
        "terceros",
        "pago_tarjeta",
        "pago_anticipado",
        "ingreso",
        "transferencia",
        "ahorro_inversion",
        "traspaso_propio",
    ] = "all",
    titular: Literal["all", "Titular", "Adicional"] = "all",
    category_id: str | None = None,
    subcategory_id: str | None = None,
    only_uncategorized: bool = False,
    budget_scope: Literal["all", "in_budget", "out_budget"] = "all",
    upload_id: int | None = None,
    search: str | None = None,
    sort_by: Literal["purchase_date", "valor_cuota", "monto", "description_clean"] = "purchase_date",
    sort_dir: Literal["asc", "desc"] = "desc",
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    include_split_parents: bool = False,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    sort_col_map = {
        "purchase_date": "t.purchase_date",
        "valor_cuota": "t.valor_cuota",
        "monto": "t.monto",
        "description_clean": "LOWER(t.description_clean)",
    }
    order_col = sort_col_map.get(sort_by, "t.purchase_date")
    order_dir = "ASC" if sort_dir == "asc" else "DESC"
    order_sql = f"{order_col} {order_dir}, t.id DESC"
    clauses, params = _build_tx_filters(
        month=month, months=months, month_mode=month_mode, account_type=account_type,
        credit_card_id=credit_card_id, bank_account_id=bank_account_id, tx_type=tx_type,
        titular=titular, category_id=category_id, subcategory_id=subcategory_id,
        only_uncategorized=only_uncategorized, upload_id=upload_id, search=search,
        include_split_parents=include_split_parents,
    )

    where_sql = " AND ".join(clauses)

    with runtime_conn(tenant_id) as conn:
        base_select = """
            SELECT
                t.*,
                c.name AS category_name,
                c.color AS category_color,
                s.name AS subcategory_name,
                cc.name AS credit_card_name,
                cc.color AS credit_card_color,
                cc.last4 AS credit_card_last4,
                ba.name AS bank_account_name,
                ba.color AS bank_account_color,
                ba.last4 AS bank_account_last4,
                COALESCE(sg.split_group_count, 0) AS split_group_count
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            LEFT JOIN credit_cards cc ON cc.id = t.credit_card_id
            LEFT JOIN bank_accounts ba ON ba.id = t.bank_account_id
            LEFT JOIN (
                SELECT parent_tx_id, COUNT(*) AS split_group_count
                FROM transactions
                WHERE parent_tx_id IS NOT NULL
                GROUP BY parent_tx_id
            ) sg ON sg.parent_tx_id = t.parent_tx_id
        """
        if budget_scope == "all":
            agg_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_cnt,
                    COALESCE(SUM(CASE WHEN t.tx_type = 'gasto' AND COALESCE(t.exclude_from_summary, FALSE) = FALSE THEN t.valor_cuota ELSE 0 END), 0) AS own_spent,
                    COALESCE(SUM(CASE WHEN COALESCE(t.exclude_from_summary, FALSE) = TRUE THEN 1 ELSE 0 END), 0) AS ignored_count
                FROM transactions t
                WHERE {where_sql}
                """,
                params,
            ).fetchone()
            total = int(agg_row["total_cnt"] or 0)
            own_spent = int(agg_row["own_spent"] or 0)
            ignored_count = int(agg_row["ignored_count"] or 0)

            ym_expr = (
                "COALESCE(NULLIF(t.billing_cycle, ''), t.purchase_month, '')"
                if month_mode == "billing_cycle"
                else "COALESCE(NULLIF(t.purchase_month, ''), t.billing_cycle, '')"
            )
            in_budget_total = 0
            if total > 0:
                has_fixed_psico = _has_fixed_psicologo(conn)
                base_budgets = {
                    int(r["id"]): int(r["monthly_budget"] or 0)
                    for r in conn.execute("SELECT id, monthly_budget FROM categories").fetchall()
                }
                month_overrides = {
                    (str(r["month"]), int(r["category_id"])): int(r["budget"] or 0)
                    for r in conn.execute("SELECT month, category_id, budget FROM monthly_category_budgets").fetchall()
                }
                grp_rows = conn.execute(
                    f"""
                    SELECT
                        t.category_id,
                        c.name AS category_name,
                        s.name AS subcategory_name,
                        {ym_expr} AS ym,
                        COALESCE(SUM(t.valor_cuota), 0) AS amt
                    FROM transactions t
                    LEFT JOIN categories c ON c.id = t.category_id
                    LEFT JOIN subcategories s ON s.id = t.subcategory_id
                    WHERE {where_sql}
                      AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
                      AND t.tx_type = 'gasto'
                      AND COALESCE(t.cuotas_pendientes, 0) <= 0
                      AND t.category_id IS NOT NULL
                    GROUP BY t.category_id, c.name, s.name, {ym_expr}
                    """,
                    params,
                ).fetchall()
                for gr in grp_rows:
                    sub_low = (gr["subcategory_name"] or "").lower()
                    if (
                        has_fixed_psico
                        and (gr["category_name"] or "") == "Salud"
                        and ("psicolog" in sub_low or "psicólog" in sub_low)
                    ):
                        continue
                    cat_id = int(gr["category_id"])
                    ym = str(gr["ym"] or "")
                    eff_budget = month_overrides.get((ym, cat_id), base_budgets.get(cat_id, 0))
                    if eff_budget > 0:
                        in_budget_total += int(gr["amt"] or 0)

            rows = conn.execute(
                f"""
                {base_select}
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()
            items = _annotate_tx_reconciliations(conn, _annotate_tx_budget_rows(conn, [dict(r) for r in rows], month_mode=month_mode))
        else:
            rows = conn.execute(
                f"""
                {base_select}
                WHERE {where_sql}
                ORDER BY {order_sql}
                """,
                params,
            ).fetchall()
            annotated = _annotate_tx_reconciliations(conn, _annotate_tx_budget_rows(conn, [dict(r) for r in rows], month_mode=month_mode))
            want_in_budget = budget_scope == "in_budget"
            filtered = [r for r in annotated if bool(r["in_budget"]) is want_in_budget]
            total = len(filtered)
            own_spent = sum(
                int(r.get("valor_cuota") or 0)
                for r in filtered
                if r.get("tx_type") == "gasto" and not r.get("exclude_from_summary")
            )
            in_budget_total = sum(int(r.get("valor_cuota") or 0) for r in filtered if r.get("in_budget"))
            ignored_count = sum(1 for r in filtered if r.get("exclude_from_summary"))
            items = filtered[offset : offset + limit]

    has_more = (offset + len(items)) < total
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        "summary": {
            "own_spent": own_spent,
            "in_budget_total": in_budget_total,
            "ignored_count": ignored_count,
        },
    }


def _compute_tx_patch_values(row, payload) -> dict:
    """Calcula los valores normalizados de actualización de una transacción (individual o masiva)."""
    tx_type = payload.tx_type or row["tx_type"]
    category_id = None if payload.clear_category else (
        payload.category_id if payload.category_id is not None else row["category_id"]
    )
    subcategory_id = None if (payload.clear_subcategory or payload.clear_category) else (
        payload.subcategory_id if payload.subcategory_id is not None else row["subcategory_id"]
    )

    # Si cambió la categoría y no se pasó una subcategoría nueva explícita, limpiar subcategoría inconsistente
    if (
        payload.category_id is not None
        and payload.category_id != row["category_id"]
        and payload.subcategory_id is None
    ):
        subcategory_id = None

    if tx_type in ("pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio", "terceros"):
        category_id = None
        subcategory_id = None

    third_party_name = (
        payload.third_party_name.strip() or None
        if payload.third_party_name is not None
        else row["third_party_name"]
    )
    if tx_type != "terceros" and payload.tx_type is not None:
        third_party_name = None

    req_cuotas = getattr(payload, "cuotas_pendientes", None)
    cuotas_pendientes = req_cuotas if req_cuotas is not None else row["cuotas_pendientes"]
    billing_cycle = payload.billing_cycle.strip() if payload.billing_cycle else row["billing_cycle"]

    req_notes = getattr(payload, "notes", None)
    notes_touched = req_notes is not None
    notes = (req_notes.strip() or None) if notes_touched else row["notes"]

    is_split_parent = row["categorized_by"] == "split_parent"
    if is_split_parent:
        # Nunca re-incluir un padre dividido para evitar doble conteo
        exclude_from_summary = True
    else:
        exclude_from_summary = (
            bool(payload.exclude_from_summary)
            if payload.exclude_from_summary is not None
            else bool(row["exclude_from_summary"])
        )

    classification_touched = any(
        (
            payload.tx_type is not None,
            payload.category_id is not None,
            payload.subcategory_id is not None,
            payload.clear_category,
            payload.clear_subcategory,
            payload.third_party_name is not None,
        )
    )
    if is_split_parent:
        categorized_by = "split_parent"
    elif classification_touched:
        categorized_by = "manual"
        if tx_type == "gasto" and category_id is None:
            categorized_by = "uncategorized"
    else:
        categorized_by = row["categorized_by"]

    return {
        "tx_type": tx_type,
        "category_id": category_id,
        "subcategory_id": subcategory_id,
        "third_party_name": third_party_name,
        "cuotas_pendientes": cuotas_pendientes,
        "billing_cycle": billing_cycle,
        "notes": notes,
        "notes_touched": notes_touched,
        "exclude_from_summary": exclude_from_summary,
        "categorized_by": categorized_by,
    }


@router.patch("/api/transactions/bulk")
def bulk_update_transactions(
    payload: TransactionBulkPatch,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    unique_ids = list(dict.fromkeys(payload.ids))
    placeholders = ",".join("?" for _ in unique_ids)
    updated_count = 0

    with runtime_conn(tenant_id) as conn:
        rows = conn.execute(
            f"SELECT * FROM transactions WHERE id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        for row in rows:
            vals = _compute_tx_patch_values(row, payload)
            conn.execute(
                """
                UPDATE transactions
                SET tx_type = ?, category_id = ?, subcategory_id = ?, third_party_name = ?,
                    billing_cycle = ?, exclude_from_summary = ?, categorized_by = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    vals["tx_type"],
                    vals["category_id"],
                    vals["subcategory_id"],
                    vals["third_party_name"],
                    vals["billing_cycle"],
                    vals["exclude_from_summary"],
                    vals["categorized_by"],
                    row["id"],
                ),
            )
            updated_count += 1

    return {"updated_count": updated_count}


@router.post("/api/transactions/bulk-delete")
def bulk_delete_transactions(
    payload: TransactionBulkDelete,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    unique_ids = list(dict.fromkeys(payload.ids))
    id_set = set(unique_ids)
    placeholders = ",".join("?" for _ in unique_ids)
    with runtime_conn(tenant_id) as conn:
        rows = conn.execute(
            f"SELECT id, parent_tx_id FROM transactions WHERE id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        for r in rows:
            if r["parent_tx_id"] is not None and int(r["parent_tx_id"]) not in id_set:
                raise HTTPException(
                    status_code=400,
                    detail="No se puede eliminar una sub-transacción dividida directamente sin incluir al movimiento padre.",
                )
        child_rows = conn.execute(
            f"SELECT id FROM transactions WHERE parent_tx_id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        cleanup_ids = list(dict.fromkeys([*unique_ids, *(int(c["id"]) for c in child_rows)]))
        cleanup_reconciliations_for_deleted_txs(conn, cleanup_ids)
        cur = conn.execute(
            f"DELETE FROM transactions WHERE id IN ({placeholders})",
            unique_ids,
        )
        deleted_count = cur.rowcount
    return {"deleted_count": deleted_count}


@router.patch("/api/transactions/{tx_id}")
def update_transaction(
    tx_id: int,
    payload: TransactionPatch,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")

        vals = _compute_tx_patch_values(row, payload)
        tx_type = vals["tx_type"]
        category_id = vals["category_id"]
        subcategory_id = vals["subcategory_id"]
        third_party_name = vals["third_party_name"]
        cuotas_pendientes = vals["cuotas_pendientes"]
        billing_cycle = vals["billing_cycle"]
        notes_touched = vals["notes_touched"]
        notes = vals["notes"]
        exclude_from_summary = vals["exclude_from_summary"]
        categorized_by = vals["categorized_by"]

        conn.execute(
            """
            UPDATE transactions
            SET tx_type = ?, category_id = ?, subcategory_id = ?, third_party_name = ?,
                cuotas_pendientes = ?, billing_cycle = ?, notes = ?, exclude_from_summary = ?,
                categorized_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                tx_type,
                category_id,
                subcategory_id,
                third_party_name,
                cuotas_pendientes,
                billing_cycle,
                notes,
                exclude_from_summary,
                categorized_by,
                tx_id,
            ),
        )

        created_rule_id = None
        retro_updated = 0
        propagated_count = 0

        if (
            payload.propagate_plan
            and row["account_type"] == "credit_cmr"
            and max(int(row["cuotas_pendientes"] or 0), int(cuotas_pendientes or 0)) >= 1
        ):
            notes_prop_sql = ", notes = ?" if notes_touched else ""
            prop_params: list = [
                tx_type,
                category_id,
                subcategory_id,
                third_party_name,
                categorized_by,
            ]
            if notes_touched:
                prop_params.append(notes)
            prop_params.extend([
                tx_id,
                row["billing_cycle"],
                row["monto"],
                row["titular_adicional"],
                row["valor_cuota"],
                row["purchase_date"],
            ])
            pcur = conn.execute(
                f"""
                UPDATE transactions
                SET tx_type = ?, category_id = ?, subcategory_id = ?, third_party_name = ?,
                    categorized_by = ?{notes_prop_sql}, updated_at = CURRENT_TIMESTAMP
                WHERE id != ?
                  AND account_type = 'credit_cmr'
                  AND billing_cycle != ?
                  AND monto = ?
                  AND titular_adicional = ?
                  AND ABS(valor_cuota - ?) <= 10
                  AND {conn.date_diff_days_sql("purchase_date")} <= 35
                """,
                prop_params,
            )
            propagated_count = pcur.rowcount

        if payload.save_rule:
            pattern = (payload.rule_pattern or row["description_clean"]).strip()
            if pattern:
                if payload.rule_match_type == "regex":
                    try:
                        validate_regex_pattern(pattern)
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                existing_rule = conn.execute(
                    "SELECT id FROM rules WHERE UPPER(pattern) = UPPER(?) AND titular_filter = ?",
                    (pattern, payload.rule_titular_filter),
                ).fetchone()
                if existing_rule:
                    created_rule_id = existing_rule["id"]
                    conn.execute(
                        """
                        UPDATE rules
                        SET match_type = ?, tx_type = ?, category_id = ?, subcategory_id = ?,
                            third_party_name = ?, priority = ?, exclude_from_summary = ?
                        WHERE id = ?
                        """,
                        (
                            payload.rule_match_type,
                            tx_type,
                            category_id,
                            subcategory_id,
                            third_party_name,
                            payload.rule_priority,
                            exclude_from_summary,
                            created_rule_id,
                        ),
                    )
                else:
                    created_rule_id = conn.insert_returning_id(
                        """
                        INSERT INTO rules (
                            pattern, match_type, titular_filter, tx_type,
                            category_id, subcategory_id, third_party_name, priority, exclude_from_summary
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pattern,
                            payload.rule_match_type,
                            payload.rule_titular_filter,
                            tx_type,
                            category_id,
                            subcategory_id,
                            third_party_name,
                            payload.rule_priority,
                            exclude_from_summary,
                        ),
                    )

                if payload.apply_rule_to_existing:
                    retro_updated = apply_rules_to_existing(conn, only_uncategorized=True)

        updated = conn.execute(
            """
            SELECT t.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            WHERE t.id = ?
            """,
            (tx_id,),
        ).fetchone()
        updated_dict = _annotate_tx_budget_rows(conn, [dict(updated)])[0]

    return {
        "transaction": updated_dict,
        "created_rule_id": created_rule_id,
        "retro_updated": retro_updated,
        "propagated_count": propagated_count,
    }


@router.post("/api/transactions/manual")
def create_manual_transaction(
    payload: ManualTransactionCreate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    monto_val = payload.monto
    cuotas_pendientes = payload.cuotas_pendientes if payload.account_type == "credit_cmr" else 0
    if payload.valor_cuota is not None:
        valor_cuota = payload.valor_cuota
    elif payload.account_type == "credit_cmr" and cuotas_pendientes > 1:
        valor_cuota = round(monto_val / cuotas_pendientes)
    else:
        valor_cuota = monto_val
    if payload.account_type in ("debit_checking", "mercado_pago", "cash"):
        monto_val = abs(monto_val)
        valor_cuota = abs(valor_cuota)
    elif payload.tx_type == "pago_anticipado" and payload.account_type == "credit_cmr":
        monto_val = -abs(monto_val)
        valor_cuota = -abs(valor_cuota)
    desc_raw = payload.description.strip()
    desc_clean = clean_description(desc_raw)
    purchase_month = payload.purchase_date[:7]
    is_income_val = bool(payload.is_income) if payload.is_income is not None else (payload.tx_type == "ingreso")
    if payload.tx_type in ("pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio", "terceros"):
        category_id = None
        subcategory_id = None
    else:
        category_id = payload.category_id
        subcategory_id = payload.subcategory_id
    third_party_name = (payload.third_party_name or "").strip() or None if payload.tx_type == "terceros" else None
    notes = (payload.notes or "").strip() or None

    with runtime_conn(tenant_id) as conn:
        if payload.account_type == "credit_cmr":
            resolved_card_id = _resolve_credit_card_id(conn, explicit_card_id=payload.credit_card_id)
        elif payload.credit_card_id is not None:
            resolved_card_id = _resolve_credit_card_id(conn, explicit_card_id=payload.credit_card_id)
        else:
            resolved_card_id = None

        if payload.account_type == "debit_checking":
            resolved_ba_id = _resolve_bank_account_id(conn, explicit_account_id=payload.bank_account_id)
        elif payload.bank_account_id is not None:
            resolved_ba_id = _resolve_bank_account_id(conn, explicit_account_id=payload.bank_account_id)
        else:
            resolved_ba_id = None

        if payload.billing_cycle:
            billing_cycle = payload.billing_cycle
        else:
            billing_day = None
            if resolved_card_id is not None:
                card_row = conn.execute(
                    "SELECT billing_day FROM credit_cards WHERE id = ?",
                    (resolved_card_id,),
                ).fetchone()
                if card_row is not None:
                    billing_day = card_row["billing_day"]
            try:
                base_cycle = resolve_billing_cycle(payload.purchase_date, billing_day)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Fecha de compra inválida: {exc}") from exc
            billing_cycle = resolve_salary_billing_cycle(
                payload.purchase_date, desc_clean, payload.tx_type, is_income_val, base_cycle
            )

        if payload.account_type == "debit_checking":
            existing_cnt = conn.execute(
                f"""
                SELECT COUNT(*) FROM transactions
                WHERE purchase_date = ? AND UPPER(description_raw) = UPPER(?) AND ABS(monto) = ABS(?)
                  AND {conn.null_safe_eq_sql("bank_account_id")}
                """,
                (payload.purchase_date, desc_raw, monto_val, resolved_ba_id),
            ).fetchone()[0]
            occ = existing_cnt + 1
            dedup_key = make_debit_dedup_key(
                payload.purchase_date,
                desc_raw,
                monto_val,
                1 if is_income_val else 0,
                occ,
                bank_account_id=resolved_ba_id,
            )
        else:
            existing_cnt = conn.execute(
                """
                SELECT COUNT(*) FROM transactions
                WHERE purchase_date = ? AND UPPER(description_raw) = UPPER(?) AND monto = ?
                """,
                (payload.purchase_date, desc_raw, monto_val),
            ).fetchone()[0]
            occ = existing_cnt + 1
            dedup_key = make_dedup_key(
                payload.purchase_date,
                desc_raw,
                payload.titular_adicional,
                monto_val,
                valor_cuota,
                occ,
                credit_card_id=resolved_card_id,
            )
        cat_by = "manual" if (category_id or payload.tx_type != "gasto") else "uncategorized"
        tx_id = conn.insert_returning_id(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, credit_card_id, bank_account_id, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income, cuotas_pendientes,
                valor_cuota, tx_type, category_id, subcategory_id, third_party_name, notes, categorized_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dedup_key,
                occ,
                payload.account_type,
                resolved_card_id,
                resolved_ba_id,
                payload.purchase_date,
                purchase_month,
                billing_cycle,
                desc_raw,
                desc_clean,
                payload.titular_adicional,
                monto_val,
                is_income_val,
                cuotas_pendientes,
                valor_cuota,
                payload.tx_type,
                category_id,
                subcategory_id,
                third_party_name,
                notes,
                cat_by,
            ),
        )
        reconcile_transactions(conn, candidate_tx_ids=[tx_id])
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        current_ym = _dt.now().strftime("%Y-%m")
        ensure_month_pending_items_seeded(conn, current_ym)
        ensure_month_pending_items_seeded(conn, add_months(current_ym, 1))
    return dict(row)


@router.delete("/api/transactions/{tx_id}")
def delete_transaction(tx_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute(
            "SELECT id, parent_tx_id FROM transactions WHERE id = ?",
            (tx_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")
        if row["parent_tx_id"] is not None:
            raise HTTPException(
                status_code=400,
                detail="No se puede eliminar una sub-transacción dividida directamente; deshaz la división primero.",
            )
        child_rows = conn.execute(
            "SELECT id FROM transactions WHERE parent_tx_id = ?",
            (tx_id,),
        ).fetchall()
        cleanup_ids = [tx_id, *(int(c["id"]) for c in child_rows)]
        cleanup_reconciliations_for_deleted_txs(conn, cleanup_ids)
        conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
    return {"deleted": True}


def _fetch_split_bundle(conn, parent_id: int) -> dict:
    parent_row = conn.execute(
        """
        SELECT t.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name,
               cc.name AS credit_card_name, cc.color AS credit_card_color, cc.last4 AS credit_card_last4,
               ba.name AS bank_account_name, ba.color AS bank_account_color, ba.last4 AS bank_account_last4,
               0 AS split_group_count
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN subcategories s ON s.id = t.subcategory_id
        LEFT JOIN credit_cards cc ON cc.id = t.credit_card_id
        LEFT JOIN bank_accounts ba ON ba.id = t.bank_account_id
        WHERE t.id = ?
        """,
        (parent_id,),
    ).fetchone()
    child_rows = conn.execute(
        """
        SELECT t.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name,
               cc.name AS credit_card_name, cc.color AS credit_card_color, cc.last4 AS credit_card_last4,
               ba.name AS bank_account_name, ba.color AS bank_account_color, ba.last4 AS bank_account_last4
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN subcategories s ON s.id = t.subcategory_id
        LEFT JOIN credit_cards cc ON cc.id = t.credit_card_id
        LEFT JOIN bank_accounts ba ON ba.id = t.bank_account_id
        WHERE t.parent_tx_id = ?
        ORDER BY t.id ASC
        """,
        (parent_id,),
    ).fetchall()
    cnt = len(child_rows)
    children_dicts = []
    for r in child_rows:
        d = dict(r)
        d["split_group_count"] = cnt
        children_dicts.append(d)
    parent_dict = _annotate_tx_budget_rows(conn, [dict(parent_row)])[0]
    children_annotated = _annotate_tx_budget_rows(conn, children_dicts) if children_dicts else []
    return {"parent": parent_dict, "children": children_annotated}


@router.get("/api/transactions/{tx_id}/split")
def get_transaction_split(tx_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT id, parent_tx_id FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")
        parent_id = row["parent_tx_id"] if row["parent_tx_id"] is not None else row["id"]
        return _fetch_split_bundle(conn, parent_id)


@router.post("/api/transactions/{tx_id}/split")
def split_transaction(
    tx_id: int,
    payload: TransactionSplitRequest,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")
        if row["parent_tx_id"] is not None:
            raise HTTPException(status_code=400, detail="No se puede dividir una sub-transacción ya dividida.")

        confirmed_rec = conn.execute(
            """
            SELECT id FROM transaction_reconciliations
            WHERE status = 'confirmed' AND (source_tx_id = ? OR target_tx_id = ?)
            LIMIT 1
            """,
            (tx_id, tx_id),
        ).fetchone()
        if confirmed_rec:
            raise HTTPException(
                status_code=409,
                detail="Desvincula la conciliación confirmada antes de dividir este movimiento.",
            )

        conn.execute(
            """
            DELETE FROM transaction_reconciliations
            WHERE status = 'suggested' AND (source_tx_id = ? OR target_tx_id = ?)
            """,
            (tx_id, tx_id),
        )

        total_target = abs(int(row["valor_cuota"]))
        parts_sum = sum(p.amount for p in payload.parts)
        if parts_sum != total_target:
            raise HTTPException(
                status_code=400,
                detail=f"La suma de las partes ({parts_sum}) debe ser igual al monto del movimiento ({total_target}).",
            )

        # Si ya estaba dividido, reemplazar atómicamente sus hijos
        if row["categorized_by"] == "split_parent":
            existing_children = conn.execute(
                "SELECT id FROM transactions WHERE parent_tx_id = ?",
                (tx_id,),
            ).fetchall()
            cleanup_reconciliations_for_deleted_txs(conn, [int(c["id"]) for c in existing_children])
            conn.execute("DELETE FROM transactions WHERE parent_tx_id = ?", (tx_id,))

        conn.execute(
            """
            UPDATE transactions
            SET exclude_from_summary = ?, categorized_by = 'split_parent', updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (True, tx_id),
        )

        cuota_sign = -1 if int(row["valor_cuota"]) < 0 else 1
        orig_monto = int(row["monto"] or 0)
        monto_sign = -1 if orig_monto < 0 else 1
        abs_orig_monto = abs(orig_monto)
        remaining_monto = abs_orig_monto
        num_parts = len(payload.parts)

        for idx, part in enumerate(payload.parts, start=1):
            child_vc = cuota_sign * part.amount
            if total_target > 0 and abs_orig_monto != total_target:
                if idx == num_parts:
                    child_abs_monto = remaining_monto
                else:
                    child_abs_monto = round(abs_orig_monto * part.amount / total_target)
                    remaining_monto -= child_abs_monto
                child_monto = monto_sign * child_abs_monto
            else:
                child_monto = child_vc

            tx_type = part.tx_type
            cat_id = part.category_id
            sub_id = part.subcategory_id
            third = (part.third_party_name or "").strip() or None
            if tx_type in ("pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio", "terceros"):
                cat_id = None
                sub_id = None
            if tx_type != "terceros":
                third = None
            cat_by = "uncategorized" if (tx_type == "gasto" and cat_id is None) else "manual"
            desc_clean = part.description.strip()
            notes = (part.notes or "").strip() or None
            dedup_key = f"split:{tx_id}:{idx}:{uuid4().hex[:8]}"

            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, occurrence_index, account_type, credit_card_id, bank_account_id, purchase_date,
                    purchase_month, billing_cycle, description_raw, description_clean,
                    titular_adicional, monto, saldo, is_income, cuotas_pendientes, valor_cuota,
                    tx_type, category_id, subcategory_id, third_party_name, notes,
                    exclude_from_summary, categorized_by, upload_id, parent_tx_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dedup_key,
                    idx,
                    row["account_type"],
                    row["credit_card_id"],
                    row["bank_account_id"] if "bank_account_id" in row.keys() else None,
                    row["purchase_date"],
                    row["purchase_month"],
                    row["billing_cycle"],
                    row["description_raw"],
                    desc_clean,
                    row["titular_adicional"],
                    child_monto,
                    None,
                    bool(row["is_income"]),
                    row["cuotas_pendientes"],
                    child_vc,
                    tx_type,
                    cat_id,
                    sub_id,
                    third,
                    notes,
                    False,
                    cat_by,
                    row["upload_id"],
                    tx_id,
                ),
            )

        return _fetch_split_bundle(conn, tx_id)


@router.delete("/api/transactions/{tx_id}/split")
def unsplit_transaction(tx_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT id, parent_tx_id FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")
        parent_id = row["parent_tx_id"] if row["parent_tx_id"] is not None else row["id"]
        parent = conn.execute("SELECT * FROM transactions WHERE id = ?", (parent_id,)).fetchone()
        if not parent:
            raise HTTPException(status_code=404, detail="Movimiento padre no encontrado.")

        child_rows = conn.execute(
            "SELECT id FROM transactions WHERE parent_tx_id = ?",
            (parent_id,),
        ).fetchall()
        cleanup_reconciliations_for_deleted_txs(conn, [int(c["id"]) for c in child_rows])
        del_cur = conn.execute("DELETE FROM transactions WHERE parent_tx_id = ?", (parent_id,))
        if del_cur.rowcount == 0 and parent["categorized_by"] != "split_parent":
            raise HTTPException(status_code=400, detail="El movimiento no está dividido.")

        restored_cat_by = (
            "uncategorized"
            if (parent["tx_type"] == "gasto" and parent["category_id"] is None)
            else "manual"
        )
        conn.execute(
            """
            UPDATE transactions
            SET exclude_from_summary = ?, categorized_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (False, restored_cat_by, parent_id),
        )
    return {"unsplit": True, "restored_tx_id": parent_id}


@router.get("/api/export/transactions.csv")
def export_transactions_csv(
    month: str | None = None,
    months: str | None = None,
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    tx_type: str = "all",
    titular: str = "all",
    category_id: str | None = None,
    subcategory_id: str | None = None,
    only_uncategorized: bool = False,
    budget_scope: Literal["all", "in_budget", "out_budget"] = "all",
    upload_id: int | None = None,
    search: str | None = None,
    include_split_parents: bool = False,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    where, params = _build_tx_filters(
        month=month, months=months, month_mode=month_mode, account_type=account_type,
        credit_card_id=credit_card_id, bank_account_id=bank_account_id, tx_type=tx_type,
        titular=titular, category_id=category_id, subcategory_id=subcategory_id,
        only_uncategorized=only_uncategorized, upload_id=upload_id, search=search,
        include_split_parents=include_split_parents,
    )

    with runtime_conn(tenant_id) as conn:
        rows = conn.execute(
            f"""
            SELECT t.*, COALESCE(c.name, '') AS category_name,
                   COALESCE(s.name, '') AS subcategory_name
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            WHERE {' AND '.join(where)}
            ORDER BY t.purchase_date DESC, t.id DESC
            """,
            params,
        ).fetchall()
        if budget_scope != "all":
            annotated = _annotate_tx_budget_rows(conn, [dict(r) for r in rows], month_mode=month_mode)
            want_in = budget_scope == "in_budget"
            rows = [r for r in annotated if bool(r["in_budget"]) is want_in]

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM para Excel en Windows
    writer = csv.writer(buf, delimiter=";")
    writer.writerow([
        "Fecha", "Ciclo", "Cuenta", "Descripción", "Tarjeta", "Tipo",
        "Categoría", "Subcategoría", "Tercero", "Cuotas Pend.", "Valor Cuota", "Monto Total", "Saldo"
    ])
    for r in rows:
        writer.writerow([
            sanitize_csv_cell(v)
            for v in (
                r["purchase_date"], r["billing_cycle"], r["account_type"], r["description_clean"],
                r["titular_adicional"], r["tx_type"], r["category_name"], r["subcategory_name"],
                r["third_party_name"] or "", r["cuotas_pendientes"], r["valor_cuota"], r["monto"],
                "" if r["saldo"] is None else r["saldo"],
            )
        ])

    safe_month = re.sub(r"[^A-Za-z0-9_-]", "", month or "todos") or "todos"
    filename = f"gastos_{safe_month}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
