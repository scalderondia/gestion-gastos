from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_auth
from app.billing import enforce_free_account_limit
from app.db_runtime import DBIntegrityError, get_tenant_user_id, runtime_conn
from app.helpers import _read_settings, _read_workspace, _upsert_setting
from app.schemas import (
    BankAccountCreate,
    BankAccountUpdate,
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
def get_settings(tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        return _read_settings(conn)


@router.patch("/api/settings")
def update_settings(payload: SettingsPatch, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        for key in (
            "cmr_credit_limit",
            "initial_balance_mercado_pago",
            "initial_balance_cash",
            "investment_balance_fintual",
            "emergency_fund_target_months",
        ):
            val = getattr(payload, key)
            if val is not None:
                _upsert_setting(conn, key, str(val))
        return _read_settings(conn)


@router.get("/api/credit-cards")
def list_credit_cards(
    active_only: bool = Query(default=False),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        where_clause = "WHERE c.is_active = TRUE" if active_only else ""
        rows = conn.execute(
            f"""
            SELECT
                c.*,
                (SELECT COUNT(*) FROM transactions t WHERE t.credit_card_id = c.id) AS tx_count,
                (SELECT COUNT(*) FROM uploads u WHERE u.credit_card_id = c.id) AS upload_count
            FROM credit_cards c
            {where_clause}
            ORDER BY c.id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/credit-cards", status_code=201)
def create_credit_card(payload: CreditCardCreate, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        if bool(payload.is_active):
            enforce_free_account_limit(conn, tenant_id, "credit_cards")
        try:
            card_id = conn.insert_returning_id(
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
                    bool(payload.is_active),
                ),
            )
        except DBIntegrityError as exc:
            raise HTTPException(status_code=400, detail="Ya existe una tarjeta con ese nombre.") from exc
        row = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
    return dict(row)


@router.patch("/api/credit-cards/{card_id}")
@router.put("/api/credit-cards/{card_id}")
def update_credit_card(
    card_id: int,
    payload: CreditCardUpdate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    updates = payload.model_dump(exclude_unset=True)
    with runtime_conn(tenant_id) as conn:
        existing = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        if not bool(existing["is_active"]) and bool(updates.get("is_active")):
            enforce_free_account_limit(conn, tenant_id, "credit_cards")
        if updates:
            fields: list[str] = []
            vals: list = []
            for key, val in updates.items():
                if key in ("name", "bank") and isinstance(val, str):
                    val = val.strip()
                elif key == "is_active" and val is not None:
                    val = bool(val)
                fields.append(f"{key} = ?")
                vals.append(val)
            vals.append(card_id)
            try:
                conn.execute(
                    f"UPDATE credit_cards SET {', '.join(fields)} WHERE id = ?",
                    vals,
                )
            except DBIntegrityError as exc:
                raise HTTPException(status_code=400, detail="Ya existe una tarjeta con ese nombre.") from exc
        row = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
    return dict(row)


@router.delete("/api/credit-cards/{card_id}")
def delete_credit_card(card_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        existing = conn.execute("SELECT id FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        conn.execute("DELETE FROM credit_cards WHERE id = ?", (card_id,))
    return {"status": "success", "deleted_id": card_id}


@router.get("/api/bank-accounts")
def list_bank_accounts(
    active_only: bool = Query(default=False),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        if active_only:
            rows = conn.execute(
                "SELECT * FROM bank_accounts WHERE is_active = TRUE ORDER BY id ASC"
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM bank_accounts ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


@router.post("/api/bank-accounts", status_code=201)
def create_bank_account(payload: BankAccountCreate, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        if bool(payload.is_active):
            enforce_free_account_limit(conn, tenant_id, "bank_accounts")
        try:
            ba_id = conn.insert_returning_id(
                """
                INSERT INTO bank_accounts (name, bank, account_type, account_number, last4, initial_balance, color, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.name.strip(),
                    payload.bank.strip(),
                    payload.account_type,
                    payload.account_number,
                    payload.last4,
                    payload.initial_balance,
                    payload.color,
                    bool(payload.is_active),
                ),
            )
        except DBIntegrityError as exc:
            raise HTTPException(status_code=400, detail="Ya existe una cuenta bancaria con ese nombre.") from exc
        row = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (ba_id,)).fetchone()
    return dict(row)


@router.patch("/api/bank-accounts/{account_id}")
@router.put("/api/bank-accounts/{account_id}")
def update_bank_account(
    account_id: int,
    payload: BankAccountUpdate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    updates = payload.model_dump(exclude_unset=True)
    with runtime_conn(tenant_id) as conn:
        existing = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (account_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Cuenta bancaria no encontrada.")
        if not bool(existing["is_active"]) and bool(updates.get("is_active")):
            enforce_free_account_limit(conn, tenant_id, "bank_accounts")
        if updates:
            fields: list[str] = []
            vals: list = []
            for key, val in updates.items():
                if key in ("name", "bank") and isinstance(val, str):
                    val = val.strip()
                elif key == "is_active" and val is not None:
                    val = bool(val)
                fields.append(f"{key} = ?")
                vals.append(val)
            vals.append(account_id)
            try:
                conn.execute(
                    f"UPDATE bank_accounts SET {', '.join(fields)} WHERE id = ?",
                    vals,
                )
            except DBIntegrityError as exc:
                raise HTTPException(status_code=400, detail="Ya existe una cuenta bancaria con ese nombre.") from exc
        row = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (account_id,)).fetchone()
    return dict(row)


@router.delete("/api/bank-accounts/{account_id}")
def delete_bank_account(account_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        existing = conn.execute("SELECT id FROM bank_accounts WHERE id = ?", (account_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Cuenta bancaria no encontrada.")
        conn.execute("DELETE FROM bank_accounts WHERE id = ?", (account_id,))
    return {"status": "success", "deleted_id": account_id}


@router.get("/api/fixed-expenses")
def list_fixed_expenses(tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        rows = conn.execute("SELECT * FROM fixed_expenses ORDER BY amount DESC, id ASC").fetchall()
    return [dict(r) for r in rows]


def _normalize_active_months(raw: str | None) -> str | None:
    if raw is None:
        return None
    parts = sorted({int(p.strip()) for p in raw.split(",") if p.strip().isdigit() and 1 <= int(p.strip()) <= 12})
    return ",".join(str(m) for m in parts) if parts else None


@router.post("/api/fixed-expenses")
def create_fixed_expense(payload: FixedExpenseCreate, tenant_id: str | None = Depends(get_tenant_user_id)):
    active_months = _normalize_active_months(payload.active_months)
    with runtime_conn(tenant_id) as conn:
        fx_id = conn.insert_returning_id(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (payload.name.strip(), payload.amount, payload.entry_type, bool(payload.is_active), active_months, payload.notes),
        )
        row = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (fx_id,)).fetchone()
    return dict(row)


@router.patch("/api/fixed-expenses/{fx_id}")
def update_fixed_expense(
    fx_id: int,
    payload: FixedExpensePatch,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (fx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Gasto fijo no encontrado.")
        name = payload.name.strip() if payload.name is not None else row["name"]
        amount = payload.amount if payload.amount is not None else row["amount"]
        is_active = bool(payload.is_active) if payload.is_active is not None else bool(row["is_active"])
        active_months = _normalize_active_months(payload.active_months) if "active_months" in payload.model_fields_set else row["active_months"]
        notes = payload.notes if payload.notes is not None else row["notes"]
        conn.execute(
            "UPDATE fixed_expenses SET name=?, amount=?, is_active=?, active_months=?, notes=? WHERE id=?",
            (name, amount, is_active, active_months, notes, fx_id),
        )
        updated = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (fx_id,)).fetchone()
    return dict(updated)


@router.delete("/api/fixed-expenses/{fx_id}")
def delete_fixed_expense(fx_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        cur = conn.execute("DELETE FROM fixed_expenses WHERE id=?", (fx_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Gasto fijo no encontrado.")
    return {"deleted": True}


@router.get("/api/workspace")
def get_workspace(tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        return _read_workspace(conn)


@router.patch("/api/workspace")
def update_workspace(payload: WorkspacePatch, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        if payload.workspace_name is not None:
            _upsert_setting(conn, "workspace_name", payload.workspace_name)
        if payload.workspace_type is not None:
            _upsert_setting(conn, "workspace_type", payload.workspace_type)
        if payload.default_currency is not None:
            _upsert_setting(conn, "default_currency", payload.default_currency)
        return _read_workspace(conn)


@router.post("/api/onboarding/skip")
def skip_onboarding(tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        _upsert_setting(conn, "onboarding_skipped", "1")
        return _read_workspace(conn)


@router.post("/api/onboarding/complete")
def complete_onboarding(
    payload: OnboardingCompleteRequest,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    acc = payload.initial_account
    if acc.account_type == "credit_card" and not (acc.name or "").strip():
        raise HTTPException(
            status_code=422,
            detail="Debes ingresar un nombre para la tarjeta de crédito.",
        )

    with runtime_conn(tenant_id) as conn:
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
                            billing_day = ?, due_day = ?, color = ?, is_active = TRUE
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
                    target_id = conn.insert_returning_id(
                        """
                        INSERT INTO credit_cards (name, bank, last4, credit_limit, billing_day, due_day, color, is_active)
                        VALUES (?, ?, ?, ?, ?, ?, ?, TRUE)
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
                except DBIntegrityError as exc:
                    raise HTTPException(status_code=400, detail="Ya existe una tarjeta con ese nombre.") from exc

            if acc.credit_limit > 0 and (updated_in_place or len(cards) == 0):
                _upsert_setting(conn, "cmr_credit_limit", str(acc.credit_limit))

            card_row = conn.execute("SELECT * FROM credit_cards WHERE id = ?", (target_id,)).fetchone()
            initial_account = {"account_type": "credit_card", **dict(card_row)}
        elif acc.account_type == "debit_checking":
            bank_name = (acc.bank or "").strip() or "Falabella"
            acc_name = (acc.name or "").strip() or "Cuenta Corriente Principal"
            _upsert_setting(conn, "primary_bank", bank_name)
            _upsert_setting(conn, "initial_balance_debit", str(acc.initial_balance))
            bas = conn.execute("SELECT * FROM bank_accounts ORDER BY id ASC").fetchall()
            if len(bas) == 1 and bas[0]["name"] == "Cuenta Corriente Principal":
                ba_id = bas[0]["id"]
                has_ba_tx = conn.execute("SELECT 1 FROM transactions WHERE bank_account_id = ? LIMIT 1", (ba_id,)).fetchone() is not None
                has_ba_up = conn.execute("SELECT 1 FROM uploads WHERE bank_account_id = ? LIMIT 1", (ba_id,)).fetchone() is not None
                if not has_ba_tx and not has_ba_up:
                    conn.execute(
                        """
                        UPDATE bank_accounts
                        SET name = ?, bank = ?, last4 = ?, initial_balance = ?, color = ?, is_active = TRUE
                        WHERE id = ?
                        """,
                        (acc_name, bank_name, acc.last4, acc.initial_balance, acc.color, ba_id),
                    )
                    target_ba_id = ba_id
                else:
                    target_ba_id = None
            else:
                target_ba_id = None
            if target_ba_id is None:
                try:
                    target_ba_id = conn.insert_returning_id(
                        """
                        INSERT INTO bank_accounts (name, bank, account_type, last4, initial_balance, color, is_active)
                        VALUES (?, ?, 'checking', ?, ?, ?, TRUE)
                        """,
                        (acc_name, bank_name, acc.last4, acc.initial_balance, acc.color),
                    )
                except DBIntegrityError:
                    existing_ba = conn.execute("SELECT id FROM bank_accounts WHERE name = ?", (acc_name,)).fetchone()
                    target_ba_id = existing_ba["id"] if existing_ba else None
            ba_row = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (target_ba_id,)).fetchone() if target_ba_id else None
            initial_account = {
                "account_type": "debit_checking",
                "bank": bank_name,
                "initial_balance": acc.initial_balance,
                **({"id": ba_row["id"], "name": ba_row["name"]} if ba_row else {}),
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
