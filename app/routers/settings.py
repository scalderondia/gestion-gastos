from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_auth
from app.db import get_conn
from app.helpers import _read_settings
from app.schemas import (
    CreditCardCreate,
    CreditCardUpdate,
    FixedExpenseCreate,
    FixedExpensePatch,
    SettingsPatch,
)

router = APIRouter(tags=["settings"], dependencies=[Depends(require_auth)])


@router.get("/api/settings")
def get_settings():
    with get_conn() as conn:
        return _read_settings(conn)


@router.patch("/api/settings")
def update_settings(payload: SettingsPatch):
    with get_conn() as conn:
        for key in (
            "cmr_credit_limit",
            "initial_balance_mercado_pago",
            "initial_balance_cash",
            "investment_balance_fintual",
            "emergency_fund_target_months",
        ):
            val = getattr(payload, key)
            if val is not None:
                conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(val)),
                )
        return _read_settings(conn)


@router.get("/api/credit-cards")
def list_credit_cards(active_only: bool = Query(default=False)):
    with get_conn() as conn:
        if active_only:
            rows = conn.execute(
                "SELECT * FROM credit_cards WHERE is_active = 1 ORDER BY id ASC"
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM credit_cards ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


@router.post("/api/credit-cards", status_code=201)
def create_credit_card(payload: CreditCardCreate):
    with get_conn() as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO credit_cards (name, bank, last4, credit_limit, billing_day, due_day, color, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.name.strip(),
                    payload.bank.strip(),
                    payload.last4,
                    payload.credit_limit,
                    payload.billing_day,
                    payload.due_day,
                    payload.color,
                    payload.is_active,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="Ya existe una tarjeta con ese nombre.") from exc
        row = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


@router.patch("/api/credit-cards/{card_id}")
@router.put("/api/credit-cards/{card_id}")
def update_credit_card(card_id: int, payload: CreditCardUpdate):
    updates = payload.model_dump(exclude_unset=True)
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        if updates:
            fields: list[str] = []
            vals: list = []
            for key, val in updates.items():
                if key in ("name", "bank") and isinstance(val, str):
                    val = val.strip()
                fields.append(f"{key} = ?")
                vals.append(val)
            vals.append(card_id)
            try:
                conn.execute(
                    f"UPDATE credit_cards SET {', '.join(fields)} WHERE id = ?",
                    vals,
                )
            except sqlite3.IntegrityError as exc:
                raise HTTPException(status_code=400, detail="Ya existe una tarjeta con ese nombre.") from exc
        row = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
    return dict(row)


@router.delete("/api/credit-cards/{card_id}")
def delete_credit_card(card_id: int):
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        conn.execute("DELETE FROM credit_cards WHERE id = ?", (card_id,))
    return {"status": "success", "deleted_id": card_id}


@router.get("/api/fixed-expenses")
def list_fixed_expenses():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM fixed_expenses ORDER BY amount DESC, id ASC").fetchall()
    return [dict(r) for r in rows]


def _normalize_active_months(raw: str | None) -> str | None:
    if raw is None:
        return None
    parts = sorted({int(p.strip()) for p in raw.split(",") if p.strip().isdigit() and 1 <= int(p.strip()) <= 12})
    return ",".join(str(m) for m in parts) if parts else None


@router.post("/api/fixed-expenses")
def create_fixed_expense(payload: FixedExpenseCreate):
    active_months = _normalize_active_months(payload.active_months)
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (payload.name.strip(), payload.amount, payload.entry_type, 1 if payload.is_active else 0, active_months, payload.notes),
        )
        row = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


@router.patch("/api/fixed-expenses/{fx_id}")
def update_fixed_expense(fx_id: int, payload: FixedExpensePatch):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (fx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Gasto fijo no encontrado.")
        name = payload.name.strip() if payload.name is not None else row["name"]
        amount = payload.amount if payload.amount is not None else row["amount"]
        is_active = (1 if payload.is_active else 0) if payload.is_active is not None else row["is_active"]
        active_months = _normalize_active_months(payload.active_months) if "active_months" in payload.model_fields_set else row["active_months"]
        notes = payload.notes if payload.notes is not None else row["notes"]
        conn.execute(
            "UPDATE fixed_expenses SET name=?, amount=?, is_active=?, active_months=?, notes=? WHERE id=?",
            (name, amount, is_active, active_months, notes, fx_id),
        )
        updated = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (fx_id,)).fetchone()
    return dict(updated)


@router.delete("/api/fixed-expenses/{fx_id}")
def delete_fixed_expense(fx_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM fixed_expenses WHERE id=?", (fx_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Gasto fijo no encontrado.")
    return {"deleted": True}
