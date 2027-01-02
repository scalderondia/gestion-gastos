from __future__ import annotations

from datetime import date, datetime as _dt
import hashlib
import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from app.auth import AuthUser, require_auth
from app.categorizer import load_ordered_rules, match_transaction
from app.db import backup_database
from app.db_runtime import get_tenant_user_id, runtime_conn
from app.debit_parser import parse_falabella_debit_pdf
from app.helpers import _resolve_bank_account_id, _resolve_credit_card_id, ensure_month_pending_items_seeded
from app.parsers import (
    ParserError,
    PasswordProtectedPDFError,
    UnsupportedStatementError,
    default_registry,
)
from app.pdf_parser import make_dedup_key, parse_falabella_pdf
from app.pg import is_postgres_enabled
from app.utils import make_debit_dedup_key, make_legacy_signed_debit_dedup_key
from app.helpers import _read_settings
from app.projections import add_months, resolve_salary_billing_cycle
from app.schemas import (
    ReceiptDownloadUrlOut,
    ReceiptOut,
    UploadBankAccountReassignOut,
    UploadBankAccountReassignRequest,
    UploadCardReassignOut,
    UploadCardReassignRequest,
    UploadDetailOut,
    UploadDownloadUrlOut,
    UploadRollbackOut,
    UploadTransactionItemOut,
)
from app.reconciliation import cleanup_reconciliations_for_deleted_txs, reconcile_transactions
from app.storage import (
    StorageError,
    StorageValidationError,
    StoredObject,
    build_object_key,
    get_max_pdf_bytes,
    get_max_receipt_bytes,
    get_storage_client,
    is_r2_enabled,
    validate_pdf_bytes,
    validate_receipt_bytes,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["uploads"], dependencies=[Depends(require_auth)])


def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload in chunks, aborting with 413 once max_bytes is exceeded."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = file.file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"El archivo excede el tamaño máximo permitido ({max_bytes // (1024 * 1024)} MB).",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _validate_pdf_or_raise(content: bytes) -> None:
    try:
        validate_pdf_bytes(content, max_bytes=get_max_pdf_bytes())
    except StorageValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _archive_pdf_to_r2(
    content: bytes,
    *,
    filename: str,
    tenant_id: str | None,
    account_type: str,
    billing_cycle: str | None,
) -> StoredObject | None:
    if not is_r2_enabled():
        return None
    sha256 = hashlib.sha256(content).hexdigest()
    client = get_storage_client()
    key = build_object_key(
        "statement",
        tenant_id=tenant_id,
        filename=filename,
        content_sha256=sha256,
        prefix=client.config.key_prefix,
    )
    try:
        return client.put_object(
            key,
            content,
            content_type="application/pdf",
            metadata={"account_type": account_type, "billing_cycle": billing_cycle or ""},
        )
    except StorageError as exc:
        raise HTTPException(
            status_code=502,
            detail="No se pudo archivar el PDF en almacenamiento de objetos.",
        ) from exc


def _cleanup_r2_orphan(stored: StoredObject | None) -> None:
    if stored is None:
        return
    try:
        get_storage_client().delete_object(stored.key)
    except Exception as exc:
        logger.warning("Failed to clean up orphan R2 object %s: %s", stored.key, exc)


def _detect_pdf_account_type(content: bytes, password: str | None = None) -> str:
    """Detecta automáticamente si el PDF corresponde a Tarjeta CMR o Cuenta Corriente."""
    try:
        parser = default_registry.detect(content, password=password)
        return parser.account_type
    except Exception:
        return "credit_cmr"


def _resolve_pdf_parser(
    content: bytes,
    *,
    filename: str,
    password: str | None = None,
    parser_id: str | None = None,
    bank_id: str | None = None,
):
    if parser_id:
        try:
            default_registry.get(parser_id)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=f"Parser desconocido: {parser_id}") from exc
        try:
            return default_registry.detect(
                content,
                filename=filename,
                password=password,
                parser_id=parser_id,
            )
        except UnsupportedStatementError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        ctx = default_registry.build_context(content, filename=filename, password=password)
    except PasswordProtectedPDFError as exc:
        raise HTTPException(
            status_code=400,
            detail="El PDF está protegido con contraseña. Ingresa tu clave (ej. RUT sin puntos ni guion) e intenta nuevamente.",
        ) from exc

    if ctx.file_format == "csv" or ctx.pdf_read_error is None:
        try:
            return default_registry.detect(
                content,
                filename=filename,
                password=password,
                bank_id=bank_id,
                ctx=ctx,
            )
        except UnsupportedStatementError as exc:
            raise HTTPException(
                status_code=422,
                detail="No se reconoció el formato de la cartola. Verifica que corresponda a un banco y formato soportado.",
            ) from exc

    if ctx.file_format == "pdf" and bank_id in (None, "falabella"):
        detected = _detect_pdf_account_type(content, password=password)
        fallback_id = "falabella_debit_checking" if detected == "debit_checking" else "falabella_cmr_credit"
        return default_registry.get(fallback_id)

    raise HTTPException(
        status_code=400,
        detail="No se pudo leer el archivo PDF. Verifica que no esté dañado.",
    )


def _ingest_debit_statement(
    conn,
    filename: str,
    statement,
    stored: StoredObject | None = None,
    bank_account_id: int | None = None,
) -> dict:
    resolved_bank_account_id = _resolve_bank_account_id(
        conn,
        explicit_account_id=bank_account_id,
        account_number=getattr(statement, "account_number", None),
        bank_id=getattr(statement, "bank_id", None),
    )

    upload_id = conn.insert_returning_id(
        """
        INSERT INTO uploads (
            filename, account_type, bank_account_id, statement_date, billing_cycle, account_number,
            saldo_disponible, total_rows, storage_key, storage_bucket, file_size_bytes,
            file_sha256, content_type
        )
        VALUES (?, 'debit_checking', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            filename,
            resolved_bank_account_id,
            statement.statement_date,
            statement.billing_cycle,
            statement.account_number,
            statement.saldo_disponible,
            len(statement.transactions),
            stored.key if stored else None,
            stored.bucket if stored else None,
            stored.size_bytes if stored else None,
            stored.sha256 if stored else None,
            stored.content_type if stored else None,
        ),
    )

    inserted_rows = skipped_rows = uncategorized_new = 0
    new_items: list[dict] = []
    rules = load_ordered_rules(conn)

    for tx in statement.transactions:
        norm_monto = abs(int(tx.monto or 0))
        norm_income = 1 if tx.is_income else 0
        base_key = make_debit_dedup_key(
            tx.purchase_date,
            tx.description_raw,
            norm_monto,
            norm_income,
            tx.occurrence_index,
        )
        legacy_key = tx.dedup_key or base_key
        if not tx.dedup_key or tx.dedup_key == base_key:
            effective_dedup_key = make_debit_dedup_key(
                tx.purchase_date,
                tx.description_raw,
                norm_monto,
                norm_income,
                tx.occurrence_index,
                bank_account_id=resolved_bank_account_id,
            )
        else:
            effective_dedup_key = tx.dedup_key
        legacy_neg_key = make_legacy_signed_debit_dedup_key(
            tx.purchase_date, tx.description_raw, -norm_monto, norm_income, tx.occurrence_index
        )

        if resolved_bank_account_id is not None:
            same_or_legacy_ba_sql = "(bank_account_id = ? OR bank_account_id IS NULL)"
            ba_match_params: tuple = (resolved_bank_account_id,)
        else:
            same_or_legacy_ba_sql = "bank_account_id IS NULL"
            ba_match_params = ()

        salary_rollover_day = _read_settings(conn)["salary_rollover_day"]

        existing = conn.execute(
            f"""
            SELECT id, saldo, monto, valor_cuota FROM transactions
            WHERE dedup_key = ?
               OR (dedup_key = ? AND {same_or_legacy_ba_sql})
            """,
            (effective_dedup_key, legacy_key, *ba_match_params),
        ).fetchone()

        if not existing and legacy_neg_key not in (effective_dedup_key, legacy_key):
            legacy_existing = conn.execute(
                f"""
                SELECT id, saldo, monto, valor_cuota FROM transactions
                WHERE dedup_key = ? AND account_type = 'debit_checking'
                  AND {same_or_legacy_ba_sql}
                """,
                (legacy_neg_key, *ba_match_params),
            ).fetchone()
            if legacy_existing:
                collision = conn.execute(
                    "SELECT 1 FROM transactions WHERE dedup_key = ? AND id != ?",
                    (effective_dedup_key, legacy_existing["id"])
                ).fetchone()
                target_key = effective_dedup_key if not collision else legacy_neg_key
                conn.execute(
                    """
                    UPDATE transactions
                    SET monto = ?, valor_cuota = ?, dedup_key = ?, saldo = COALESCE(?, saldo), updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (norm_monto, norm_monto, target_key, tx.saldo, legacy_existing["id"])
                )
                skipped_rows += 1
                continue

        if existing:
            if existing["saldo"] is None and tx.saldo is not None:
                conn.execute("UPDATE transactions SET saldo = ? WHERE id = ?", (tx.saldo, existing["id"]))
            if existing["monto"] < 0 or existing["valor_cuota"] < 0:
                conn.execute(
                    "UPDATE transactions SET monto = ?, valor_cuota = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (norm_monto, norm_monto, existing["id"])
                )
            skipped_rows += 1
            continue

        match = match_transaction(
            conn, tx.description_raw, tx.description_clean, "Titular", norm_monto, rules=rules
        )
        if match.categorized_by != "uncategorized":
            tx_type = match.tx_type
            cat_id = match.category_id
            sub_id = match.subcategory_id
            cat_by = match.categorized_by
            rule_id = match.rule_id
            excl_sum = bool(match.exclude_from_summary)
        else:
            tx_type = tx.tx_type
            cat_id = sub_id = rule_id = None
            excl_sum = False
            cat_by = "auto_payment" if tx_type == "pago_tarjeta" else ("rule" if tx_type == "ingreso" else "uncategorized")

        effective_cycle = resolve_salary_billing_cycle(
            tx.purchase_date,
            tx.description_clean,
            tx_type,
            norm_income,
            tx.billing_cycle,
            rollover_day=salary_rollover_day,
        )
        tx_id = conn.insert_returning_id(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, bank_account_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional, monto,
                saldo, is_income, cuotas_pendientes, valor_cuota, tx_type, category_id, subcategory_id,
                categorized_by, rule_id, exclude_from_summary, upload_id
            ) VALUES (?, ?, 'debit_checking', ?, ?, ?, ?, ?, ?, 'Titular', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                effective_dedup_key, tx.occurrence_index, resolved_bank_account_id, tx.purchase_date, tx.purchase_month,
                effective_cycle, tx.description_raw, tx.description_clean, norm_monto,
                tx.saldo, bool(norm_income), norm_monto, tx_type, cat_id, sub_id, cat_by, rule_id, excl_sum, upload_id,
            ),
        )
        inserted_rows += 1
        if cat_by == "uncategorized":
            uncategorized_new += 1
        new_items.append({
            "id": tx_id,
            "purchase_date": tx.purchase_date,
            "description": tx.description_clean,
            "monto": norm_monto,
            "is_income": norm_income,
            "tx_type": tx_type,
            "categorized_by": cat_by,
        })

    conn.execute(
        "UPDATE uploads SET inserted_rows=?, skipped_rows=? WHERE id=?",
        (inserted_rows, skipped_rows, upload_id),
    )
    if inserted_rows > 0:
        current_ym = _dt.now().strftime("%Y-%m")
        ensure_month_pending_items_seeded(conn, current_ym)
        ensure_month_pending_items_seeded(conn, add_months(current_ym, 1))

    candidate_ids = [int(item["id"]) for item in new_items if item.get("id") is not None]
    rec_summary = reconcile_transactions(conn, candidate_tx_ids=candidate_ids) if candidate_ids else {
        "auto_confirmed": 0,
        "suggested": 0,
    }

    return {
        "upload_id": upload_id,
        "filename": filename,
        "account_type": "debit_checking",
        "bank_account_id": resolved_bank_account_id,
        "statement_date": statement.statement_date,
        "billing_cycle": statement.billing_cycle,
        "account_number": statement.account_number,
        "total_rows": len(statement.transactions),
        "inserted_rows": inserted_rows,
        "updated_rows": 0,
        "skipped_rows": skipped_rows,
        "skipped_foreign_currency_rows": getattr(statement, "skipped_foreign_currency_rows", 0),
        "uncategorized_new": uncategorized_new,
        "new_items": new_items,
        "reconciliation": rec_summary,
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


def _cleanup_stale_pending_cmr_transactions(
    conn,
    *,
    resolved_card_id: int | None,
    billing_cycle: str | None,
    statement_date: str | None,
    upload_id: int,
    consumed_db_ids: set[int],
) -> int:
    """
    Elimina pre-autorizaciones pendientes (*) de uploads previos del mismo
    (credit_card_id, billing_cycle) que desaparecieron en la cartola más reciente.
    No elimina si se está re-subiendo un PDF más antiguo que otro ya cargado.
    """
    if not statement_date or not billing_cycle:
        return 0

    newer_upload = conn.execute(
        f"""
        SELECT 1 FROM uploads
        WHERE account_type = 'credit_cmr'
          AND {conn.null_safe_eq_sql("credit_card_id")}
          AND billing_cycle = ?
          AND id != ?
          AND statement_date IS NOT NULL
          AND statement_date > ?
        LIMIT 1
        """,
        (resolved_card_id, billing_cycle, upload_id, statement_date),
    ).fetchone()
    if newer_upload:
        return 0

    candidates = conn.execute(
        f"""
        SELECT id, description_raw
        FROM transactions
        WHERE account_type = 'credit_cmr'
          AND {conn.null_safe_eq_sql("credit_card_id")}
          AND billing_cycle = ?
          AND upload_id IS NOT NULL
          AND upload_id != ?
          AND purchase_date <= ?
        """,
        (resolved_card_id, billing_cycle, upload_id, statement_date),
    ).fetchall()

    stale_ids = [
        row["id"]
        for row in candidates
        if row["id"] not in consumed_db_ids and _is_pending_star_desc(row["description_raw"])
    ]
    if not stale_ids:
        return 0

    cleanup_reconciliations_for_deleted_txs(conn, [int(x) for x in stale_ids])
    placeholders = ",".join("?" for _ in stale_ids)
    conn.execute(f"DELETE FROM transactions WHERE id IN ({placeholders})", stale_ids)
    return len(stale_ids)


@router.post("/api/uploads/pdf")
def upload_pdf(
    file: UploadFile = File(...),
    password: str | None = Form(default=None),
    credit_card_id: int | None = Form(default=None),
    bank_account_id: int | None = Form(default=None),
    parser_id: str | None = Form(default=None),
    bank_id: str | None = Form(default=None),
    current_user: AuthUser | None = Depends(require_auth),
):
    lower_name = (file.filename or "").lower().strip()
    if not lower_name or not (lower_name.endswith(".pdf") or lower_name.endswith(".csv")):
        raise HTTPException(status_code=400, detail="El archivo debe ser un PDF (.pdf) o CSV (.csv).")

    content = _read_upload_bounded(file, get_max_pdf_bytes())
    if lower_name.endswith(".pdf"):
        _validate_pdf_or_raise(content)
    else:
        if not content:
            raise HTTPException(status_code=400, detail="El archivo CSV está vacío.")
        max_bytes = get_max_pdf_bytes()
        if len(content) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"El archivo CSV excede el tamaño máximo permitido ({max_bytes} bytes).",
            )
    parser = _resolve_pdf_parser(
        content,
        filename=file.filename,
        password=password,
        parser_id=parser_id,
        bank_id=bank_id,
    )

    try:
        if parser.parser_id == "falabella_debit_checking":
            statement = parse_falabella_debit_pdf(content, password=password)
        elif parser.parser_id == "falabella_cmr_credit":
            statement = parse_falabella_pdf(content, password=password)
        else:
            statement = parser.parse(content, password=password, filename=file.filename)
    except PasswordProtectedPDFError as exc:
        raise HTTPException(
            status_code=400,
            detail="El PDF está protegido con contraseña. Ingresa tu clave (ej. RUT sin puntos ni guion) e intenta nuevamente.",
        ) from exc
    except ParserError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        msg = str(exc)
        if "password" in msg.lower() or "encrypted" in msg.lower():
            raise HTTPException(
                status_code=400,
                detail="El PDF está protegido con contraseña. Ingresa tu clave (ej. RUT sin puntos ni guion) e intenta nuevamente.",
            ) from exc
        prefix = (
            "No se pudo leer el PDF de débito"
            if parser.account_type == "debit_checking"
            else "No se pudo leer el archivo"
        )
        raise HTTPException(status_code=400, detail=f"{prefix}: {msg}") from exc

    if parser.account_type == "debit_checking":
        if not statement.transactions:
            raise HTTPException(
                status_code=422,
                detail="No se detectaron movimientos en la cartola de Cuenta Corriente.",
            )
        if not is_postgres_enabled():
            backup_database(reason="pre_upload_debit")
        tenant_id = current_user.id if current_user else None
        stored = _archive_pdf_to_r2(
            content,
            filename=file.filename,
            tenant_id=tenant_id,
            account_type="debit_checking",
            billing_cycle=statement.billing_cycle,
        )
        try:
            with runtime_conn(tenant_id) as conn:
                result = _ingest_debit_statement(
                    conn,
                    file.filename,
                    statement,
                    stored=stored,
                    bank_account_id=bank_account_id,
                )
        except Exception:
            _cleanup_r2_orphan(stored)
            raise
        result["parser_id"] = getattr(statement, "parser_id", None) or parser.parser_id
        result["bank_id"] = getattr(statement, "bank_id", None) or parser.bank_id
        result["storage_key"] = stored.key if stored else None
        result["stored_in_r2"] = bool(stored)
        return result

    if not statement.transactions:
        raise HTTPException(
            status_code=422,
            detail="No se detectaron movimientos en la cartola. Verifica que corresponda a un banco y formato soportado (Falabella, Banco de Chile, Santander o BCI).",
        )

    if not is_postgres_enabled():
        backup_database(reason="pre_upload")
    tenant_id = current_user.id if current_user else None
    stored = _archive_pdf_to_r2(
        content,
        filename=file.filename,
        tenant_id=tenant_id,
        account_type="credit_cmr",
        billing_cycle=statement.billing_cycle,
    )
    try:
        with runtime_conn(tenant_id) as conn:
            resolved_card_id = _resolve_credit_card_id(
                conn,
                explicit_card_id=credit_card_id,
                card_last4=statement.card_last4,
            )
            upload_id = conn.insert_returning_id(
                """
                INSERT INTO uploads (
                    filename, statement_date, next_billing_date, billing_cycle, card_last4,
                    credit_card_id, total_rows, storage_key, storage_bucket, file_size_bytes,
                    file_sha256, content_type
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file.filename,
                    statement.statement_date,
                    statement.next_billing_date,
                    statement.billing_cycle,
                    statement.card_last4,
                    resolved_card_id,
                    len(statement.transactions),
                    stored.key if stored else None,
                    stored.bucket if stored else None,
                    stored.size_bytes if stored else None,
                    stored.sha256 if stored else None,
                    stored.content_type if stored else None,
                ),
            )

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
            rules = load_ordered_rules(conn)

            for tx in statement.transactions:
                card_dedup_key = _card_dedup_key(tx)
                if tx.cuotas_pendientes >= 1:
                    existing = conn.execute(
                        f"""
                        SELECT id, cuotas_pendientes, billing_cycle, categorized_by FROM transactions
                        WHERE account_type = 'credit_cmr'
                          AND {conn.null_safe_eq_sql("credit_card_id")}
                          AND billing_cycle = ?
                          AND (
                            dedup_key = ?
                            OR dedup_key = ?
                            OR (
                              cuotas_pendientes >= 1
                              AND monto = ?
                              AND titular_adicional = ?
                              AND ABS(valor_cuota - ?) <= 2
                              AND {conn.date_diff_days_sql("purchase_date")} <= 3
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
                        f"""
                        SELECT id, cuotas_pendientes, billing_cycle, categorized_by FROM transactions
                        WHERE dedup_key = ? OR (dedup_key = ? AND {conn.null_safe_eq_sql("credit_card_id")})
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
                            SET cuotas_pendientes = ?, upload_id = ?, updated_at = CURRENT_TIMESTAMP
                            WHERE id = ?
                            """,
                            (tx.cuotas_pendientes, upload_id, existing["id"]),
                        )
                        if dict(existing).get("categorized_by") == "split_parent":
                            conn.execute(
                                """
                                UPDATE transactions
                                SET cuotas_pendientes = ?, upload_id = ?, updated_at = CURRENT_TIMESTAMP
                                WHERE parent_tx_id = ?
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
                        rules=rules,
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
                            updated_at = CURRENT_TIMESTAMP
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
                            bool(match.exclude_from_summary),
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
                            updated_at = CURRENT_TIMESTAMP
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
                        f"""
                        SELECT id, purchase_date, description_raw, occurrence_index,
                               monto, valor_cuota, categorized_by
                        FROM transactions
                        WHERE account_type = 'credit_cmr'
                          AND {conn.null_safe_eq_sql("credit_card_id")}
                          AND billing_cycle = ?
                          AND cuotas_pendientes = 0
                          AND monto = ?
                          AND valor_cuota = ?
                          AND titular_adicional = ?
                          AND {conn.date_diff_days_sql("purchase_date")} <= 3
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
                        f"""
                        SELECT id, purchase_date, description_raw, occurrence_index,
                               monto, valor_cuota, categorized_by
                        FROM transactions
                        WHERE account_type = 'credit_cmr'
                          AND {conn.null_safe_eq_sql("credit_card_id")}
                          AND billing_cycle = ?
                          AND cuotas_pendientes = 0
                          AND monto > 0
                          AND valor_cuota > 0
                          AND titular_adicional = ?
                          AND {conn.date_diff_days_sql("purchase_date")} <= 3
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
                        f"""
                        SELECT tx_type, category_id, subcategory_id, third_party_name, categorized_by, rule_id,
                               COALESCE(exclude_from_summary, FALSE) AS exclude_from_summary, notes
                        FROM transactions
                        WHERE account_type = 'credit_cmr'
                          AND {conn.null_safe_eq_sql("credit_card_id")}
                          AND billing_cycle != ?
                          AND monto = ?
                          AND titular_adicional = ?
                          AND ABS(valor_cuota - ?) <= 10
                          AND {conn.date_diff_days_sql("purchase_date")} <= 35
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
                    excl_sum_val = bool(inherited["exclude_from_summary"])
                    notes_val = inherited["notes"]
                else:
                    match = match_transaction(
                        conn,
                        tx.description_raw,
                        tx.description_clean,
                        tx.titular_adicional,
                        tx.valor_cuota,
                        rules=rules,
                    )
                    tx_type_val = match.tx_type
                    cat_id_val = match.category_id
                    sub_id_val = match.subcategory_id
                    third_party_val = match.third_party_name
                    cat_by_val = match.categorized_by
                    rule_id_val = match.rule_id
                    excl_sum_val = bool(match.exclude_from_summary)
                    notes_val = None

                tx_id = conn.insert_returning_id(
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
                consumed_db_ids.add(tx_id)
                inserted_rows += 1
                if cat_by_val == "uncategorized":
                    uncategorized_new += 1

                new_items.append({
                    "id": tx_id,
                    "purchase_date": tx.purchase_date,
                    "description": tx.description_clean,
                    "titular_adicional": tx.titular_adicional,
                    "monto": tx.monto,
                    "valor_cuota": tx.valor_cuota,
                    "cuotas_pendientes": tx.cuotas_pendientes,
                    "tx_type": tx_type_val,
                    "categorized_by": cat_by_val,
                })

            deleted_rows = _cleanup_stale_pending_cmr_transactions(
                conn,
                resolved_card_id=resolved_card_id,
                billing_cycle=statement.billing_cycle,
                statement_date=statement.statement_date,
                upload_id=upload_id,
                consumed_db_ids=consumed_db_ids,
            )

            conn.execute(
                """
                UPDATE uploads
                SET inserted_rows = ?, updated_rows = ?, skipped_rows = ?
                WHERE id = ?
                """,
                (inserted_rows, updated_rows, skipped_rows, upload_id),
            )
            if inserted_rows > 0 or updated_rows > 0:
                current_ym = _dt.now().strftime("%Y-%m")
                ensure_month_pending_items_seeded(conn, current_ym)
                ensure_month_pending_items_seeded(conn, add_months(current_ym, 1))

            candidate_ids = [int(item["id"]) for item in new_items if item.get("id") is not None]
            rec_summary = reconcile_transactions(conn, candidate_tx_ids=candidate_ids) if candidate_ids else {
                "auto_confirmed": 0,
                "suggested": 0,
            }

    except Exception:
        _cleanup_r2_orphan(stored)
        raise

    return {
        "upload_id": upload_id,
        "filename": file.filename,
        "parser_id": getattr(statement, "parser_id", None) or parser.parser_id,
        "bank_id": getattr(statement, "bank_id", None) or parser.bank_id,
        "statement_date": statement.statement_date,
        "next_billing_date": statement.next_billing_date,
        "billing_cycle": statement.billing_cycle,
        "card_last4": statement.card_last4,
        "credit_card_id": resolved_card_id,
        "total_rows": len(statement.transactions),
        "inserted_rows": inserted_rows,
        "updated_rows": updated_rows,
        "skipped_rows": skipped_rows,
        "skipped_foreign_currency_rows": getattr(statement, "skipped_foreign_currency_rows", 0),
        "deleted_rows": deleted_rows,
        "uncategorized_new": uncategorized_new,
        "new_items": new_items,
        "reconciliation": rec_summary,
        "storage_key": stored.key if stored else None,
        "stored_in_r2": bool(stored),
    }


@router.get("/api/parsers")
def list_parsers():
    return [p.describe() for p in default_registry.list_parsers()]


@router.get("/api/uploads")
def list_uploads(
    limit: int = Query(default=30, ge=1, le=100),
    account_type: str | None = None,
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    clauses = ["1=1"]
    params: list = []
    if account_type:
        clauses.append("u.account_type = ?")
        params.append(account_type)
    if credit_card_id is not None:
        clauses.append("u.credit_card_id = ?")
        params.append(credit_card_id)
    if bank_account_id is not None:
        clauses.append("u.bank_account_id = ?")
        params.append(bank_account_id)
    params.append(limit)
    where_sql = " AND ".join(clauses)

    with runtime_conn(tenant_id) as conn:
        rows = conn.execute(
            f"""
            SELECT
                u.*,
                cc.name AS credit_card_name,
                cc.color AS credit_card_color,
                cc.last4 AS credit_card_last4,
                ba.name AS bank_account_name,
                ba.color AS bank_account_color,
                ba.last4 AS bank_account_last4,
                COALESCE(tx_agg.current_tx_count, 0) AS current_tx_count,
                COALESCE(tx_agg.manual_edited_count, 0) AS manual_edited_count
            FROM uploads u
            LEFT JOIN credit_cards cc ON cc.id = u.credit_card_id
            LEFT JOIN bank_accounts ba ON ba.id = u.bank_account_id
            LEFT JOIN (
                SELECT
                    upload_id,
                    COUNT(*) AS current_tx_count,
                    SUM(CASE WHEN categorized_by = 'manual' OR notes IS NOT NULL THEN 1 ELSE 0 END) AS manual_edited_count
                FROM transactions
                WHERE upload_id IS NOT NULL
                  AND COALESCE(categorized_by, '') != 'split_parent'
                GROUP BY upload_id
            ) tx_agg ON tx_agg.upload_id = u.id
            WHERE {where_sql}
            ORDER BY u.id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["stored_in_r2"] = bool(item.get("storage_key"))
        out.append(item)
    return out


@router.get("/api/uploads/{upload_id}", response_model=UploadDetailOut)
def get_upload_detail(
    upload_id: int,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        up_row = conn.execute(
            """
            SELECT
                u.*,
                cc.name AS credit_card_name,
                cc.color AS credit_card_color,
                cc.last4 AS credit_card_last4,
                ba.name AS bank_account_name,
                ba.color AS bank_account_color,
                ba.last4 AS bank_account_last4
            FROM uploads u
            LEFT JOIN credit_cards cc ON cc.id = u.credit_card_id
            LEFT JOIN bank_accounts ba ON ba.id = u.bank_account_id
            WHERE u.id = ?
            """,
            (upload_id,),
        ).fetchone()
        if not up_row:
            raise HTTPException(status_code=404, detail="Cartola no encontrada.")

        tx_rows = conn.execute(
            """
            SELECT
                t.id, t.purchase_date, t.billing_cycle, t.description_clean,
                t.monto, t.valor_cuota, t.cuotas_pendientes, t.tx_type,
                c.name AS category_name, s.name AS subcategory_name,
                t.categorized_by, t.exclude_from_summary, t.credit_card_id, t.bank_account_id, t.notes
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            LEFT JOIN subcategories s ON s.id = t.subcategory_id
            WHERE t.upload_id = ?
              AND COALESCE(t.categorized_by, '') != 'split_parent'
            ORDER BY t.purchase_date DESC, t.id DESC
            """,
            (upload_id,),
        ).fetchall()

        rec_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM receipts
            WHERE transaction_id IN (
                SELECT id FROM transactions WHERE upload_id = ?
            )
            """,
            (upload_id,),
        ).fetchone()

    tx_items = []
    manual_edited_count = 0
    uncategorized_count = 0
    total_monto = 0
    total_valor_cuota = 0
    dates: list[str] = []

    for r in tx_rows:
        is_manual = r["categorized_by"] == "manual" or r["notes"] is not None
        if is_manual:
            manual_edited_count += 1
        if r["categorized_by"] == "uncategorized":
            uncategorized_count += 1
        total_monto += int(r["monto"] or 0)
        total_valor_cuota += int(r["valor_cuota"] or 0)
        if r["purchase_date"]:
            dates.append(r["purchase_date"])
        tx_items.append(
            UploadTransactionItemOut(
                id=r["id"],
                purchase_date=r["purchase_date"],
                billing_cycle=r["billing_cycle"],
                description_clean=r["description_clean"],
                monto=int(r["monto"] or 0),
                valor_cuota=int(r["valor_cuota"] or 0),
                cuotas_pendientes=int(r["cuotas_pendientes"] or 0),
                tx_type=r["tx_type"],
                category_name=r["category_name"],
                subcategory_name=r["subcategory_name"],
                categorized_by=r["categorized_by"],
                exclude_from_summary=int(r["exclude_from_summary"] or 0),
                credit_card_id=r["credit_card_id"],
                bank_account_id=r["bank_account_id"],
                is_manual_edited=is_manual,
            )
        )

    up = dict(up_row)
    return UploadDetailOut(
        id=up["id"],
        filename=up["filename"],
        account_type=up["account_type"],
        statement_date=up.get("statement_date"),
        next_billing_date=up.get("next_billing_date"),
        billing_cycle=up.get("billing_cycle"),
        card_last4=up.get("card_last4"),
        account_number=up.get("account_number"),
        saldo_disponible=up.get("saldo_disponible"),
        credit_card_id=up.get("credit_card_id"),
        credit_card_name=up.get("credit_card_name"),
        credit_card_color=up.get("credit_card_color"),
        credit_card_last4=up.get("credit_card_last4"),
        bank_account_id=up.get("bank_account_id"),
        bank_account_name=up.get("bank_account_name"),
        bank_account_color=up.get("bank_account_color"),
        bank_account_last4=up.get("bank_account_last4"),
        total_rows=int(up.get("total_rows") or 0),
        inserted_rows=int(up.get("inserted_rows") or 0),
        updated_rows=int(up.get("updated_rows") or 0),
        skipped_rows=int(up.get("skipped_rows") or 0),
        uploaded_at=up["uploaded_at"],
        stored_in_r2=bool(up.get("storage_key")),
        linked_transactions_count=len(tx_items),
        manual_edited_count=manual_edited_count,
        uncategorized_count=uncategorized_count,
        receipts_count=int(rec_row["cnt"]) if rec_row else 0,
        total_monto=total_monto,
        total_valor_cuota=total_valor_cuota,
        min_date=min(dates) if dates else None,
        max_date=max(dates) if dates else None,
        can_reassign_card=(up["account_type"] == "credit_cmr"),
        can_reassign_bank_account=(up["account_type"] == "debit_checking"),
        transactions=tx_items,
    )


@router.patch("/api/uploads/{upload_id}/credit-card", response_model=UploadCardReassignOut)
def reassign_upload_credit_card(
    upload_id: int,
    payload: UploadCardReassignRequest,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        up_row = conn.execute(
            "SELECT id, account_type, credit_card_id FROM uploads WHERE id = ?",
            (upload_id,),
        ).fetchone()
        if not up_row:
            raise HTTPException(status_code=404, detail="Cartola no encontrada.")
        if up_row["account_type"] != "credit_cmr":
            raise HTTPException(
                status_code=400,
                detail="Solo se puede reasignar la tarjeta en cartolas de crédito.",
            )
        target_card = conn.execute(
            "SELECT id, name FROM credit_cards WHERE id = ?",
            (payload.credit_card_id,),
        ).fetchone()
        if not target_card:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito destino no encontrada.")

        prev_card_id = up_row["credit_card_id"]
        if prev_card_id == payload.credit_card_id:
            return UploadCardReassignOut(
                upload_id=upload_id,
                previous_credit_card_id=prev_card_id,
                credit_card_id=target_card["id"],
                credit_card_name=target_card["name"],
                updated_transactions=0,
            )

    if not is_postgres_enabled():
        backup_database(reason="pre_reassign_upload")

    with runtime_conn(tenant_id) as conn:
        tx_rows = conn.execute(
            """
            SELECT id, purchase_date, billing_cycle, description_raw, titular_adicional,
                   monto, valor_cuota, cuotas_pendientes, occurrence_index,
                   parent_tx_id, dedup_key
            FROM transactions
            WHERE upload_id = ? AND account_type = 'credit_cmr'
            ORDER BY id ASC
            """,
            (upload_id,),
        ).fetchall()

        moving_ids = {int(r["id"]) for r in tx_rows}
        updates: list[tuple[int, str]] = []
        seen_new_keys: set[str] = set()
        conflicts = 0

        for r in tx_rows:
            if r["parent_tx_id"] is not None:
                new_key = r["dedup_key"]
                seen_new_keys.add(new_key)
                updates.append((int(r["id"]), new_key))
                continue
            new_key = make_dedup_key(
                r["purchase_date"],
                r["description_raw"],
                r["titular_adicional"],
                int(r["monto"] or 0),
                int(r["valor_cuota"] or 0),
                int(r["occurrence_index"] or 0),
                credit_card_id=payload.credit_card_id,
            )
            dup = conn.execute(
                "SELECT id, billing_cycle FROM transactions WHERE dedup_key = ?",
                (new_key,),
            ).fetchone()
            collides = (dup is not None and int(dup["id"]) not in moving_ids) or (new_key in seen_new_keys)
            if collides:
                if int(r["cuotas_pendientes"] or 0) >= 1 and (
                    dup is None or dup["billing_cycle"] != r["billing_cycle"]
                ):
                    new_key = hashlib.sha256(
                        f"{r['billing_cycle']}|{new_key}".encode("utf-8")
                    ).hexdigest()[:32]
                    dup2 = conn.execute(
                        "SELECT id FROM transactions WHERE dedup_key = ?",
                        (new_key,),
                    ).fetchone()
                    if (dup2 is not None and int(dup2["id"]) not in moving_ids) or (new_key in seen_new_keys):
                        conflicts += 1
                else:
                    conflicts += 1
            seen_new_keys.add(new_key)
            updates.append((int(r["id"]), new_key))

        if conflicts > 0:
            raise HTTPException(
                status_code=409,
                detail=f"No se puede reasignar: {conflicts} movimiento(s) ya existen en la tarjeta destino.",
            )

        for tx_id, new_key in updates:
            conn.execute(
                """
                UPDATE transactions
                SET credit_card_id = ?, dedup_key = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (payload.credit_card_id, new_key, tx_id),
            )
        conn.execute(
            "UPDATE uploads SET credit_card_id = ? WHERE id = ?",
            (payload.credit_card_id, upload_id),
        )

    return UploadCardReassignOut(
        upload_id=upload_id,
        previous_credit_card_id=prev_card_id,
        credit_card_id=target_card["id"],
        credit_card_name=target_card["name"],
        updated_transactions=len(updates),
    )


@router.patch("/api/uploads/{upload_id}/bank-account", response_model=UploadBankAccountReassignOut)
def reassign_upload_bank_account(
    upload_id: int,
    payload: UploadBankAccountReassignRequest,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        up_row = conn.execute(
            "SELECT id, account_type, bank_account_id FROM uploads WHERE id = ?",
            (upload_id,),
        ).fetchone()
        if not up_row:
            raise HTTPException(status_code=404, detail="Cartola no encontrada.")
        if up_row["account_type"] != "debit_checking":
            raise HTTPException(
                status_code=400,
                detail="Solo se pueden reasignar cartolas de cuenta bancaria (débito/vista).",
            )
        target_ba = conn.execute(
            "SELECT id, name FROM bank_accounts WHERE id = ?",
            (payload.bank_account_id,),
        ).fetchone()
        if not target_ba:
            raise HTTPException(status_code=404, detail="Cuenta bancaria destino no encontrada.")

        prev_ba_id = up_row["bank_account_id"]
        if prev_ba_id == payload.bank_account_id:
            return UploadBankAccountReassignOut(
                upload_id=upload_id,
                previous_bank_account_id=prev_ba_id,
                bank_account_id=target_ba["id"],
                bank_account_name=target_ba["name"],
                updated_transactions=0,
            )

        backup_database(reason="pre_reassign_upload_ba")

        tx_rows = conn.execute(
            """
            SELECT id, dedup_key, purchase_date, description_raw, monto, is_income, occurrence_index, parent_tx_id
            FROM transactions
            WHERE upload_id = ?
            ORDER BY id ASC
            """,
            (upload_id,),
        ).fetchall()
        moving_ids = {int(r["id"]) for r in tx_rows}
        seen_new_keys: set[str] = set()
        updates: list[tuple[int, str]] = []
        conflicts = 0

        for r in tx_rows:
            if r["parent_tx_id"] is not None or str(r["dedup_key"] or "").startswith("split:"):
                updates.append((int(r["id"]), r["dedup_key"]))
                continue
            new_key = make_debit_dedup_key(
                r["purchase_date"],
                r["description_raw"],
                int(r["monto"] or 0),
                1 if r["is_income"] else 0,
                int(r["occurrence_index"] or 1),
                bank_account_id=payload.bank_account_id,
            )
            dup = conn.execute(
                "SELECT id FROM transactions WHERE dedup_key = ?",
                (new_key,),
            ).fetchone()
            if (dup is not None and int(dup["id"]) not in moving_ids) or (new_key in seen_new_keys):
                conflicts += 1
            seen_new_keys.add(new_key)
            updates.append((int(r["id"]), new_key))

        if conflicts > 0:
            raise HTTPException(
                status_code=409,
                detail=f"No se puede reasignar: {conflicts} movimiento(s) ya existen en la cuenta bancaria destino.",
            )

        for tx_id, new_key in updates:
            conn.execute(
                """
                UPDATE transactions
                SET bank_account_id = ?, dedup_key = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (payload.bank_account_id, new_key, tx_id),
            )
        conn.execute(
            "UPDATE uploads SET bank_account_id = ? WHERE id = ?",
            (payload.bank_account_id, upload_id),
        )

    return UploadBankAccountReassignOut(
        upload_id=upload_id,
        previous_bank_account_id=prev_ba_id,
        bank_account_id=target_ba["id"],
        bank_account_name=target_ba["name"],
        updated_transactions=len(updates),
    )


@router.delete("/api/uploads/{upload_id}", response_model=UploadRollbackOut)
def rollback_upload(
    upload_id: int,
    force: bool = False,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        up_row = conn.execute(
            "SELECT id, filename, storage_key FROM uploads WHERE id = ?",
            (upload_id,),
        ).fetchone()
        if not up_row:
            raise HTTPException(status_code=404, detail="Cartola no encontrada.")

        counts_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_tx,
                SUM(CASE WHEN categorized_by IN ('manual', 'split_parent') OR parent_tx_id IS NOT NULL OR notes IS NOT NULL THEN 1 ELSE 0 END) AS manual_cnt
            FROM transactions
            WHERE upload_id = ?
            """,
            (upload_id,),
        ).fetchone()
        total_tx = int(counts_row["total_tx"] or 0) if counts_row else 0
        manual_cnt = int(counts_row["manual_cnt"] or 0) if counts_row else 0

        if manual_cnt > 0 and not force:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Esta cartola tiene {manual_cnt} movimiento(s) editado(s) manualmente. "
                    "Confirma explícitamente (force=true) para revertirla."
                ),
            )

        rec_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM receipts
            WHERE transaction_id IN (SELECT id FROM transactions WHERE upload_id = ?)
            """,
            (upload_id,),
        ).fetchone()
        detached_receipts = int(rec_row["cnt"] or 0) if rec_row else 0

    if not is_postgres_enabled():
        backup_database(reason="pre_rollback_upload")

    storage_key = up_row["storage_key"]
    filename = up_row["filename"]
    still_referenced = False

    with runtime_conn(tenant_id) as conn:
        up_tx_rows = conn.execute(
            "SELECT id FROM transactions WHERE upload_id = ?",
            (upload_id,),
        ).fetchall()
        up_tx_ids = [int(r["id"]) for r in up_tx_rows]
        if up_tx_ids:
            ph = ",".join("?" for _ in up_tx_ids)
            child_rows = conn.execute(
                f"SELECT id FROM transactions WHERE parent_tx_id IN ({ph})",
                up_tx_ids,
            ).fetchall()
            all_tx_ids = list(dict.fromkeys([*up_tx_ids, *(int(c["id"]) for c in child_rows)]))
            cleanup_reconciliations_for_deleted_txs(conn, all_tx_ids)
        conn.execute("DELETE FROM transactions WHERE upload_id = ?", (upload_id,))
        conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
        if storage_key:
            ref_row = conn.execute(
                "SELECT 1 FROM uploads WHERE storage_key = ? LIMIT 1",
                (storage_key,),
            ).fetchone()
            still_referenced = ref_row is not None

    r2_deleted = False
    if storage_key and not still_referenced and is_r2_enabled():
        try:
            get_storage_client().delete_object(storage_key)
            r2_deleted = True
        except Exception as exc:
            logger.warning(
                "No se pudo eliminar %s en R2 tras rollback de upload %s: %s",
                storage_key,
                upload_id,
                exc,
            )

    return UploadRollbackOut(
        deleted=True,
        upload_id=upload_id,
        filename=filename,
        deleted_transactions=total_tx,
        detached_receipts=detached_receipts,
        r2_deleted=r2_deleted,
    )


@router.post("/api/uploads/pdf/debit")
def upload_debit_pdf(
    file: UploadFile = File(...),
    password: str | None = Form(default=None),
    bank_account_id: int | None = Form(default=None),
    current_user: AuthUser | None = Depends(require_auth),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="El archivo debe ser un PDF (.pdf).")

    content = _read_upload_bounded(file, get_max_pdf_bytes())
    _validate_pdf_or_raise(content)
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

    if not is_postgres_enabled():
        backup_database(reason="pre_upload_debit")
    tenant_id = current_user.id if current_user else None
    stored = _archive_pdf_to_r2(
        content,
        filename=file.filename,
        tenant_id=tenant_id,
        account_type="debit_checking",
        billing_cycle=statement.billing_cycle,
    )
    try:
        with runtime_conn(tenant_id) as conn:
            result = _ingest_debit_statement(
                conn,
                file.filename,
                statement,
                stored=stored,
                bank_account_id=bank_account_id,
            )
    except Exception:
        _cleanup_r2_orphan(stored)
        raise
    result["parser_id"] = getattr(statement, "parser_id", None) or "falabella_debit_checking"
    result["bank_id"] = getattr(statement, "bank_id", None) or "falabella"
    result["storage_key"] = stored.key if stored else None
    result["stored_in_r2"] = bool(stored)
    return result


@router.get("/api/uploads/{upload_id}/download-url", response_model=UploadDownloadUrlOut)
def get_upload_download_url(
    upload_id: int,
    inline: bool = False,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute(
            "SELECT id, filename, storage_key FROM uploads WHERE id = ?",
            (upload_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Cartola no encontrada.")
    if not row["storage_key"]:
        raise HTTPException(
            status_code=404,
            detail="El archivo PDF no está respaldado en almacenamiento de objetos.",
        )
    if not is_r2_enabled():
        raise HTTPException(status_code=503, detail="Almacenamiento R2 no configurado.")
    client = get_storage_client()
    url = client.generate_presigned_download_url(
        row["storage_key"],
        filename=row["filename"],
        inline=inline,
    )
    return UploadDownloadUrlOut(
        upload_id=upload_id,
        filename=row["filename"],
        url=url,
        expires_in=client.config.presigned_url_ttl,
    )


@router.post("/api/receipts", status_code=201, response_model=ReceiptOut)
def upload_receipt(
    file: UploadFile = File(...),
    transaction_id: int | None = Form(default=None),
    notes: str | None = Form(default=None),
    current_user: AuthUser | None = Depends(require_auth),
):
    if not is_r2_enabled():
        raise HTTPException(status_code=503, detail="Almacenamiento R2 no configurado.")

    content = _read_upload_bounded(file, get_max_receipt_bytes())
    filename = file.filename or "receipt"
    try:
        mime_type = validate_receipt_bytes(
            content,
            filename=filename,
            declared_content_type=file.content_type,
            max_bytes=get_max_receipt_bytes(),
        )
    except StorageValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    tenant_id = current_user.id if current_user else None
    if transaction_id is not None:
        with runtime_conn(tenant_id) as conn:
            tx_exists = conn.execute(
                "SELECT 1 FROM transactions WHERE id = ?",
                (transaction_id,),
            ).fetchone()
        if not tx_exists:
            raise HTTPException(status_code=404, detail="Transacción no encontrada.")

    client = get_storage_client()
    sha256 = hashlib.sha256(content).hexdigest()
    key = build_object_key(
        "receipt",
        tenant_id=tenant_id,
        filename=filename,
        content_sha256=sha256,
        prefix=client.config.key_prefix,
    )
    try:
        stored = client.put_object(
            key,
            content,
            content_type=mime_type,
            metadata={"transaction_id": str(transaction_id) if transaction_id is not None else ""},
        )
    except StorageError as exc:
        raise HTTPException(
            status_code=502,
            detail="No se pudo subir el comprobante a almacenamiento de objetos.",
        ) from exc

    try:
        with runtime_conn(tenant_id) as conn:
            receipt_id = conn.insert_returning_id(
                """
                INSERT INTO receipts (
                    transaction_id, filename, content_type, file_size_bytes,
                    file_sha256, storage_key, storage_bucket, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    transaction_id,
                    filename,
                    mime_type,
                    stored.size_bytes,
                    stored.sha256,
                    stored.key,
                    stored.bucket,
                    notes,
                ),
            )
            row = conn.execute(
                """
                SELECT id, transaction_id, filename, content_type, file_size_bytes,
                       file_sha256, storage_key, notes, uploaded_at
                FROM receipts
                WHERE id = ?
                """,
                (receipt_id,),
            ).fetchone()
    except Exception:
        _cleanup_r2_orphan(stored)
        raise

    return ReceiptOut(**dict(row))


@router.get("/api/receipts", response_model=list[ReceiptOut])
def list_receipts(
    transaction_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        if transaction_id is not None:
            rows = conn.execute(
                """
                SELECT id, transaction_id, filename, content_type, file_size_bytes,
                       file_sha256, storage_key, notes, uploaded_at
                FROM receipts
                WHERE transaction_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (transaction_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, transaction_id, filename, content_type, file_size_bytes,
                       file_sha256, storage_key, notes, uploaded_at
                FROM receipts
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [ReceiptOut(**dict(r)) for r in rows]


@router.get("/api/receipts/{receipt_id}/download-url", response_model=ReceiptDownloadUrlOut)
def get_receipt_download_url(
    receipt_id: int,
    inline: bool = False,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute(
            "SELECT id, filename, content_type, storage_key FROM receipts WHERE id = ?",
            (receipt_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Comprobante no encontrado.")
    if not is_r2_enabled():
        raise HTTPException(status_code=503, detail="Almacenamiento R2 no configurado.")
    client = get_storage_client()
    url = client.generate_presigned_download_url(
        row["storage_key"],
        filename=row["filename"],
        inline=inline,
    )
    return ReceiptDownloadUrlOut(
        receipt_id=receipt_id,
        filename=row["filename"],
        content_type=row["content_type"],
        url=url,
        expires_in=client.config.presigned_url_ttl,
    )


@router.delete("/api/receipts/{receipt_id}")
def delete_receipt(
    receipt_id: int,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute(
            "SELECT id, storage_key FROM receipts WHERE id = ?",
            (receipt_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Comprobante no encontrado.")
        conn.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))

    if is_r2_enabled():
        try:
            get_storage_client().delete_object(row["storage_key"])
        except Exception as exc:
            logger.warning("Failed to delete R2 object %s for receipt %s: %s", row["storage_key"], receipt_id, exc)

    return {"deleted": True, "id": receipt_id}
