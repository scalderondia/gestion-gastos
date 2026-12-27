from __future__ import annotations

from datetime import datetime, timezone
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_auth
from app.db import get_conn
from app.helpers import _read_settings, _read_workspace, _upsert_setting
from app.schemas import (
    CreditCardCreate,
    CreditCardUpdate,
    FixedExpenseCreate,
    FixedExpensePatch,
    OnboardingCompleteRequest,
    SettingsPatch,
    WorkspacePatch,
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
            "default_partner_income",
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
        if payload.subcategory_id is not None:
            sub_ok = conn.execute(
                "SELECT 1 FROM subcategories WHERE id = ?", (payload.subcategory_id,)
            ).fetchone()
            if not sub_ok:
                raise HTTPException(status_code=404, detail="Subcategoría no encontrada.")
        cur = conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, subcategory_id, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                payload.name.strip(),
                payload.amount,
                payload.entry_type,
                1 if payload.is_active else 0,
                active_months,
                payload.subcategory_id,
                payload.notes,
            ),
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
        if payload.clear_subcategory:
            subcategory_id = None
        elif "subcategory_id" in payload.model_fields_set:
            if payload.subcategory_id is not None:
                sub_ok = conn.execute(
                    "SELECT 1 FROM subcategories WHERE id = ?", (payload.subcategory_id,)
                ).fetchone()
                if not sub_ok:
                    raise HTTPException(status_code=404, detail="Subcategoría no encontrada.")
            subcategory_id = payload.subcategory_id
        else:
            subcategory_id = row["subcategory_id"]
        notes = payload.notes if payload.notes is not None else row["notes"]
        conn.execute(
            "UPDATE fixed_expenses SET name=?, amount=?, is_active=?, active_months=?, subcategory_id=?, notes=? WHERE id=?",
            (name, amount, is_active, active_months, subcategory_id, notes, fx_id),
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


@router.get("/api/workspace")
def get_workspace():
    with get_conn() as conn:
        return _read_workspace(conn)


@router.patch("/api/workspace")
def update_workspace(payload: WorkspacePatch):
    with get_conn() as conn:
        if payload.workspace_name is not None:
            _upsert_setting(conn, "workspace_name", payload.workspace_name)
        if payload.workspace_type is not None:
            _upsert_setting(conn, "workspace_type", payload.workspace_type)
        if payload.default_currency is not None:
            _upsert_setting(conn, "default_currency", payload.default_currency)
        return _read_workspace(conn)


@router.post("/api/onboarding/skip")
def skip_onboarding():
    with get_conn() as conn:
        _upsert_setting(conn, "onboarding_skipped", "1")
        return _read_workspace(conn)


@router.post("/api/onboarding/complete")
def complete_onboarding(payload: OnboardingCompleteRequest):
    acc = payload.initial_account
    if acc.account_type == "credit_card" and not (acc.name or "").strip():
        raise HTTPException(
            status_code=422,
            detail="Debes ingresar un nombre para la tarjeta de crédito.",
        )

    with get_conn() as conn:
        completed_at = datetime.now(timezone.utc).isoformat()
        _upsert_setting(conn, "workspace_name", payload.workspace_name)
        _upsert_setting(conn, "workspace_type", payload.workspace_type)
        _upsert_setting(conn, "default_currency", payload.default_currency)
        _upsert_setting(conn, "onboarding_completed", "1")
        _upsert_setting(conn, "onboarding_skipped", "0")
        _upsert_setting(conn, "onboarding_completed_at", completed_at)

        initial_account: dict
        if acc.account_type == "credit_card":
            card_name = (acc.name or "").strip()
            bank_name = (acc.bank or "").strip() or "Falabella"
            cards = conn.execute("SELECT * FROM credit_cards ORDER BY id ASC").fetchall()
            updated_in_place = False
            if len(cards) == 1 and cards[0]["name"] == "CMR Falabella":
                card_id = cards[0]["id"]
                has_card_tx = (
                    conn.execute(
                        "SELECT 1 FROM transactions WHERE credit_card_id = ? LIMIT 1",
                        (card_id,),
                    ).fetchone()
                    is not None
                )
                has_card_up = (
                    conn.execute(
                        "SELECT 1 FROM uploads WHERE credit_card_id = ? LIMIT 1",
                        (card_id,),
                    ).fetchone()
                    is not None
                )
                if not has_card_tx and not has_card_up:
                    conn.execute(
                        """
                        UPDATE credit_cards
                        SET name = ?, bank = ?, last4 = ?, credit_limit = ?,
                            billing_day = ?, due_day = ?, color = ?, is_active = 1
                        WHERE id = ?
                        """,
                        (
                            card_name,
                            bank_name,
                            acc.last4,
                            acc.credit_limit,
                            acc.billing_day,
                            acc.due_day,
                            acc.color,
                            card_id,
                        ),
                    )
                    updated_in_place = True
                    target_id = card_id
            if not updated_in_place:
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO credit_cards (name, bank, last4, credit_limit, billing_day, due_day, color, is_active)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            card_name,
                            bank_name,
                            acc.last4,
                            acc.credit_limit,
                            acc.billing_day,
                            acc.due_day,
                            acc.color,
                        ),
                    )
                    target_id = cur.lastrowid
                except sqlite3.IntegrityError as exc:
                    raise HTTPException(status_code=400, detail="Ya existe una tarjeta con ese nombre.") from exc

            if acc.credit_limit > 0 and (updated_in_place or len(cards) == 0):
                _upsert_setting(conn, "cmr_credit_limit", str(acc.credit_limit))

            card_row = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (target_id,)).fetchone()
            initial_account = {"account_type": "credit_card", **dict(card_row)}
        elif acc.account_type == "debit_checking":
            bank_name = (acc.bank or "").strip()
            _upsert_setting(conn, "primary_bank", bank_name)
            _upsert_setting(conn, "initial_balance_debit", str(acc.initial_balance))
            initial_account = {
                "account_type": "debit_checking",
                "bank": bank_name,
                "initial_balance": acc.initial_balance,
            }
        elif acc.account_type == "mercado_pago":
            _upsert_setting(conn, "initial_balance_mercado_pago", str(acc.initial_balance))
            initial_account = {
                "account_type": "mercado_pago",
                "initial_balance": acc.initial_balance,
            }
        else:
            _upsert_setting(conn, "initial_balance_cash", str(acc.initial_balance))
            initial_account = {
                "account_type": "cash",
                "initial_balance": acc.initial_balance,
            }

        return {
            "workspace": _read_workspace(conn),
            "initial_account": initial_account,
        }
