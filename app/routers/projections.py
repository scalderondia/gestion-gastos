from __future__ import annotations

from datetime import datetime as _dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_auth
from app.billing import require_pro_plan
from app.db_runtime import get_tenant_user_id, runtime_conn
from app.helpers import (
    _import_fixed_expenses_for_month,
    _import_third_party_for_month,
    ensure_month_pending_items_seeded,
)
from app.projections import (
    FUTURE_SUMMARY_MONTHS,
    add_months,
    build_installment_projections,
    simulate_what_if_projections,
    sync_variable_expenses_from_history,
)
from app.schemas import PartnerIncomeSet, PendingItemCreate, PendingItemPatch, ProjectionSimulateRequest

router = APIRouter(tags=["projections", "pending-items"], dependencies=[Depends(require_auth)])


def _is_open_in_month(row: dict, ym: str) -> bool:
    """Devuelve True si el pendiente seguía abierto al cierre del mes `ym`."""
    if not row.get("is_done"):
        return True
    settled = (row.get("settled_month") or "").strip()
    return bool(settled and settled > ym)


@router.get("/api/projections")
def get_projections(
    months_ahead: int = Query(default=12, ge=1, le=36),
    titular: Literal["all", "Titular", "Adicional"] = "all",
    reference_cycle: str | None = None,
    scenario: Literal["plan", "history"] = "plan",
    credit_card_id: int | None = None,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        return build_installment_projections(
            conn,
            reference_cycle=reference_cycle,
            months_ahead=months_ahead,
            titular_filter=titular,
            scenario=scenario,
            credit_card_id=credit_card_id,
        )


@router.post("/api/projections/simulate", dependencies=[Depends(require_pro_plan)])
def simulate_projections(
    payload: ProjectionSimulateRequest,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        baseline = build_installment_projections(
            conn,
            reference_cycle=payload.reference_cycle,
            months_ahead=payload.months_ahead,
            titular_filter=payload.titular,
            scenario=payload.scenario,
            credit_card_id=payload.credit_card_id,
        )
    return simulate_what_if_projections(
        baseline,
        new_purchases=[p.model_dump() for p in payload.new_purchases],
        prepayments=[p.model_dump() for p in payload.prepayments],
    )


@router.put("/api/projections/partner-income/{month}")
def set_partner_income(
    month: str,
    payload: PartnerIncomeSet,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        conn.execute(
            f"INSERT INTO projection_partner_incomes (month, amount) VALUES (?, ?) "
            f"ON CONFLICT({conn.upsert_conflict_cols('month')}) DO UPDATE SET amount = excluded.amount",
            (month.strip(), payload.amount),
        )
    return {"month": month.strip(), "amount": payload.amount}


@router.post("/api/projections/sync-variable-history")
def sync_variable_history(
    reference_cycle: str | None = None,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        items = sync_variable_expenses_from_history(conn, reference_cycle=reference_cycle)
        return {"status": "ok", "synced_count": len(items), "items": items}


@router.get("/api/pending-items")
def list_pending_items(
    month: str = Query(...),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    ym = month.strip()
    current_ym = _dt.now().strftime("%Y-%m")
    max_future_ym = add_months(current_ym, FUTURE_SUMMARY_MONTHS)
    with runtime_conn(tenant_id) as conn:
        rows = conn.execute(
            "SELECT * FROM pending_items WHERE month = ? ORDER BY amount DESC, id ASC",
            (ym,),
        ).fetchall()
        needs_seed = False
        if current_ym <= ym <= max_future_ym and not rows:
            has_tx = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
            if has_tx:
                already_seeded = conn.execute(
                    "SELECT 1 FROM app_settings WHERE key = ?",
                    (f"pending_auto_seeded:{ym}",),
                ).fetchone()
                needs_seed = already_seeded is None
        carryover_rows = []
        if ym <= current_ym:
            carryover_rows = conn.execute(
                """
                SELECT * FROM pending_items
                WHERE month < ? AND (is_done = FALSE OR settled_month >= ?)
                ORDER BY month DESC, amount DESC, id ASC
                """,
                (ym, ym),
            ).fetchall()
        forwarded_rows = conn.execute(
            """
            SELECT * FROM pending_items
            WHERE origin_month IS NOT NULL
              AND origin_month <= ?
              AND month > ?
              AND (is_done = FALSE OR settled_month >= ?)
            ORDER BY amount DESC, id ASC
            """,
            (ym, ym, ym),
        ).fetchall()

    carryover_items = []
    for r in carryover_rows:
        d = dict(r)
        stored_origin = (d.get("origin_month") or "").strip()
        d["is_carryover"] = True
        d["origin_month"] = stored_origin if (stored_origin and stored_origin < d["month"]) else d["month"]
        d["is_forwarded"] = False
        d["forwarded_to_month"] = None
        d["is_open_in_view"] = _is_open_in_month(d, ym)
        carryover_items.append(d)
    carryover_items.sort(key=lambda x: (0 if x["is_open_in_view"] else 1, -(int(x["amount"])), x["id"]))

    own_items = []
    for r in rows:
        d = dict(r)
        stored_origin = (d.get("origin_month") or "").strip()
        is_manual_carry = bool(stored_origin and stored_origin < d["month"])
        d["is_carryover"] = is_manual_carry
        d["origin_month"] = stored_origin if is_manual_carry else d["month"]
        d["is_forwarded"] = False
        d["forwarded_to_month"] = None
        d["is_open_in_view"] = _is_open_in_month(d, ym)
        own_items.append(d)
    for r in forwarded_rows:
        d = dict(r)
        stored_origin = (d.get("origin_month") or "").strip()
        d["is_carryover"] = bool(stored_origin and stored_origin < ym)
        d["origin_month"] = stored_origin or d["month"]
        d["is_forwarded"] = True
        d["forwarded_to_month"] = d["month"]
        d["is_open_in_view"] = _is_open_in_month(d, ym)
        own_items.append(d)
    own_items.sort(key=lambda x: (0 if x["is_open_in_view"] else 1, -(int(x["amount"])), x["id"]))

    items = carryover_items + own_items
    payable_total = sum(int(r["amount"]) for r in items if r["direction"] == "payable" and r["is_open_in_view"])
    receivable_total = sum(int(r["amount"]) for r in items if r["direction"] == "receivable" and r["is_open_in_view"])
    carryover_payable_total = sum(
        int(r["amount"]) for r in items if r["is_carryover"] and r["direction"] == "payable" and r["is_open_in_view"]
    )
    carryover_receivable_total = sum(
        int(r["amount"]) for r in items if r["is_carryover"] and r["direction"] == "receivable" and r["is_open_in_view"]
    )
    return {
        "month": ym,
        "items": items,
        "needs_seed": needs_seed,
        "payable_total": payable_total,
        "receivable_total": receivable_total,
        "carryover_payable_total": carryover_payable_total,
        "carryover_receivable_total": carryover_receivable_total,
    }


@router.post("/api/pending-items/seed")
def seed_pending_items(
    month: str | None = Query(default=None),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    """Siembra de forma idempotente los pendientes auto-generados para el mes indicado o [actual, siguiente]."""
    current_ym = _dt.now().strftime("%Y-%m")
    next_ym = add_months(current_ym, 1)
    with runtime_conn(tenant_id) as conn:
        if month is not None and month.strip():
            target_months = [month.strip()]
            seeded_months = [m for m in target_months if ensure_month_pending_items_seeded(conn, m)]
        else:
            target_months = [current_ym, next_ym]
            has_tx = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
            seeded_months = (
                [m for m in target_months if ensure_month_pending_items_seeded(conn, m)]
                if has_tx
                else []
            )
    return {"seeded_months": seeded_months, "months": target_months}


@router.post("/api/pending-items")
def create_pending_item(
    payload: PendingItemCreate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        item_id = conn.insert_returning_id(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, notes) VALUES (?, ?, ?, ?, FALSE, ?)",
            (payload.month.strip(), payload.name.strip(), payload.amount, payload.direction, payload.notes),
        )
        row = conn.execute("SELECT * FROM pending_items WHERE id=?", (item_id,)).fetchone()
    return dict(row)


@router.patch("/api/pending-items/{item_id}")
def update_pending_item(
    item_id: int,
    payload: PendingItemPatch,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT * FROM pending_items WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Pendiente no encontrado.")
        new_month = payload.month.strip() if payload.month is not None else row["month"]
        existing_origin = (row["origin_month"] if "origin_month" in row.keys() else None) or None
        if new_month != row["month"]:
            base_origin = existing_origin or row["month"]
            origin_month = base_origin if base_origin < new_month else None
        else:
            origin_month = existing_origin
        name = payload.name.strip() if payload.name is not None else row["name"]
        amount = payload.amount if payload.amount is not None else row["amount"]
        is_done = bool(payload.is_done) if payload.is_done is not None else bool(row["is_done"])
        if payload.is_done is True:
            settled_month = (payload.settled_month or "").strip() or new_month
        elif payload.is_done is False:
            settled_month = None
        elif "settled_month" in payload.model_fields_set:
            settled_month = (payload.settled_month or "").strip() or None
        else:
            settled_month = row["settled_month"]
        notes = payload.notes if payload.notes is not None else row["notes"]
        conn.execute(
            "UPDATE pending_items SET month=?, origin_month=?, name=?, amount=?, is_done=?, settled_month=?, notes=? WHERE id=?",
            (new_month, origin_month, name, amount, is_done, settled_month, notes, item_id),
        )
        updated = conn.execute("SELECT * FROM pending_items WHERE id=?", (item_id,)).fetchone()
    return dict(updated)


@router.delete("/api/pending-items/{item_id}")
def delete_pending_item(item_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        cur = conn.execute("DELETE FROM pending_items WHERE id=?", (item_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Pendiente no encontrado.")
    return {"deleted": True}


@router.post("/api/pending-items/import-third-party")
def import_third_party_pending_items(
    month: str = Query(...),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    """Importa a pending_items (Por Cobrar) las cuotas de terceros vigentes en el mes indicado sin duplicar."""
    ym = month.strip()
    with runtime_conn(tenant_id) as conn:
        return _import_third_party_for_month(conn, ym)


@router.post("/api/pending-items/import-fixed-expenses")
def import_fixed_expenses_pending_items(
    month: str = Query(...),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    """Importa a pending_items (Por Pagar) los gastos fijos activos del mes, marcando como pagados los que ya aparecen en movimientos."""
    ym = month.strip()
    with runtime_conn(tenant_id) as conn:
        return _import_fixed_expenses_for_month(conn, ym)
