from __future__ import annotations

from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import date
import hashlib
from pathlib import Path
import sqlite3
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.analytics import compute_month_pacing, compute_net_worth, suggest_rules_from_manual
from app.categorizer import apply_rules_to_existing, match_transaction
from app.db import backup_database, get_conn, init_db
from app.debit_parser import parse_falabella_debit_pdf
from app.pdf_parser import clean_description, make_dedup_key, parse_falabella_pdf
from app.projections import (
    _applies_to_month,
    add_months,
    build_installment_projections,
    compute_credit_cards_usage,
    get_plan_variable_expenses,
    resolve_billing_cycle,
    resolve_salary_billing_cycle,
    sync_variable_expenses_from_history,
)
from app.seed_data import seed_initial_data, sync_missing_rules
from app.migrations import migrate
STATIC_DIR = Path(__file__).resolve().parent / "static"
VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def _read_app_version() -> str:
    """Read the semantic version from the repository VERSION file."""
    try:
        value = VERSION_FILE.read_text(encoding="utf-8").strip()
        return value or "0.0.0-dev"
    except OSError:
        return "0.0.0-dev"


APP_VERSION = _read_app_version()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    seed_initial_data()
    migrate()
    sync_missing_rules()
    yield


app = FastAPI(title="Gestión Gastos", version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/api/version")
def get_version() -> dict[str, str]:
    """Return the active application version."""
    return {"version": APP_VERSION}


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


TxType = Literal[
    "gasto",
    "terceros",
    "pago_tarjeta",
    "pago_anticipado",
    "ingreso",
    "transferencia",
    "ahorro_inversion",
    "traspaso_propio",
]
AccountType = Literal["credit_cmr", "debit_checking", "mercado_pago", "cash"]
AccountFilter = Literal["all", "credit_cmr", "debit_checking", "mercado_pago", "cash"]


class TransactionPatch(BaseModel):
    tx_type: TxType | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    clear_category: bool = False
    clear_subcategory: bool = False
    third_party_name: str | None = None
    cuotas_pendientes: int | None = Field(default=None, ge=0)
    billing_cycle: str | None = None
    notes: str | None = None
    exclude_from_summary: bool | None = None
    save_rule: bool = False
    rule_pattern: str | None = None
    rule_match_type: Literal["contains", "exact", "regex"] = "contains"
    rule_titular_filter: Literal["all", "Titular", "Adicional"] = "all"
    rule_priority: int = 40
    apply_rule_to_existing: bool = True
    propagate_plan: bool = False


class ManualTransactionCreate(BaseModel):
    purchase_date: str
    description: str
    account_type: AccountType = "credit_cmr"
    credit_card_id: int | None = None
    titular_adicional: Literal["Titular", "Adicional"] = "Titular"
    monto: int
    cuotas_pendientes: int = 0
    valor_cuota: int | None = None
    tx_type: TxType = "gasto"
    is_income: bool | None = None
    billing_cycle: str | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    third_party_name: str | None = None
    notes: str | None = None


class CategoryCreate(BaseModel):
    name: str
    color: str = "#64748b"
    monthly_budget: int = 0


class CategoryPatch(BaseModel):
    name: str | None = None
    color: str | None = None
    monthly_budget: int | None = Field(default=None, ge=0)


class SubcategoryCreate(BaseModel):
    name: str


class RuleCreate(BaseModel):
    pattern: str
    match_type: Literal["contains", "exact", "regex"] = "contains"
    titular_filter: Literal["all", "Titular", "Adicional"] = "all"
    tx_type: TxType = "gasto"
    category_id: int | None = None
    subcategory_id: int | None = None
    third_party_name: str | None = None
    min_amount: int | None = Field(default=None, ge=0)
    max_amount: int | None = Field(default=None, ge=0)
    priority: int = 30
    exclude_from_summary: bool = False
    apply_now: bool = True


class RulePatch(BaseModel):
    pattern: str | None = None
    match_type: Literal["contains", "exact", "regex"] | None = None
    titular_filter: Literal["all", "Titular", "Adicional"] | None = None
    tx_type: TxType | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    clear_category: bool = False
    clear_subcategory: bool = False
    third_party_name: str | None = None
    min_amount: int | None = Field(default=None, ge=0)
    max_amount: int | None = Field(default=None, ge=0)
    clear_amount_range: bool = False
    priority: int | None = None
    exclude_from_summary: bool | None = None


class SettingsPatch(BaseModel):
    cmr_credit_limit: int | None = Field(default=None, ge=0)
    initial_balance_mercado_pago: int | None = None
    initial_balance_cash: int | None = None
    investment_balance_fintual: int | None = Field(default=None, ge=0)
    emergency_fund_target_months: int | None = Field(default=None, ge=1, le=24)


class FixedExpenseCreate(BaseModel):
    name: str
    amount: int = Field(ge=0)
    entry_type: Literal["expense", "income", "variable"] = "expense"
    is_active: bool = True
    active_months: str | None = None
    notes: str | None = None


class FixedExpensePatch(BaseModel):
    name: str | None = None
    amount: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    active_months: str | None = None
    notes: str | None = None


class CreditCardCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    bank: str = Field(default="Falabella", min_length=1, max_length=50)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    credit_limit: int = Field(default=0, ge=0)
    billing_day: int | None = Field(default=None, ge=1, le=31)
    due_day: int | None = Field(default=None, ge=1, le=31)
    color: str = Field(default="#ef4444", pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: int = Field(default=1, ge=0, le=1)


class CreditCardUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    bank: str | None = Field(default=None, min_length=1, max_length=50)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    credit_limit: int | None = Field(default=None, ge=0)
    billing_day: int | None = Field(default=None, ge=1, le=31)
    due_day: int | None = Field(default=None, ge=1, le=31)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: int | None = Field(default=None, ge=0, le=1)


# ---------------------------------------------------------------------------
# Root & Health
# ---------------------------------------------------------------------------


@app.get("/")
def serve_index():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/api/health")
def health():
    return {"status": "ok"}


def _read_settings(conn) -> dict[str, int]:
    keys = (
        "cmr_credit_limit",
        "initial_balance_mercado_pago",
        "initial_balance_cash",
        "investment_balance_fintual",
        "emergency_fund_target_months",
    )
    rows = conn.execute(
        f"SELECT key, value FROM app_settings WHERE key IN ({','.join('?' for _ in keys)})",
        keys,
    ).fetchall()
    m = {r["key"]: int(r["value"]) for r in rows}
    return {
        "cmr_credit_limit": m.get("cmr_credit_limit", 0),
        "initial_balance_mercado_pago": m.get("initial_balance_mercado_pago", 0),
        "initial_balance_cash": m.get("initial_balance_cash", 0),
        "investment_balance_fintual": m.get("investment_balance_fintual", 0),
        "emergency_fund_target_months": m.get("emergency_fund_target_months", 6),
    }


@app.get("/api/settings")
def get_settings():
    with get_conn() as conn:
        return _read_settings(conn)


@app.patch("/api/settings")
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


# ---------------------------------------------------------------------------
# PDF Upload (Incremental + Smart Deduplication)
# ---------------------------------------------------------------------------


def _detect_pdf_account_type(content: bytes, password: str | None = None) -> str:
    """Detecta automáticamente si el PDF corresponde a Tarjeta CMR o Cuenta Corriente."""
    import io
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(content), password=password or "") as pdf:
            txt = (pdf.pages[0].extract_text(layout=False) or "").upper() if pdf.pages else ""
    except Exception:
        return "credit_cmr"

    if "CARTOLA DE MOVIMIENTOS" in txt or "CUENTA CORRIENTE" in txt or "CUENTA VISTA" in txt:
        if "CARGO" in txt and "ABONO" in txt:
            return "debit_checking"
    if "CARGO" in txt and "ABONO" in txt and "SALDO" in txt and "CUOTAS PENDIENTES" not in txt:
        return "debit_checking"
    return "credit_cmr"


def _ingest_debit_statement(conn, filename: str, statement) -> dict:
    upload_cur = conn.execute(
        """
        INSERT INTO uploads (filename, account_type, statement_date, billing_cycle, account_number, saldo_disponible, total_rows)
        VALUES (?, 'debit_checking', ?, ?, ?, ?, ?)
        """,
        (
            filename,
            statement.statement_date,
            statement.billing_cycle,
            statement.account_number,
            statement.saldo_disponible,
            len(statement.transactions),
        ),
    )
    upload_id = upload_cur.lastrowid

    inserted_rows = skipped_rows = uncategorized_new = 0
    new_items: list[dict] = []

    for tx in statement.transactions:
        existing = conn.execute(
            "SELECT id, saldo FROM transactions WHERE dedup_key = ?", (tx.dedup_key,)
        ).fetchone()
        if existing:
            if existing["saldo"] is None and tx.saldo is not None:
                conn.execute("UPDATE transactions SET saldo = ? WHERE id = ?", (tx.saldo, existing["id"]))
            skipped_rows += 1
            continue

        match = match_transaction(conn, tx.description_raw, tx.description_clean, "Titular", tx.monto)
        if match.categorized_by != "uncategorized":
            tx_type = match.tx_type
            cat_id = match.category_id
            sub_id = match.subcategory_id
            cat_by = match.categorized_by
            rule_id = match.rule_id
            excl_sum = match.exclude_from_summary
        else:
            tx_type = tx.tx_type
            cat_id = sub_id = rule_id = None
            excl_sum = 0
            cat_by = "auto_payment" if tx_type == "pago_tarjeta" else ("rule" if tx_type == "ingreso" else "uncategorized")

        effective_cycle = resolve_salary_billing_cycle(
            tx.purchase_date, tx.description_clean, tx_type, tx.is_income, tx.billing_cycle
        )
        cur = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional, monto,
                saldo, is_income, cuotas_pendientes, valor_cuota, tx_type, category_id, subcategory_id,
                categorized_by, rule_id, exclude_from_summary, upload_id
            ) VALUES (?, ?, 'debit_checking', ?, ?, ?, ?, ?, 'Titular', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx.dedup_key, tx.occurrence_index, tx.purchase_date, tx.purchase_month,
                effective_cycle, tx.description_raw, tx.description_clean, tx.monto,
                tx.saldo, tx.is_income, tx.monto, tx_type, cat_id, sub_id, cat_by, rule_id, excl_sum, upload_id,
            ),
        )
        inserted_rows += 1
        if cat_by == "uncategorized":
            uncategorized_new += 1
        new_items.append({
            "id": cur.lastrowid,
            "purchase_date": tx.purchase_date,
            "description": tx.description_clean,
            "monto": tx.monto,
            "is_income": tx.is_income,
            "tx_type": tx_type,
            "categorized_by": cat_by,
        })

    conn.execute(
        "UPDATE uploads SET inserted_rows=?, skipped_rows=? WHERE id=?",
        (inserted_rows, skipped_rows, upload_id),
    )

    return {
        "upload_id": upload_id,
        "filename": filename,
        "account_type": "debit_checking",
        "statement_date": statement.statement_date,
        "billing_cycle": statement.billing_cycle,
        "account_number": statement.account_number,
        "total_rows": len(statement.transactions),
        "inserted_rows": inserted_rows,
        "updated_rows": 0,
        "skipped_rows": skipped_rows,
        "uncategorized_new": uncategorized_new,
        "new_items": new_items,
    }


def _normalize_cmr_desc(desc: str) -> str:
    return " ".join((desc or "").upper().split()).strip()


def _is_pending_star_desc(desc: str) -> bool:
    s = _normalize_cmr_desc(desc)
    return s.endswith("*") and not s.endswith(" *")


def _is_bare_compra_desc(desc: str) -> bool:
    return _normalize_cmr_desc(desc) == "COMPRA"


def _strip_compra_prefix(norm_desc: str) -> str:
    if norm_desc.startswith("COMPRA "):
        return norm_desc[7:].strip()
    return norm_desc


def _cmr_pending_settled_match_quality(existing_raw: str, incoming_raw: str) -> tuple[str, int] | None:
    """
    Evalúa si una fila existente y una entrante representan la misma compra CMR
    en transición pendiente (* o 'COMPRA') <-> confirmada (sin *).

    Retorna:
      - ('upgrade', score): la fila en BD está pendiente y la entrante está confirmada (o más completa).
        score menor = mejor match (0 = base idéntica, 1 = prefijo/truncada, 2 = 'COMPRA' genérica).
      - ('skip_stale', score): la fila en BD ya está confirmada y la entrante es un PDF más antiguo con '*'.
      - None: no corresponden a una transición pendiente <-> confirmada.
    """
    e_norm = _normalize_cmr_desc(existing_raw)
    i_norm = _normalize_cmr_desc(incoming_raw)

    e_star = _is_pending_star_desc(e_norm)
    i_star = _is_pending_star_desc(i_norm)
    e_bare = _is_bare_compra_desc(e_norm)
    i_bare = _is_bare_compra_desc(i_norm)

    # BD tiene 'COMPRA' genérica pendiente y llega descripción real
    if e_bare and not i_bare and i_norm.startswith("COMPRA "):
        return ("upgrade", 2)
    # BD ya tiene descripción real y llega un PDF más antiguo con 'COMPRA' genérica
    if i_bare and not e_bare and e_norm.startswith("COMPRA "):
        return ("skip_stale", 2)

    # Transición pendiente (*) <-> confirmada (sin *)
    if e_star == i_star:
        return None

    e_base = _strip_compra_prefix(e_norm.rstrip("*").strip())
    i_base = _strip_compra_prefix(i_norm.rstrip("*").strip())
    if not e_base or not i_base:
        return None

    direction = "upgrade" if e_star and not i_star else "skip_stale"
    if e_base == i_base:
        return (direction, 0)

    shorter, longer = (e_base, i_base) if len(e_base) <= len(i_base) else (i_base, e_base)
    if len(shorter) >= 6 and longer.startswith(shorter) and (len(shorter) / len(longer)) >= 0.75:
        return (direction, 1)

    return None


def _is_fuzzy_amount_compatible(existing_monto: int, incoming_monto: int, base_desc: str) -> bool:
    """
    Evalúa si una variación de monto entre una compra pendiente (*) y su confirmación (sin *)
    es compatible con una preautorización que ajusta al liquidarse (ej. Uber, Red Movilidad).
    """
    if existing_monto <= 0 or incoming_monto <= 0:
        return False
    abs_diff = abs(existing_monto - incoming_monto)
    if abs_diff == 0:
        return True
    min_amt = min(existing_monto, incoming_monto)
    pct_diff = abs_diff / min_amt
    if pct_diff <= 0.20 and abs_diff <= 5000:
        return True
    if "RED MOVILIDAD" in base_desc.upper() and min_amt == 700 and abs_diff <= 1000:
        return True
    return False


def _resolve_credit_card_id(
    conn,
    explicit_card_id: int | None = None,
    card_last4: str | None = None,
) -> int | None:
    if explicit_card_id is not None:
        row = conn.execute(
            "SELECT id FROM credit_cards WHERE id = ?",
            (explicit_card_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        return row["id"]

    if card_last4:
        row = conn.execute(
            "SELECT id FROM credit_cards WHERE last4 = ? ORDER BY is_active DESC, id ASC LIMIT 1",
            (card_last4,),
        ).fetchone()
        if row:
            return row["id"]

    row = conn.execute(
        "SELECT id FROM credit_cards ORDER BY is_active DESC, id ASC LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


@app.get("/api/credit-cards")
def list_credit_cards(active_only: bool = Query(default=False)):
    with get_conn() as conn:
        if active_only:
            rows = conn.execute(
                "SELECT * FROM credit_cards WHERE is_active = 1 ORDER BY id ASC"
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM credit_cards ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


@app.post("/api/credit-cards", status_code=201)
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


@app.patch("/api/credit-cards/{card_id}")
@app.put("/api/credit-cards/{card_id}")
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


@app.delete("/api/credit-cards/{card_id}")
def delete_credit_card(card_id: int):
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM credit_cards WHERE id = ?", (card_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        conn.execute("DELETE FROM credit_cards WHERE id = ?", (card_id,))
    return {"status": "success", "deleted_id": card_id}


@app.post("/api/uploads/pdf")
async def upload_pdf(
    file: UploadFile = File(...),
    password: str | None = Form(default=None),
    credit_card_id: int | None = Form(default=None),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="El archivo debe ser un PDF (.pdf).")

    content = await file.read()
    detected = _detect_pdf_account_type(content, password=password)

    if detected == "debit_checking":
        try:
            debit_stmt = parse_falabella_debit_pdf(content, password=password)
        except Exception as exc:
            msg = str(exc)
            if "password" in msg.lower() or "encrypted" in msg.lower():
                raise HTTPException(
                    status_code=400,
                    detail="El PDF está protegido con contraseña. Ingresa tu clave e intenta nuevamente.",
                ) from exc
            raise HTTPException(status_code=400, detail=f"No se pudo leer el PDF de débito: {msg}") from exc
        if not debit_stmt.transactions:
            raise HTTPException(
                status_code=422,
                detail="No se detectaron movimientos en la cartola de Cuenta Corriente.",
            )
        backup_database(reason="pre_upload_debit")
        with get_conn() as conn:
            return _ingest_debit_statement(conn, file.filename, debit_stmt)

    try:
        statement = parse_falabella_pdf(content, password=password)
    except Exception as exc:
        msg = str(exc)
        if "password" in msg.lower() or "encrypted" in msg.lower():
            raise HTTPException(
                status_code=400,
                detail="El PDF está protegido con contraseña. Ingresa tu clave (ej. RUT sin puntos ni guion) e intenta nuevamente.",
            ) from exc
        raise HTTPException(status_code=400, detail=f"No se pudo leer el PDF: {msg}") from exc

    if not statement.transactions:
        raise HTTPException(
            status_code=422,
            detail="No se detectaron movimientos en el PDF. Verifica que corresponda a Tarjeta CMR o Cuenta Corriente Banco Falabella.",
        )

    backup_database(reason="pre_upload")
    with get_conn() as conn:
        resolved_card_id = _resolve_credit_card_id(
            conn,
            explicit_card_id=credit_card_id,
            card_last4=statement.card_last4,
        )
        upload_cur = conn.execute(
            """
            INSERT INTO uploads (filename, statement_date, next_billing_date, billing_cycle, card_last4, credit_card_id, total_rows)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file.filename,
                statement.statement_date,
                statement.next_billing_date,
                statement.billing_cycle,
                statement.card_last4,
                resolved_card_id,
                len(statement.transactions),
            ),
        )
        upload_id = upload_cur.lastrowid

        inserted_rows = 0
        updated_rows = 0
        skipped_rows = 0
        uncategorized_new = 0
        new_items: list[dict] = []

        def _card_dedup_key(tx_item) -> str:
            if resolved_card_id is None:
                return tx_item.dedup_key
            return make_dedup_key(
                tx_item.purchase_date,
                tx_item.description_raw,
                tx_item.titular_adicional,
                tx_item.monto,
                tx_item.valor_cuota,
                tx_item.occurrence_index,
                credit_card_id=resolved_card_id,
            )

        # Pasada 1: coincidencias exactas (dedup_key o cuotas en el mismo ciclo).
        # Consumimos sus IDs antes de reconciliar compras pendientes (*), para no mezclar
        # compras ya registradas con compras nuevas similares en fechas cercanas.
        consumed_db_ids: set[int] = set()
        unmatched_txs = []

        for tx in statement.transactions:
            card_dedup_key = _card_dedup_key(tx)
            if tx.cuotas_pendientes >= 1:
                existing = conn.execute(
                    """
                    SELECT id, cuotas_pendientes, billing_cycle FROM transactions
                    WHERE account_type = 'credit_cmr'
                      AND credit_card_id IS ?
                      AND billing_cycle = ?
                      AND (
                        dedup_key = ?
                        OR dedup_key = ?
                        OR (
                          cuotas_pendientes >= 1
                          AND monto = ?
                          AND titular_adicional = ?
                          AND ABS(valor_cuota - ?) <= 2
                          AND ABS(julianday(purchase_date) - julianday(?)) <= 3
                          AND occurrence_index = ?
                        )
                      )
                    ORDER BY id DESC LIMIT 1
                    """,
                    (
                        resolved_card_id,
                        tx.billing_cycle,
                        card_dedup_key,
                        tx.dedup_key,
                        tx.monto,
                        tx.titular_adicional,
                        tx.valor_cuota,
                        tx.purchase_date,
                        tx.occurrence_index,
                    ),
                ).fetchone()
            else:
                existing = conn.execute(
                    """
                    SELECT id, cuotas_pendientes, billing_cycle FROM transactions
                    WHERE dedup_key = ? OR (dedup_key = ? AND credit_card_id IS ?)
                    LIMIT 1
                    """,
                    (card_dedup_key, tx.dedup_key, resolved_card_id),
                ).fetchone()

            if existing:
                consumed_db_ids.add(existing["id"])
                # Si dentro del mismo ciclo cambió cuotas_pendientes (ej. corte parcial vs cierre), actualizamos.
                if (
                    tx.billing_cycle == existing["billing_cycle"]
                    and tx.cuotas_pendientes != existing["cuotas_pendientes"]
                ):
                    conn.execute(
                        """
                        UPDATE transactions
                        SET cuotas_pendientes = ?, upload_id = ?, updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (tx.cuotas_pendientes, upload_id, existing["id"]),
                    )
                    updated_rows += 1
                else:
                    skipped_rows += 1
                continue

            unmatched_txs.append(tx)

        def _apply_pending_upgrade(best_cand_row, incoming_tx) -> None:
            new_dedup_key = _card_dedup_key(incoming_tx)
            key_collision = conn.execute(
                "SELECT 1 FROM transactions WHERE dedup_key = ? AND id != ?",
                (new_dedup_key, best_cand_row["id"]),
            ).fetchone()
            if key_collision:
                new_dedup_key = hashlib.sha256(
                    f"{incoming_tx.billing_cycle}|{best_cand_row['id']}|{new_dedup_key}".encode("utf-8")
                ).hexdigest()[:32]

            if best_cand_row["categorized_by"] == "uncategorized":
                match = match_transaction(
                    conn,
                    incoming_tx.description_raw,
                    incoming_tx.description_clean,
                    incoming_tx.titular_adicional,
                    incoming_tx.valor_cuota,
                )
                conn.execute(
                    """
                    UPDATE transactions
                    SET dedup_key = ?,
                        occurrence_index = ?,
                        purchase_date = ?,
                        purchase_month = ?,
                        description_raw = ?,
                        description_clean = ?,
                        monto = ?,
                        valor_cuota = ?,
                        tx_type = ?,
                        category_id = ?,
                        subcategory_id = ?,
                        third_party_name = ?,
                        categorized_by = ?,
                        rule_id = ?,
                        exclude_from_summary = ?,
                        upload_id = ?,
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        new_dedup_key,
                        incoming_tx.occurrence_index,
                        incoming_tx.purchase_date,
                        incoming_tx.purchase_month,
                        incoming_tx.description_raw,
                        incoming_tx.description_clean,
                        incoming_tx.monto,
                        incoming_tx.valor_cuota,
                        match.tx_type,
                        match.category_id,
                        match.subcategory_id,
                        match.third_party_name,
                        match.categorized_by,
                        match.rule_id,
                        match.exclude_from_summary,
                        upload_id,
                        best_cand_row["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE transactions
                    SET dedup_key = ?,
                        occurrence_index = ?,
                        purchase_date = ?,
                        purchase_month = ?,
                        description_raw = ?,
                        description_clean = ?,
                        monto = ?,
                        valor_cuota = ?,
                        upload_id = ?,
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        new_dedup_key,
                        incoming_tx.occurrence_index,
                        incoming_tx.purchase_date,
                        incoming_tx.purchase_month,
                        incoming_tx.description_raw,
                        incoming_tx.description_clean,
                        incoming_tx.monto,
                        incoming_tx.valor_cuota,
                        upload_id,
                        best_cand_row["id"],
                    ),
                )

        # Pasada 2A: reconciliación pendiente (* o 'COMPRA') <-> confirmada (sin *) con monto exacto.
        # Se ejecuta antes de la tolerancia de monto para consumir primero coincidencias exactas.
        still_unmatched_txs = []
        for tx in sorted(unmatched_txs, key=lambda t: (t.purchase_date, t.occurrence_index)):
            if tx.cuotas_pendientes == 0:
                candidates = conn.execute(
                    """
                    SELECT id, purchase_date, description_raw, occurrence_index,
                           monto, valor_cuota, categorized_by
                    FROM transactions
                    WHERE account_type = 'credit_cmr'
                      AND credit_card_id IS ?
                      AND billing_cycle = ?
                      AND cuotas_pendientes = 0
                      AND monto = ?
                      AND valor_cuota = ?
                      AND titular_adicional = ?
                      AND ABS(julianday(purchase_date) - julianday(?)) <= 3
                    ORDER BY purchase_date ASC, id ASC
                    """,
                    (
                        resolved_card_id,
                        tx.billing_cycle,
                        tx.monto,
                        tx.valor_cuota,
                        tx.titular_adicional,
                        tx.purchase_date,
                    ),
                ).fetchall()

                tx_dt = date.fromisoformat(tx.purchase_date)
                best_cand = None
                best_direction = None
                best_rank = None

                for cand in candidates:
                    if cand["id"] in consumed_db_ids:
                        continue
                    match_info = _cmr_pending_settled_match_quality(
                        cand["description_raw"], tx.description_raw
                    )
                    if not match_info:
                        continue
                    direction, desc_score = match_info
                    cand_dt = date.fromisoformat(cand["purchase_date"])
                    day_diff = (tx_dt - cand_dt).days
                    preferred_dir = (
                        (0 if day_diff >= 0 else 1)
                        if direction == "upgrade"
                        else (0 if day_diff <= 0 else 1)
                    )
                    rank = (
                        desc_score,
                        preferred_dir,
                        abs(day_diff),
                        abs(int(cand["occurrence_index"]) - int(tx.occurrence_index)),
                        cand["id"],
                    )
                    if best_rank is None or rank < best_rank:
                        best_rank = rank
                        best_cand = cand
                        best_direction = direction

                if best_cand is not None:
                    consumed_db_ids.add(best_cand["id"])
                    if best_direction == "skip_stale":
                        skipped_rows += 1
                        continue
                    _apply_pending_upgrade(best_cand, tx)
                    updated_rows += 1
                    continue

            still_unmatched_txs.append(tx)

        # Pasada 2B: reconciliación pendiente (*) <-> confirmada (sin *) cuando el comercio
        # ajusta ligeramente el monto al liquidarse (ej. Uber, Red Movilidad $700 -> $815).
        to_insert_txs = []
        for tx in still_unmatched_txs:
            if tx.cuotas_pendientes == 0 and tx.monto > 0 and tx.valor_cuota > 0:
                candidates = conn.execute(
                    """
                    SELECT id, purchase_date, description_raw, occurrence_index,
                           monto, valor_cuota, categorized_by
                    FROM transactions
                    WHERE account_type = 'credit_cmr'
                      AND credit_card_id IS ?
                      AND billing_cycle = ?
                      AND cuotas_pendientes = 0
                      AND monto > 0
                      AND valor_cuota > 0
                      AND titular_adicional = ?
                      AND ABS(julianday(purchase_date) - julianday(?)) <= 3
                    ORDER BY purchase_date ASC, id ASC
                    """,
                    (
                        resolved_card_id,
                        tx.billing_cycle,
                        tx.titular_adicional,
                        tx.purchase_date,
                    ),
                ).fetchall()

                tx_dt = date.fromisoformat(tx.purchase_date)
                tx_base = _strip_compra_prefix(_normalize_cmr_desc(tx.description_raw).rstrip("*").strip())
                best_cand = None
                best_direction = None
                best_rank = None

                for cand in candidates:
                    if cand["id"] in consumed_db_ids:
                        continue
                    match_info = _cmr_pending_settled_match_quality(
                        cand["description_raw"], tx.description_raw
                    )
                    if not match_info:
                        continue
                    direction, desc_score = match_info
                    # Solo coincidencias exactas de comercio (nunca 'COMPRA' genérica ni prefijos truncados)
                    if desc_score != 0:
                        continue
                    cand_dt = date.fromisoformat(cand["purchase_date"])
                    day_diff = (tx_dt - cand_dt).days
                    # Exigir consistencia cronológica: confirmada >= pendiente (hasta +3 días)
                    if direction == "upgrade" and not (0 <= day_diff <= 3):
                        continue
                    if direction == "skip_stale" and not (-3 <= day_diff <= 0):
                        continue
                    if not _is_fuzzy_amount_compatible(int(cand["monto"]), int(tx.monto), tx_base):
                        continue
                    abs_diff = abs(int(cand["monto"]) - int(tx.monto))
                    rank = (
                        abs_diff,
                        abs(day_diff),
                        abs(int(cand["occurrence_index"]) - int(tx.occurrence_index)),
                        cand["id"],
                    )
                    if best_rank is None or rank < best_rank:
                        best_rank = rank
                        best_cand = cand
                        best_direction = direction

                if best_cand is not None:
                    consumed_db_ids.add(best_cand["id"])
                    if best_direction == "skip_stale":
                        skipped_rows += 1
                        continue
                    _apply_pending_upgrade(best_cand, tx)
                    updated_rows += 1
                    continue

            to_insert_txs.append(tx)

        # Pasada 3: inserción de movimientos realmente nuevos.
        for tx in to_insert_txs:

            store_dedup_key = _card_dedup_key(tx)
            if tx.cuotas_pendientes >= 1:
                collision = conn.execute(
                    "SELECT 1 FROM transactions WHERE dedup_key = ?",
                    (store_dedup_key,),
                ).fetchone()
                if collision:
                    store_dedup_key = hashlib.sha256(
                        f"{tx.billing_cycle}|{store_dedup_key}".encode("utf-8")
                    ).hexdigest()[:32]

            inherited = None
            if tx.cuotas_pendientes >= 1:
                inherited = conn.execute(
                    """
                    SELECT tx_type, category_id, subcategory_id, third_party_name, categorized_by, rule_id,
                           COALESCE(exclude_from_summary, 0) AS exclude_from_summary, notes
                    FROM transactions
                    WHERE account_type = 'credit_cmr'
                      AND credit_card_id IS ?
                      AND billing_cycle != ?
                      AND monto = ?
                      AND titular_adicional = ?
                      AND ABS(valor_cuota - ?) <= 10
                      AND ABS(julianday(purchase_date) - julianday(?)) <= 35
                      AND categorized_by != 'uncategorized'
                    ORDER BY (CASE WHEN categorized_by = 'manual' THEN 1 ELSE 0 END) DESC,
                             billing_cycle DESC,
                             id DESC
                    LIMIT 1
                    """,
                    (
                        resolved_card_id,
                        tx.billing_cycle,
                        tx.monto,
                        tx.titular_adicional,
                        tx.valor_cuota,
                        tx.purchase_date,
                    ),
                ).fetchone()

            if inherited:
                tx_type_val = inherited["tx_type"]
                cat_id_val = inherited["category_id"]
                sub_id_val = inherited["subcategory_id"]
                third_party_val = inherited["third_party_name"]
                cat_by_val = inherited["categorized_by"]
                rule_id_val = inherited["rule_id"]
                excl_sum_val = int(inherited["exclude_from_summary"] or 0)
                notes_val = inherited["notes"]
            else:
                match = match_transaction(
                    conn,
                    tx.description_raw,
                    tx.description_clean,
                    tx.titular_adicional,
                    tx.valor_cuota,
                )
                tx_type_val = match.tx_type
                cat_id_val = match.category_id
                sub_id_val = match.subcategory_id
                third_party_val = match.third_party_name
                cat_by_val = match.categorized_by
                rule_id_val = match.rule_id
                excl_sum_val = match.exclude_from_summary
                notes_val = None

            cur = conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, occurrence_index, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, titular_adicional, monto, cuotas_pendientes,
                    valor_cuota, tx_type, category_id, subcategory_id, third_party_name,
                    categorized_by, rule_id, exclude_from_summary, notes, upload_id, credit_card_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    store_dedup_key,
                    tx.occurrence_index,
                    tx.purchase_date,
                    tx.purchase_month,
                    tx.billing_cycle,
                    tx.description_raw,
                    tx.description_clean,
                    tx.titular_adicional,
                    tx.monto,
                    tx.cuotas_pendientes,
                    tx.valor_cuota,
                    tx_type_val,
                    cat_id_val,
                    sub_id_val,
                    third_party_val,
                    cat_by_val,
                    rule_id_val,
                    excl_sum_val,
                    notes_val,
                    upload_id,
                    resolved_card_id,
                ),
            )
            consumed_db_ids.add(cur.lastrowid)
            inserted_rows += 1
            if cat_by_val == "uncategorized":
                uncategorized_new += 1

            new_items.append({
                "id": cur.lastrowid,
                "purchase_date": tx.purchase_date,
                "description": tx.description_clean,
                "titular_adicional": tx.titular_adicional,
                "monto": tx.monto,
                "valor_cuota": tx.valor_cuota,
                "cuotas_pendientes": tx.cuotas_pendientes,
                "tx_type": tx_type_val,
                "categorized_by": cat_by_val,
            })

        conn.execute(
            """
            UPDATE uploads
            SET inserted_rows = ?, updated_rows = ?, skipped_rows = ?
            WHERE id = ?
            """,
            (inserted_rows, updated_rows, skipped_rows, upload_id),
        )

    return {
        "upload_id": upload_id,
        "filename": file.filename,
        "statement_date": statement.statement_date,
        "next_billing_date": statement.next_billing_date,
        "billing_cycle": statement.billing_cycle,
        "card_last4": statement.card_last4,
        "credit_card_id": resolved_card_id,
        "total_rows": len(statement.transactions),
        "inserted_rows": inserted_rows,
        "updated_rows": updated_rows,
        "skipped_rows": skipped_rows,
        "uncategorized_new": uncategorized_new,
        "new_items": new_items,
    }


@app.get("/api/uploads")
def list_uploads():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM uploads ORDER BY id DESC LIMIT 30"
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Debit PDF Upload
# ---------------------------------------------------------------------------


@app.post("/api/uploads/pdf/debit")
async def upload_debit_pdf(
    file: UploadFile = File(...),
    password: str | None = Form(default=None),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="El archivo debe ser un PDF (.pdf).")

    content = await file.read()
    try:
        statement = parse_falabella_debit_pdf(content, password=password)
    except Exception as exc:
        msg = str(exc)
        if "password" in msg.lower() or "encrypted" in msg.lower():
            raise HTTPException(status_code=400, detail="PDF protegido con contraseña.") from exc
        raise HTTPException(status_code=400, detail=f"No se pudo leer el PDF de débito: {msg}") from exc

    if not statement.transactions:
        raise HTTPException(
            status_code=422,
            detail="No se detectaron movimientos. Verifica que sea una Cartola de Movimientos de Cuenta Corriente de Banco Falabella.",
        )

    backup_database(reason="pre_upload_debit")
    with get_conn() as conn:
        return _ingest_debit_statement(conn, file.filename, statement)



def _has_fixed_psicologo(conn) -> bool:
    return (
        conn.execute(
            """
            SELECT 1 FROM fixed_expenses
            WHERE entry_type = 'expense'
              AND is_active = 1
              AND (LOWER(name) LIKE '%psicolog%' OR LOWER(name) LIKE '%psicólog%')
            LIMIT 1
            """
        ).fetchone()
        is not None
    )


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
    base_budgets = {
        int(r["id"]): int(r["monthly_budget"] or 0)
        for r in conn.execute("SELECT id, monthly_budget FROM categories").fetchall()
    }
    month_overrides = {
        (str(r["month"]), int(r["category_id"])): int(r["budget"] or 0)
        for r in conn.execute("SELECT month, category_id, budget FROM monthly_category_budgets").fetchall()
    }
    for row in rows:
        in_b, reason = _compute_tx_budget_status(
            row, has_fixed_psico, base_budgets, month_overrides, month_mode=month_mode
        )
        row["in_budget"] = in_b
        row["budget_exclusion_reason"] = reason
    return rows


@app.get("/api/transactions")
def list_transactions(
    month: str | None = None,
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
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
    search: str | None = None,
):
    clauses = ["1=1"]
    params: list = []

    if month and month != "all":
        col = "t.billing_cycle" if month_mode == "billing_cycle" else "t.purchase_month"
        clauses.append(f"{col} = ?")
        params.append(month)
    if account_type != "all":
        clauses.append("t.account_type = ?")
        params.append(account_type)
    if credit_card_id is not None:
        clauses.append("t.credit_card_id = ?")
        params.append(credit_card_id)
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
    if search and search.strip():
        q = f"%{search.strip()}%"
        clauses.append(
            "(t.description_clean LIKE ? OR t.description_raw LIKE ? OR COALESCE(t.third_party_name, '') LIKE ? OR COALESCE(t.notes, '') LIKE ?)"
        )
        params.extend([q, q, q, q])

    where_sql = " AND ".join(clauses)

    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT
                t.*,
                c.name AS category_name,
                c.color AS category_color,
                s.name AS subcategory_name,
                cc.name AS credit_card_name,
                cc.color AS credit_card_color,
                cc.last4 AS credit_card_last4
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            LEFT JOIN credit_cards cc ON cc.id = t.credit_card_id
            WHERE {where_sql}
            ORDER BY t.purchase_date DESC, t.id DESC
            """,
            params,
        ).fetchall()
        out = _annotate_tx_budget_rows(conn, [dict(r) for r in rows], month_mode=month_mode)

    if budget_scope == "in_budget":
        out = [r for r in out if r["in_budget"]]
    elif budget_scope == "out_budget":
        out = [r for r in out if not r["in_budget"]]

    return out


@app.patch("/api/transactions/{tx_id}")
def update_transaction(tx_id: int, payload: TransactionPatch):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")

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

        cuotas_pendientes = (
            payload.cuotas_pendientes
            if payload.cuotas_pendientes is not None
            else row["cuotas_pendientes"]
        )
        billing_cycle = payload.billing_cycle.strip() if payload.billing_cycle else row["billing_cycle"]
        notes_touched = payload.notes is not None
        notes = (payload.notes.strip() or None) if notes_touched else row["notes"]
        exclude_from_summary = (
            (1 if payload.exclude_from_summary else 0)
            if payload.exclude_from_summary is not None
            else int(row["exclude_from_summary"] or 0)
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
        if classification_touched:
            categorized_by = "manual"
            if tx_type == "gasto" and category_id is None:
                categorized_by = "uncategorized"
        else:
            categorized_by = row["categorized_by"]

        conn.execute(
            """
            UPDATE transactions
            SET tx_type = ?, category_id = ?, subcategory_id = ?, third_party_name = ?,
                cuotas_pendientes = ?, billing_cycle = ?, notes = ?, exclude_from_summary = ?,
                categorized_by = ?, updated_at = datetime('now')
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
                    categorized_by = ?{notes_prop_sql}, updated_at = datetime('now')
                WHERE id != ?
                  AND account_type = 'credit_cmr'
                  AND billing_cycle != ?
                  AND monto = ?
                  AND titular_adicional = ?
                  AND ABS(valor_cuota - ?) <= 10
                  AND ABS(julianday(purchase_date) - julianday(?)) <= 35
                """,
                prop_params,
            )
            propagated_count = pcur.rowcount

        if payload.save_rule:
            pattern = (payload.rule_pattern or row["description_clean"]).strip()
            if pattern:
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
                            third_party_name = ?, priority = ?
                        WHERE id = ?
                        """,
                        (
                            payload.rule_match_type,
                            tx_type,
                            category_id,
                            subcategory_id,
                            third_party_name,
                            payload.rule_priority,
                            created_rule_id,
                        ),
                    )
                else:
                    rcur = conn.execute(
                        """
                        INSERT INTO rules (
                            pattern, match_type, titular_filter, tx_type,
                            category_id, subcategory_id, third_party_name, priority
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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
                        ),
                    )
                    created_rule_id = rcur.lastrowid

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


@app.post("/api/transactions/manual")
def create_manual_transaction(payload: ManualTransactionCreate):
    monto_val = payload.monto
    valor_cuota = payload.valor_cuota if payload.valor_cuota is not None else monto_val
    if payload.tx_type == "pago_anticipado" and payload.account_type == "credit_cmr":
        monto_val = -abs(monto_val)
        valor_cuota = -abs(valor_cuota)
    desc_raw = payload.description.strip()
    desc_clean = clean_description(desc_raw)
    purchase_month = payload.purchase_date[:7]
    is_income_val = (1 if payload.is_income else 0) if payload.is_income is not None else (1 if payload.tx_type == "ingreso" else 0)

    with get_conn() as conn:
        if payload.account_type == "credit_cmr":
            resolved_card_id = _resolve_credit_card_id(conn, explicit_card_id=payload.credit_card_id)
        elif payload.credit_card_id is not None:
            resolved_card_id = _resolve_credit_card_id(conn, explicit_card_id=payload.credit_card_id)
        else:
            resolved_card_id = None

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
        cat_by = "manual" if (payload.category_id or payload.tx_type != "gasto") else "uncategorized"
        cur = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, credit_card_id, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income, cuotas_pendientes,
                valor_cuota, tx_type, category_id, subcategory_id, third_party_name, notes, categorized_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dedup_key,
                occ,
                payload.account_type,
                resolved_card_id,
                payload.purchase_date,
                purchase_month,
                billing_cycle,
                desc_raw,
                desc_clean,
                payload.titular_adicional,
                monto_val,
                is_income_val,
                payload.cuotas_pendientes,
                valor_cuota,
                payload.tx_type,
                payload.category_id,
                payload.subcategory_id,
                payload.third_party_name,
                payload.notes,
                cat_by,
            ),
        )
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


@app.delete("/api/transactions/{tx_id}")
def delete_transaction(tx_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Movimiento no encontrado.")
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Categories & Subcategories
# ---------------------------------------------------------------------------


@app.get("/api/categories")
def list_categories():
    with get_conn() as conn:
        cats = conn.execute(
            "SELECT * FROM categories ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        subs = conn.execute(
            "SELECT * FROM subcategories ORDER BY name ASC"
        ).fetchall()

    sub_by_cat: dict[int, list[dict]] = defaultdict(list)
    for s in subs:
        sub_by_cat[s["category_id"]].append(dict(s))

    result = []
    for c in cats:
        d = dict(c)
        d["subcategories"] = sub_by_cat.get(c["id"], [])
        result.append(d)
    return result


@app.post("/api/categories")
def create_category(payload: CategoryCreate):
    with get_conn() as conn:
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM categories").fetchone()[0]
        try:
            cur = conn.execute(
                "INSERT INTO categories (name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?)",
                (payload.name.strip(), payload.color, payload.monthly_budget, max_order + 1),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Ya existe una categoría con ese nombre.") from exc
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (cur.lastrowid,)).fetchone()
    d = dict(row)
    d["subcategories"] = []
    return d


@app.patch("/api/categories/{cat_id}")
def update_category(cat_id: int, payload: CategoryPatch):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
        name = payload.name.strip() if payload.name is not None else row["name"]
        color = payload.color if payload.color is not None else row["color"]
        budget = payload.monthly_budget if payload.monthly_budget is not None else row["monthly_budget"]
        conn.execute(
            "UPDATE categories SET name = ?, color = ?, monthly_budget = ? WHERE id = ?",
            (name, color, budget, cat_id),
        )
        updated = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
    return dict(updated)


@app.delete("/api/categories/{cat_id}")
def delete_category(cat_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
    return {"deleted": True}


@app.post("/api/categories/{cat_id}/subcategories")
def create_subcategory(cat_id: int, payload: SubcategoryCreate):
    with get_conn() as conn:
        cat = conn.execute("SELECT id FROM categories WHERE id = ?", (cat_id,)).fetchone()
        if not cat:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
        try:
            cur = conn.execute(
                "INSERT INTO subcategories (category_id, name) VALUES (?, ?)",
                (cat_id, payload.name.strip()),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Esa subcategoría ya existe.") from exc
        row = conn.execute("SELECT * FROM subcategories WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


@app.delete("/api/subcategories/{sub_id}")
def delete_subcategory(sub_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM subcategories WHERE id = ?", (sub_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Subcategoría no encontrada.")
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Rules (Dictionary)
# ---------------------------------------------------------------------------


@app.get("/api/rules")
def list_rules():
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                r.*,
                c.name AS category_name,
                c.color AS category_color,
                s.name AS subcategory_name
            FROM rules r
            LEFT JOIN categories c ON c.id = r.category_id
            LEFT JOIN subcategories s ON s.id = r.subcategory_id
            ORDER BY r.priority DESC, LENGTH(r.pattern) DESC, r.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/rules")
def create_rule(payload: RuleCreate):
    pattern = payload.pattern.strip()
    if not pattern:
        raise HTTPException(status_code=400, detail="El patrón no puede estar vacío.")
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO rules (
                pattern, match_type, titular_filter, tx_type,
                category_id, subcategory_id, third_party_name, min_amount, max_amount, priority, exclude_from_summary
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pattern,
                payload.match_type,
                payload.titular_filter,
                payload.tx_type,
                payload.category_id,
                payload.subcategory_id,
                payload.third_party_name,
                payload.min_amount,
                payload.max_amount,
                payload.priority,
                1 if payload.exclude_from_summary else 0,
            ),
        )
        retro_updated = apply_rules_to_existing(conn, only_uncategorized=True) if payload.apply_now else 0
        row = conn.execute(
            """
            SELECT r.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name
            FROM rules r
            LEFT JOIN categories c ON c.id = r.category_id
            LEFT JOIN subcategories s ON s.id = r.subcategory_id
            WHERE r.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    return {"rule": dict(row), "retro_updated": retro_updated}


@app.patch("/api/rules/{rule_id}")
def update_rule(rule_id: int, payload: RulePatch):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Regla no encontrada.")
        pattern = payload.pattern.strip() if payload.pattern is not None else row["pattern"]
        if not pattern:
            raise HTTPException(status_code=400, detail="El patrón no puede estar vacío.")
        match_type = payload.match_type or row["match_type"]
        titular_filter = payload.titular_filter or row["titular_filter"]
        tx_type = payload.tx_type or row["tx_type"]
        category_id = None if payload.clear_category else (
            payload.category_id if payload.category_id is not None else row["category_id"]
        )
        subcategory_id = None if (payload.clear_subcategory or payload.clear_category) else (
            payload.subcategory_id if payload.subcategory_id is not None else row["subcategory_id"]
        )
        if tx_type in ("pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio", "terceros"):
            category_id = None
            subcategory_id = None
        third_party_name = (
            payload.third_party_name.strip() or None
            if payload.third_party_name is not None
            else row["third_party_name"]
        )
        if tx_type != "terceros":
            third_party_name = None
        if payload.clear_amount_range:
            min_amount = None
            max_amount = None
        else:
            min_amount = payload.min_amount if "min_amount" in payload.model_fields_set else row["min_amount"]
            max_amount = payload.max_amount if "max_amount" in payload.model_fields_set else row["max_amount"]
        priority = payload.priority if payload.priority is not None else row["priority"]
        exclude_from_summary = (
            (1 if payload.exclude_from_summary else 0)
            if payload.exclude_from_summary is not None
            else int(row["exclude_from_summary"] or 0)
        )

        conn.execute(
            """
            UPDATE rules
            SET pattern = ?, match_type = ?, titular_filter = ?, tx_type = ?,
                category_id = ?, subcategory_id = ?, third_party_name = ?,
                min_amount = ?, max_amount = ?, priority = ?, exclude_from_summary = ?
            WHERE id = ?
            """,
            (
                pattern, match_type, titular_filter, tx_type,
                category_id, subcategory_id, third_party_name,
                min_amount, max_amount, priority, exclude_from_summary, rule_id,
            ),
        )
        updated = conn.execute(
            """
            SELECT r.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name
            FROM rules r
            LEFT JOIN categories c ON c.id = r.category_id
            LEFT JOIN subcategories s ON s.id = r.subcategory_id
            WHERE r.id = ?
            """,
            (rule_id,),
        ).fetchone()
    return dict(updated)


@app.delete("/api/rules/{rule_id}")
def delete_rule(rule_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Regla no encontrada.")
    return {"deleted": True}


@app.post("/api/rules/apply")
def apply_rules_endpoint(only_uncategorized: bool = Query(default=True)):
    with get_conn() as conn:
        updated = apply_rules_to_existing(conn, only_uncategorized=only_uncategorized)
    return {"updated": updated}


# ---------------------------------------------------------------------------
# Analytics & Projections
# ---------------------------------------------------------------------------


def _get_duplicate_installment_ids_for_monto(conn) -> set[int]:
    """
    En modo 'Compra Total' (amount_mode='monto'), una compra CMR en cuotas aparece
    repetida en cada ciclo facturado con el mismo monto total.
    Devuelve los IDs de las apariciones repetidas (ciclos posteriores al primero)
    para evitar contar el monto total de la misma compra múltiples veces.
    """
    from datetime import date as _date

    rows = conn.execute(
        """
        SELECT id, billing_cycle, purchase_date, titular_adicional,
               monto, valor_cuota, cuotas_pendientes, credit_card_id
        FROM transactions
        WHERE account_type = 'credit_cmr'
          AND tx_type NOT IN ('pago_tarjeta', 'pago_anticipado')
          AND (cuotas_pendientes >= 1 OR ABS(monto - ABS(valor_cuota)) > 10)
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


@app.get("/api/analytics/summary")
def analytics_summary(
    month: str | None = None,
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    amount_mode: Literal["valor_cuota", "monto"] = "valor_cuota",
    titular: Literal["all", "Titular", "Adicional"] = "all",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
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

    with get_conn() as conn:
        months_rows = conn.execute(
            f"SELECT DISTINCT {month_col} AS m FROM transactions t WHERE 1=1{acct_sql} ORDER BY m DESC",
            acct_params,
        ).fetchall()
        db_months = [r["m"] for r in months_rows if r["m"]]

        from datetime import datetime as _dt
        current_ym = _dt.now().strftime("%Y-%m")
        next_ym = add_months(current_ym, 1)

        if db_months:
            available_months = sorted(set(db_months) | {current_ym, next_ym}, reverse=True)
            ensure_month_pending_items_seeded(conn, current_ym)
            ensure_month_pending_items_seeded(conn, next_ym)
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
                payments_total += abs(int(r["valor_cuota"]))
                continue
            if r["tx_type"] == "pago_anticipado":
                amt_ep = abs(int(r["valor_cuota"]))
                payments_total += amt_ep
                if r["account_type"] == "credit_cmr":
                    early_payments_total += amt_ep
                continue
            if r["tx_type"] == "terceros":
                third_party_total += int(r["effective_amount"])
                continue
            if r["tx_type"] == "traspaso_propio":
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
                continue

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
                "category_name": r["category_name"] or "Sin categorizar",
                "category_color": r["category_color"] or "#94a3b8",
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
        import calendar as _cal
        from datetime import datetime as _dt_now

        today_dt = _dt_now.now()
        current_ym_now = today_dt.strftime("%Y-%m")
        month_forecast = None
        if selected_month and len(selected_month) == 7 and "-" in selected_month:
            try:
                fy, fm = map(int, selected_month.split("-"))
                days_in_m = _cal.monthrange(fy, fm)[1]
            except ValueError:
                days_in_m = 30
            is_cur_m = selected_month == current_ym_now
            day_of_m = today_dt.day if is_cur_m else days_in_m
            days_rem = max(1, days_in_m - day_of_m + 1) if is_cur_m else 0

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
              AND COALESCE(t.exclude_from_summary, 0) = 0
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

        tx_bal_row = conn.execute(
            f"""
            SELECT t.id, t.upload_id, t.purchase_date, t.saldo FROM transactions t
            WHERE t.account_type = 'debit_checking'
              AND t.saldo IS NOT NULL
              AND {month_col} <= ?
            ORDER BY {month_col} DESC, t.purchase_date DESC, COALESCE(t.upload_id, 0) DESC, t.id ASC
            LIMIT 1
            """,
            (selected_month,),
        ).fetchone()
        debit_raw_balance = tx_bal_row["saldo"] if tx_bal_row else None
        if debit_raw_balance is None:
            debit_balance_row = conn.execute(
                """
                SELECT saldo_disponible FROM uploads
                WHERE account_type = 'debit_checking' AND saldo_disponible IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
            debit_raw_balance = debit_balance_row["saldo_disponible"] if debit_balance_row else None

        debit_future_income = 0
        debit_future_expense = 0
        if debit_raw_balance is not None and tx_bal_row and selected_month:
            future_rows = conn.execute(
                """
                SELECT id, upload_id, purchase_date, monto, is_income, tx_type
                FROM transactions
                WHERE account_type = 'debit_checking'
                  AND billing_cycle > ?
                  AND purchase_date <= ?
                """,
                (selected_month, tx_bal_row["purchase_date"]),
            ).fetchall()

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
                    upload_is_desc[up_id] = bool(
                        bounds and bounds["first_dt"] and bounds["last_dt"] and bounds["first_dt"] > bounds["last_dt"]
                    )
                return upload_is_desc[up_id]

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
                        debit_future_income += int(fr["monto"])
                    else:
                        debit_future_expense += int(fr["monto"])

        debit_balance = (
            debit_raw_balance - debit_future_income + debit_future_expense
            if debit_raw_balance is not None
            else None
        )

        total_uncategorized_count = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE categorized_by = 'uncategorized' AND COALESCE(exclude_from_summary, 0) = 0"
        ).fetchone()[0]

        settings = _read_settings(conn)

        def _wallet_balance(acct: str, init_val: int) -> int:
            net_row = conn.execute(
                f"""
                SELECT COALESCE(SUM(CASE WHEN is_income = 1 OR tx_type = 'ingreso' THEN monto ELSE -monto END), 0) AS net
                FROM transactions t
                WHERE t.account_type = ?
                  AND t.tx_type != 'pago_tarjeta'
                  AND {month_col} <= ?
                """,
                (acct, selected_month),
            ).fetchone()
            return init_val + int(net_row["net"] or 0)

        mercado_pago_balance = _wallet_balance("mercado_pago", settings["initial_balance_mercado_pago"])
        cash_balance = _wallet_balance("cash", settings["initial_balance_cash"])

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
        has_cmr_tx_in_month = any(r["account_type"] == "credit_cmr" for r in tx_rows)
        if (
            selected_month > current_ym
            and not has_cmr_tx_in_month
            and account_type in ("all", "credit_cmr")
        ):
            proj_sel = build_installment_projections(
                conn,
                reference_cycle=add_months(selected_month, -1),
                months_ahead=1,
                titular_filter=titular,
                credit_card_id=credit_card_id,
            )
            bucket_sel = next((b for b in proj_sel["months"] if b["month"] == selected_month), None)
            if bucket_sel:
                projected_cmr_own = int(bucket_sel["own_total"] or 0)
                projected_cmr_third_party = int(bucket_sel["third_party_total"] or 0)
                projected_cmr_total = int(bucket_sel["cmr_total"] or 0)

        prev_candidates = [m for m in sorted(hist_map.keys()) if m < selected_month and hist_map[m]["own_spent"] > 0]
        prev_month = prev_candidates[-1] if prev_candidates else None
        prev_own_spent = hist_map[prev_month]["own_spent"] if prev_month else None

        savings_rate_pct = (
            round(((income_total - own_spent) / income_total) * 100, 1)
            if income_total > 0
            else None
        )

        from datetime import datetime as _dt

        return {
            "available_months": available_months,
            "selected_month": selected_month,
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
            },
            "by_category": by_category,
            "month_forecast": month_forecast,
            "income_by_category": sorted(income_groups.values(), key=lambda x: x["amount"], reverse=True),
            "income_items": sorted(income_items, key=lambda x: x["amount"], reverse=True),
            "monthly_history": list(hist_map.values()),
            "current_month": _dt.now().strftime("%Y-%m"),
            "top_expenses": top_expenses,
            "credit_cards_breakdown": by_card,
        }


@app.get("/api/analytics/category-matrix")
def analytics_category_matrix(
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    amount_mode: Literal["valor_cuota", "monto"] = "valor_cuota",
    titular: Literal["all", "Titular", "Adicional"] = "all",
    account_type: AccountFilter = "all",
    credit_card_id: int | None = None,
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

    with get_conn() as conn:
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
            WHERE t.tx_type = 'gasto'
              AND COALESCE(t.exclude_from_summary, 0) = 0
              {titular_sql} {acct_sql} {skip_sql}
            GROUP BY m, t.category_id, t.subcategory_id, t.account_type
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

    from datetime import datetime as _dt

    months = sorted(months_set)
    current_cal_month = _dt.now().strftime("%Y-%m")
    closed_months = [m for m in months if m < current_cal_month]
    if not closed_months:
        closed_months = [m for m in months if m <= current_cal_month] or months
    partial_months = [m for m in months if m >= current_cal_month and m not in closed_months]
    n_closed = max(len(closed_months), 1)
    total_budget = sum(int(c["monthly_budget"]) for c in categories)

    rows_out = []
    for c in categories:
        cid = c["id"]
        budget = int(c["monthly_budget"])
        bm = {m: cat_month[cid].get(m, 0) for m in months}
        bm_no_inst = {m: cat_month_no_inst[cid].get(m, 0) for m in months}
        total_cat = sum(bm.values())
        if total_cat == 0 and budget == 0:
            continue
        closed_vals = [bm[m] for m in closed_months]
        closed_vals_no_inst = [bm_no_inst[m] for m in closed_months]
        avg_cat = round(sum(closed_vals) / n_closed)
        avg_no_inst = round(sum(closed_vals_no_inst) / n_closed)
        pct_vs = round((avg_cat / budget) * 100, 1) if budget > 0 else None
        pct_no_inst_vs = round((avg_no_inst / budget) * 100, 1) if budget > 0 else None
        subs_out = []
        for (sid, sname), s_bm_raw in sub_month.get(cid, {}).items():
            s_bm = {m: s_bm_raw.get(m, 0) for m in months}
            s_bm_ni = {m: sub_month_no_inst.get(cid, {}).get((sid, sname), {}).get(m, 0) for m in months}
            s_bm_cred = {m: sub_month_cred.get(cid, {}).get((sid, sname), {}).get(m, 0) for m in months}
            s_bm_deb = {m: sub_month_deb.get(cid, {}).get((sid, sname), {}).get(m, 0) for m in months}
            s_tot = sum(s_bm.values())
            if s_tot == 0:
                continue
            s_closed_vals = [s_bm[m] for m in closed_months]
            s_closed_sum = sum(s_closed_vals)
            s_closed_ni_sum = sum(s_bm_ni[m] for m in closed_months)
            subs_out.append({
                "subcategory_id": sid,
                "name": sname,
                "by_month": s_bm,
                "by_month_credit": s_bm_cred,
                "by_month_debit": s_bm_deb,
                "total": s_tot,
                "avg": round(s_closed_sum / n_closed),
                "avg_no_installments": round(s_closed_ni_sum / n_closed),
                "min_month": min(s_closed_vals) if s_closed_vals else 0,
                "max_month": max(s_closed_vals) if s_closed_vals else 0,
            })
        subs_out.sort(key=lambda x: x["avg"], reverse=True)
        rows_out.append({
            "category_id": cid,
            "name": c["name"],
            "color": c["color"],
            "budget": budget,
            "by_month": bm,
            "by_month_credit": {m: cat_month_cred[cid].get(m, 0) for m in months},
            "by_month_debit": {m: cat_month_deb[cid].get(m, 0) for m in months},
            "total": total_cat,
            "avg": avg_cat,
            "avg_no_installments": avg_no_inst,
            "min_month": min(closed_vals) if closed_vals else 0,
            "max_month": max(closed_vals) if closed_vals else 0,
            "min_month_no_installments": min(closed_vals_no_inst) if closed_vals_no_inst else 0,
            "max_month_no_installments": max(closed_vals_no_inst) if closed_vals_no_inst else 0,
            "months_over_budget": sum(1 for v in closed_vals if budget > 0 and v > budget),
            "months_over_budget_no_installments": sum(1 for v in closed_vals_no_inst if budget > 0 and v > budget),
            "pct_vs_budget": pct_vs,
            "pct_no_installments_vs_budget": pct_no_inst_vs,
            "subcategories": subs_out,
        })

    if None in cat_month:
        bm_none = {m: cat_month[None].get(m, 0) for m in months}
        bm_none_ni = {m: cat_month_no_inst[None].get(m, 0) for m in months}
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
                "by_month_credit": {m: cat_month_cred[None].get(m, 0) for m in months},
                "by_month_debit": {m: cat_month_deb[None].get(m, 0) for m in months},
                "total": tot_none,
                "avg": round(sum(closed_none) / n_closed),
                "avg_no_installments": round(sum(closed_none_ni) / n_closed),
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
    grand_total = sum(month_totals.get(m, 0) for m in months)
    closed_total = sum(month_totals.get(m, 0) for m in closed_months)
    closed_total_no_inst = sum(month_totals_no_inst.get(m, 0) for m in closed_months)
    avg_total = round(closed_total / n_closed) if closed_months else 0
    avg_total_no_inst = round(closed_total_no_inst / n_closed) if closed_months else 0

    return {
        "months": months,
        "closed_months": closed_months,
        "partial_months": partial_months,
        "current_month": current_cal_month,
        "credit_card_id": credit_card_id,
        "month_totals": {m: month_totals.get(m, 0) for m in months},
        "total_budget": total_budget,
        "grand_total": grand_total,
        "avg_total": avg_total,
        "avg_total_no_installments": avg_total_no_inst,
        "pct_vs_budget": round((avg_total / total_budget) * 100, 1) if total_budget > 0 else None,
        "pct_no_installments_vs_budget": round((avg_total_no_inst / total_budget) * 100, 1) if total_budget > 0 else None,
        "rows": rows_out,
    }


@app.get("/api/projections")
def get_projections(
    months_ahead: int = Query(default=12, ge=1, le=36),
    titular: Literal["all", "Titular", "Adicional"] = "all",
    reference_cycle: str | None = None,
    scenario: Literal["plan", "history"] = "plan",
    credit_card_id: int | None = None,
):
    with get_conn() as conn:
        return build_installment_projections(
            conn,
            reference_cycle=reference_cycle,
            months_ahead=months_ahead,
            titular_filter=titular,
            scenario=scenario,
            credit_card_id=credit_card_id,
        )


@app.get("/api/analytics/net-worth")
def get_net_worth(credit_card_id: int | None = None):
    with get_conn() as conn:
        return compute_net_worth(conn, credit_card_id=credit_card_id)


@app.get("/api/rules/suggestions")
def get_rule_suggestions(min_count: int = Query(default=2, ge=2, le=20)):
    with get_conn() as conn:
        return {"suggestions": suggest_rules_from_manual(conn, min_count=min_count)}


@app.get("/api/export/transactions.csv")
def export_transactions_csv(
    month: str | None = None,
    month_mode: Literal["billing_cycle", "purchase_month"] = "billing_cycle",
    account_type: AccountFilter = "all",
    tx_type: str = "all",
    titular: str = "all",
    category_id: str | None = None,
    subcategory_id: str | None = None,
    only_uncategorized: bool = False,
    search: str | None = None,
):
    import csv
    import io

    month_col = "t.billing_cycle" if month_mode == "billing_cycle" else "t.purchase_month"
    where = ["1=1"]
    params: list = []
    if month and month != "all":
        where.append(f"{month_col} = ?")
        params.append(month)
    if account_type != "all":
        where.append("t.account_type = ?")
        params.append(account_type)
    if tx_type and tx_type != "all":
        where.append("t.tx_type = ?")
        params.append(tx_type)
    if titular in ("Titular", "Adicional"):
        where.append("t.titular_adicional = ?")
        params.append(titular)
    if category_id == "none":
        where.append("t.category_id IS NULL")
    elif category_id and category_id.isdigit():
        where.append("t.category_id = ?")
        params.append(int(category_id))
    if subcategory_id == "none":
        where.append("t.subcategory_id IS NULL")
    elif subcategory_id and subcategory_id.isdigit():
        where.append("t.subcategory_id = ?")
        params.append(int(subcategory_id))
    if only_uncategorized:
        where.append("t.categorized_by = 'uncategorized'")
    if search and search.strip():
        where.append("(LOWER(t.description_clean) LIKE ? OR LOWER(t.description_raw) LIKE ?)")
        q = f"%{search.strip().lower()}%"
        params.extend([q, q])

    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT t.purchase_date, t.billing_cycle, t.account_type, t.description_clean,
                   t.titular_adicional, t.tx_type, COALESCE(c.name, '') AS category_name,
                   COALESCE(s.name, '') AS subcategory_name, COALESCE(t.third_party_name, '') AS third_party_name,
                   t.cuotas_pendientes, t.valor_cuota, t.monto, COALESCE(t.saldo, '') AS saldo
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            WHERE {' AND '.join(where)}
            ORDER BY t.purchase_date DESC, t.id DESC
            """,
            params,
        ).fetchall()

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM para Excel en Windows
    writer = csv.writer(buf, delimiter=";")
    writer.writerow([
        "Fecha", "Ciclo", "Cuenta", "Descripción", "Tarjeta", "Tipo",
        "Categoría", "Subcategoría", "Tercero", "Cuotas Pend.", "Valor Cuota", "Monto Total", "Saldo"
    ])
    for r in rows:
        writer.writerow([
            r["purchase_date"], r["billing_cycle"], r["account_type"], r["description_clean"],
            r["titular_adicional"], r["tx_type"], r["category_name"], r["subcategory_name"],
            r["third_party_name"], r["cuotas_pendientes"], r["valor_cuota"], r["monto"], r["saldo"],
        ])

    filename = f"gastos_{month or 'todos'}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/fixed-expenses")
def list_fixed_expenses():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM fixed_expenses ORDER BY amount DESC, id ASC").fetchall()
    return [dict(r) for r in rows]


def _normalize_active_months(raw: str | None) -> str | None:
    if raw is None:
        return None
    parts = sorted({int(p.strip()) for p in raw.split(",") if p.strip().isdigit() and 1 <= int(p.strip()) <= 12})
    return ",".join(str(m) for m in parts) if parts else None


@app.post("/api/fixed-expenses")
def create_fixed_expense(payload: FixedExpenseCreate):
    active_months = _normalize_active_months(payload.active_months)
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (payload.name.strip(), payload.amount, payload.entry_type, 1 if payload.is_active else 0, active_months, payload.notes),
        )
        row = conn.execute("SELECT * FROM fixed_expenses WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


@app.patch("/api/fixed-expenses/{fx_id}")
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


@app.delete("/api/fixed-expenses/{fx_id}")
def delete_fixed_expense(fx_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM fixed_expenses WHERE id=?", (fx_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Gasto fijo no encontrado.")
    return {"deleted": True}


class PendingItemCreate(BaseModel):
    month: str
    name: str
    amount: int = Field(ge=0)
    direction: Literal["payable", "receivable"] = "payable"
    notes: str | None = None


class PendingItemPatch(BaseModel):
    name: str | None = None
    amount: int | None = Field(default=None, ge=0)
    is_done: bool | None = None
    settled_month: str | None = None
    notes: str | None = None


def _is_open_in_month(row: dict, ym: str) -> bool:
    """Devuelve True si el pendiente seguía abierto al cierre del mes `ym`."""
    if not row.get("is_done"):
        return True
    settled = (row.get("settled_month") or "").strip()
    return bool(settled and settled > ym)


@app.get("/api/pending-items")
def list_pending_items(month: str = Query(...)):
    ym = month.strip()
    from datetime import datetime as _dt
    current_ym = _dt.now().strftime("%Y-%m")
    next_ym = add_months(current_ym, 1)
    with get_conn() as conn:
        if ym in (current_ym, next_ym):
            has_tx = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
            if has_tx:
                ensure_month_pending_items_seeded(conn, ym)
        rows = conn.execute(
            "SELECT * FROM pending_items WHERE month = ? ORDER BY amount DESC, id ASC",
            (ym,),
        ).fetchall()
        carryover_rows = []
        if ym <= current_ym:
            carryover_rows = conn.execute(
                """
                SELECT * FROM pending_items
                WHERE month < ? AND (is_done = 0 OR settled_month >= ?)
                ORDER BY month DESC, amount DESC, id ASC
                """,
                (ym, ym),
            ).fetchall()

    carryover_items = []
    for r in carryover_rows:
        d = dict(r)
        d["is_carryover"] = True
        d["origin_month"] = d["month"]
        d["is_open_in_view"] = _is_open_in_month(d, ym)
        carryover_items.append(d)
    carryover_items.sort(key=lambda x: (0 if x["is_open_in_view"] else 1, -(int(x["amount"])), x["id"]))

    own_items = []
    for r in rows:
        d = dict(r)
        d["is_carryover"] = False
        d["origin_month"] = d["month"]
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
        "payable_total": payable_total,
        "receivable_total": receivable_total,
        "carryover_payable_total": carryover_payable_total,
        "carryover_receivable_total": carryover_receivable_total,
    }


@app.post("/api/pending-items")
def create_pending_item(payload: PendingItemCreate):
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, notes) VALUES (?, ?, ?, ?, 0, ?)",
            (payload.month.strip(), payload.name.strip(), payload.amount, payload.direction, payload.notes),
        )
        row = conn.execute("SELECT * FROM pending_items WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


@app.patch("/api/pending-items/{item_id}")
def update_pending_item(item_id: int, payload: PendingItemPatch):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM pending_items WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Pendiente no encontrado.")
        name = payload.name.strip() if payload.name is not None else row["name"]
        amount = payload.amount if payload.amount is not None else row["amount"]
        is_done = (1 if payload.is_done else 0) if payload.is_done is not None else row["is_done"]
        if payload.is_done is True:
            settled_month = (payload.settled_month or "").strip() or row["month"]
        elif payload.is_done is False:
            settled_month = None
        elif "settled_month" in payload.model_fields_set:
            settled_month = (payload.settled_month or "").strip() or None
        else:
            settled_month = row["settled_month"]
        notes = payload.notes if payload.notes is not None else row["notes"]
        conn.execute(
            "UPDATE pending_items SET name=?, amount=?, is_done=?, settled_month=?, notes=? WHERE id=?",
            (name, amount, is_done, settled_month, notes, item_id),
        )
        updated = conn.execute("SELECT * FROM pending_items WHERE id=?", (item_id,)).fetchone()
    return dict(updated)


@app.delete("/api/pending-items/{item_id}")
def delete_pending_item(item_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM pending_items WHERE id=?", (item_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Pendiente no encontrado.")
    return {"deleted": True}


class PartnerIncomeSet(BaseModel):
    amount: int = Field(ge=0)


@app.put("/api/projections/partner-income/{month}")
def set_partner_income(month: str, payload: PartnerIncomeSet):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO projection_partner_incomes (month, amount) VALUES (?, ?) "
            "ON CONFLICT(month) DO UPDATE SET amount = excluded.amount",
            (month.strip(), payload.amount),
        )
    return {"month": month.strip(), "amount": payload.amount}


class MonthlyBudgetSet(BaseModel):
    budget: int = Field(ge=0)


@app.put("/api/budgets/{month}/{category_id}")
def set_monthly_budget_override(month: str, category_id: int, payload: MonthlyBudgetSet):
    ym = month.strip()
    with get_conn() as conn:
        cat = conn.execute("SELECT id, name, monthly_budget FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not cat:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
        if payload.budget == int(cat["monthly_budget"]):
            conn.execute(
                "DELETE FROM monthly_category_budgets WHERE month = ? AND category_id = ?",
                (ym, category_id),
            )
            return {
                "month": ym,
                "category_id": category_id,
                "budget": payload.budget,
                "has_monthly_override": False,
            }
        conn.execute(
            """
            INSERT INTO monthly_category_budgets (month, category_id, budget, updated_at)
            VALUES (?, ?, ?, datetime('now'))
            ON CONFLICT(month, category_id) DO UPDATE SET budget = excluded.budget, updated_at = datetime('now')
            """,
            (ym, category_id, payload.budget),
        )
    return {
        "month": ym,
        "category_id": category_id,
        "budget": payload.budget,
        "has_monthly_override": True,
    }


@app.delete("/api/budgets/{month}/{category_id}")
def reset_monthly_budget_override(month: str, category_id: int):
    ym = month.strip()
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM monthly_category_budgets WHERE month = ? AND category_id = ?",
            (ym, category_id),
        )
    return {"month": ym, "category_id": category_id, "reset": True}


def _import_third_party_for_month(conn, ym: str) -> dict:
    """Importa a pending_items (Por Cobrar) las cuotas de terceros vigentes en el mes indicado sin duplicar."""
    existing = conn.execute(
        "SELECT LOWER(TRIM(name)) AS n, amount FROM pending_items WHERE month = ? AND direction = 'receivable'",
        (ym,),
    ).fetchall()
    existing_names = {r["n"] for r in existing}
    existing_pairs = {(r["n"], int(r["amount"])) for r in existing}
    existing_amounts = [int(r["amount"]) for r in existing]

    # Buscar cuotas de terceros vigentes en el mes vía planes proyectados
    proj = build_installment_projections(conn, reference_cycle=add_months(ym, -1), months_ahead=1)
    target_bucket = next((b for b in proj["months"] if b["month"] == ym), None)
    third_items = [it for it in (target_bucket["items"] if target_bucket else []) if it["tx_type"] == "terceros"]

    # También incluir compras de terceros en 1 cuota del propio mes si existen
    one_shot = conn.execute(
        """
        SELECT description_clean, third_party_name, valor_cuota
        FROM transactions
        WHERE billing_cycle = ? AND tx_type = 'terceros' AND cuotas_pendientes = 0
          AND COALESCE(exclude_from_summary, 0) = 0 AND valor_cuota > 0
        """,
        (ym,),
    ).fetchall()

    # Agrupar por persona asignada (manteniendo individuales los genéricos 'Avance por cobrar')
    grouped: dict[str, dict] = {}
    generic_items: list[tuple[str, int, str]] = []

    def _add_candidate(raw_tp: str | None, fallback_desc: str | None, amt: int) -> None:
        base_lbl = ((raw_tp or "").strip() or (fallback_desc or "").strip() or "Tercero")
        low = base_lbl.lower()
        if low in ("avance por cobrar", "por cobrar"):
            lbl = f"{base_lbl} ({amt:,})".replace(",", ".")
            generic_items.append((lbl, amt, "Importado desde cuotas terceros"))
        else:
            if low not in grouped:
                grouped[low] = {"name": base_lbl, "amount": 0, "count": 0}
            grouped[low]["amount"] += amt
            grouped[low]["count"] += 1

    for it in third_items:
        _add_candidate(it["third_party_name"], it["description"], int(it["valor_cuota"]))
    for os_r in one_shot:
        _add_candidate(os_r["third_party_name"], os_r["description_clean"], int(os_r["valor_cuota"]))

    candidates: list[tuple[str, int, str, bool]] = []
    for g in grouped.values():
        note = (
            f"Importado desde cuotas terceros ({g['count']} cuotas)"
            if g["count"] > 1
            else "Importado desde cuotas terceros"
        )
        candidates.append((g["name"], g["amount"], note, True))
    for lbl, amt, note in generic_items:
        candidates.append((lbl, amt, note, False))

    # Incluir cobros recurrentes configurados en Ingresos Fijos (ej. TNT premium), excluyendo Sueldo/Aguinaldo
    cal_month = str(int(ym.split("-")[1]))
    rec_incomes = conn.execute(
        """
        SELECT name, amount, active_months
        FROM fixed_expenses
        WHERE entry_type = 'income' AND is_active = 1 AND amount > 0
        ORDER BY amount DESC, id ASC
        """
    ).fetchall()
    excluded_income_kw = ("sueldo", "remuneracion", "remuneración", "aguinaldo")
    for inc in rec_incomes:
        nm = (inc["name"] or "").strip()
        nm_low = nm.lower()
        if not nm or any(kw in nm_low for kw in excluded_income_kw):
            continue
        am = (inc["active_months"] or "").strip()
        if am and cal_month not in {p.strip() for p in am.split(",") if p.strip()}:
            continue
        candidates.append((nm, int(inc["amount"]), "Cobro recurrente mensual", True))

    inserted = 0
    for lbl, amt, note, is_named_group in candidates:
        norm = lbl.lower().strip()
        key = (norm, amt)
        if is_named_group:
            if norm in existing_names:
                continue
        else:
            if key in existing_pairs or amt in existing_amounts:
                continue
        conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, notes) VALUES (?, ?, ?, 'receivable', 0, ?)",
            (ym, lbl, amt, note),
        )
        existing_names.add(norm)
        existing_pairs.add(key)
        existing_amounts.append(amt)
        inserted += 1

    return {"month": ym, "inserted": inserted, "candidates": len(candidates)}


@app.post("/api/pending-items/import-third-party")
def import_third_party_pending_items(month: str = Query(...)):
    """Importa a pending_items (Por Cobrar) las cuotas de terceros vigentes en el mes indicado sin duplicar."""
    ym = month.strip()
    with get_conn() as conn:
        return _import_third_party_for_month(conn, ym)


def _fold_ascii_lower(text: str) -> str:
    import unicodedata

    raw = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in raw if not unicodedata.combining(ch)).lower().strip()


def _fixed_expense_matches_tx(fx_name: str, fx_notes: str | None, fx_amount: int, tx_desc: str, tx_amount: int) -> bool:
    """Detecta si un gasto fijo ya figura pagado en un movimiento del mismo mes."""
    if fx_amount <= 0 or tx_amount <= 0:
        return False
    # Tolerancia de monto: exacta para montos chicos, hasta ±5% (UF/reajuste) para montos grandes
    if fx_amount >= 50000:
        if abs(tx_amount - fx_amount) > max(1000, int(fx_amount * 0.05)):
            return False
    elif abs(tx_amount - fx_amount) > max(200, int(fx_amount * 0.03)):
        return False

    name_f = _fold_ascii_lower(fx_name)
    notes_f = _fold_ascii_lower(fx_notes or "")
    desc_f = _fold_ascii_lower(tx_desc)

    alias_map = {
        "cae": ("tgr", "tesoreria"),
        "tesoreria": ("tgr", "tesoreria"),
        "arriendo": ("arriendo", "khipu"),
        "pension": ("pension",),
        "entel": ("entel",),
        "spotify": ("spotify",),
        "crunchy": ("crunchy",),
        "gemini": ("gemini", "google one"),
        "movistar": ("movistar",),
        "psicologo": ("psico", "terapia"),
        "seguro": ("seguro", "bci seguros", "hdi", "sura", "mapfre", "consorcio"),
    }
    stop_words = {"de", "la", "el", "los", "las", "del", "casa", "auto", "depto", "mensual", "roll"}

    tokens: set[str] = set()
    for src in (name_f, notes_f):
        for w in src.replace("/", " ").replace("-", " ").split():
            if len(w) >= 3 and w not in stop_words:
                tokens.add(w)
            for key, aliases in alias_map.items():
                if key in w or key in src:
                    tokens.update(aliases)

    return any(tok in desc_f for tok in tokens)


def _import_fixed_expenses_for_month(conn, ym: str) -> dict:
    """Importa a pending_items (Por Pagar) los gastos fijos activos del mes, marcando como pagados los que ya aparecen en movimientos."""
    cal_month = str(int(ym.split("-")[1]))
    existing = conn.execute(
        "SELECT LOWER(TRIM(name)) AS n FROM pending_items WHERE month = ? AND direction = 'payable'",
        (ym,),
    ).fetchall()
    existing_names = {r["n"] for r in existing}

    fixed_rows = conn.execute(
        """
        SELECT id, name, amount, is_active, active_months, notes
        FROM fixed_expenses
        WHERE entry_type = 'expense' AND is_active = 1 AND amount > 0
        ORDER BY amount DESC, id ASC
        """
    ).fetchall()

    month_txs = conn.execute(
        """
        SELECT description_clean, description_raw, valor_cuota, monto
        FROM transactions
        WHERE billing_cycle = ?
          AND COALESCE(exclude_from_summary, 0) = 0
          AND tx_type IN ('gasto', 'transferencia')
          AND valor_cuota > 0
        """,
        (ym,),
    ).fetchall()

    inserted = 0
    already_paid = 0
    candidates = 0
    for fx in fixed_rows:
        am = (fx["active_months"] or "").strip()
        if am and cal_month not in {p.strip() for p in am.split(",") if p.strip()}:
            continue
        candidates += 1
        norm_name = fx["name"].strip().lower()
        if norm_name in existing_names:
            continue

        is_paid = any(
            _fixed_expense_matches_tx(
                fx["name"],
                fx["notes"],
                int(fx["amount"]),
                f"{tx['description_clean']} {tx['description_raw']}",
                int(tx["valor_cuota"]),
            )
            for tx in month_txs
        )
        note = "Ya pagado en movimientos del mes" if is_paid else "Importado desde gastos fijos"
        conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, notes) VALUES (?, ?, ?, 'payable', ?, ?)",
            (ym, fx["name"].strip(), int(fx["amount"]), 1 if is_paid else 0, note),
        )
        existing_names.add(norm_name)
        inserted += 1
        if is_paid:
            already_paid += 1

    return {"month": ym, "inserted": inserted, "already_paid": already_paid, "candidates": candidates}


def ensure_month_pending_items_seeded(conn, ym: str) -> bool:
    """
    Al iniciar o cambiar de mes, crea automáticamente los Por Pagar (gastos fijos activos)
    y Por Cobrar (cuotas de terceros vigentes) una sola vez para el mes indicado.
    Si el mes ya fue sembrado o ya tiene ítems manuales, no vuelve a insertar nada.
    """
    setting_key = f"pending_auto_seeded:{ym}"
    already = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?",
        (setting_key,),
    ).fetchone()
    if already is not None:
        return False

    has_existing = conn.execute(
        "SELECT 1 FROM pending_items WHERE month = ? LIMIT 1",
        (ym,),
    ).fetchone() is not None
    if has_existing:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, '1')",
            (setting_key,),
        )
        return False

    _import_fixed_expenses_for_month(conn, ym)
    _import_third_party_for_month(conn, ym)
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, '1')",
        (setting_key,),
    )
    return True


@app.post("/api/pending-items/import-fixed-expenses")
def import_fixed_expenses_pending_items(month: str = Query(...)):
    """Importa a pending_items (Por Pagar) los gastos fijos activos del mes, marcando como pagados los que ya aparecen en movimientos."""
    ym = month.strip()
    with get_conn() as conn:
        return _import_fixed_expenses_for_month(conn, ym)


@app.post("/api/projections/sync-variable-history")
def sync_variable_history(reference_cycle: str | None = None):
    with get_conn() as conn:
        items = sync_variable_expenses_from_history(conn, reference_cycle=reference_cycle)
        return {"status": "ok", "synced_count": len(items), "items": items}
