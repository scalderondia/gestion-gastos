from __future__ import annotations

from datetime import date
from typing import Any

from app.categorizer import REFUND_KEYWORDS
from app.db_runtime import CompatConnection

NON_CREDIT_ACCOUNTS = ("debit_checking", "mercado_pago", "cash")

CARD_PAYMENT_KEYWORDS = (
    "PAGO TARJETA",
    "PAGO CMR",
    "CMR",
    "TARJETA DE CREDITO",
    "TARJETA DE CRÉDITO",
    "PAGO EN LINEA",
    "PAGO EN LÍNEA",
    "PAGO ANTICIPADO",
    "PREPAGO",
    "FALABELLA",
)

INTERNAL_TRANSFER_KEYWORDS = (
    "MERCADO PAGO",
    "MERCADOPAGO",
    "TRASPASO",
    "TRANSFERENCIA",
    "TRANSF",
    "GIRO",
    "CAJERO",
    "DEPOSITO",
    "DEPÓSITO",
    "BILLETERA",
)


def _to_date(val: Any) -> date:
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val)[:10])


def _tx_text_upper(tx: dict[str, Any]) -> str:
    raw = str(tx.get("description_raw") or "")
    clean = str(tx.get("description_clean") or "")
    return f"{raw} {clean}".upper()


def _is_refund(tx: dict[str, Any]) -> bool:
    txt = _tx_text_upper(tx)
    return any(kw in txt for kw in REFUND_KEYWORDS)


def _has_card_payment_signal(
    src: dict[str, Any],
    tgt: dict[str, Any],
    cards_by_id: dict[int, tuple[str, str]],
) -> bool:
    if src.get("tx_type") in ("pago_tarjeta", "pago_anticipado"):
        return True
    txt = _tx_text_upper(src)
    if any(kw in txt for kw in CARD_PAYMENT_KEYWORDS):
        return True
    card_id = tgt.get("credit_card_id")
    if card_id is not None and int(card_id) in cards_by_id:
        name, last4 = cards_by_id[int(card_id)]
        if last4 and last4 in txt:
            return True
        if name and name.upper() in txt:
            return True
    return False


def _has_internal_transfer_signal(src: dict[str, Any], tgt: dict[str, Any]) -> bool:
    if src.get("tx_type") == "traspaso_propio" or tgt.get("tx_type") == "traspaso_propio":
        return True
    src_txt = _tx_text_upper(src)
    tgt_txt = _tx_text_upper(tgt)
    combined = f"{src_txt} {tgt_txt}"
    return any(kw in combined for kw in INTERNAL_TRANSFER_KEYWORDS)


def _is_manual_categorized_expense(tx: dict[str, Any]) -> bool:
    return (
        tx.get("categorized_by") == "manual"
        and tx.get("tx_type") == "gasto"
        and tx.get("category_id") is not None
    )


def _apply_confirmed_tx_updates(
    conn: CompatConnection,
    src: dict[str, Any],
    tgt: dict[str, Any],
    kind: str,
    *,
    categorized_by: str,
) -> None:
    if kind == "card_payment":
        target_pay_type = "pago_anticipado" if tgt.get("tx_type") == "pago_anticipado" else "pago_tarjeta"
        conn.execute(
            """
            UPDATE transactions
            SET tx_type = ?, category_id = NULL, subcategory_id = NULL,
                categorized_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (target_pay_type, categorized_by, int(src["id"])),
        )
        if tgt.get("tx_type") not in ("pago_tarjeta", "pago_anticipado"):
            conn.execute(
                """
                UPDATE transactions
                SET tx_type = ?, category_id = NULL, subcategory_id = NULL,
                    categorized_by = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (target_pay_type, categorized_by, int(tgt["id"])),
            )
        return

    # internal_transfer: preserve is_income on both legs so wallet balances remain exact
    for tx in (src, tgt):
        conn.execute(
            """
            UPDATE transactions
            SET tx_type = 'traspaso_propio', category_id = NULL, subcategory_id = NULL,
                categorized_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (categorized_by, int(tx["id"])),
        )


def reconcile_transactions(
    conn: CompatConnection,
    *,
    candidate_tx_ids: list[int] | None = None,
    month: str | None = None,
) -> dict[str, int]:
    """Detect and auto-reconcile or suggest card payments and internal transfers."""
    rec_rows = conn.execute(
        "SELECT source_tx_id, target_tx_id, status FROM transaction_reconciliations"
    ).fetchall()
    confirmed_tx_ids: set[int] = set()
    existing_pairs: dict[tuple[int, int], str] = {}
    for r in rec_rows:
        s_id = int(r["source_tx_id"])
        t_id = int(r["target_tx_id"])
        st = str(r["status"])
        existing_pairs[(s_id, t_id)] = st
        if st == "confirmed":
            confirmed_tx_ids.add(s_id)
            confirmed_tx_ids.add(t_id)

    cards_by_id: dict[int, tuple[str, str]] = {}
    for c in conn.execute("SELECT id, name, last4 FROM credit_cards").fetchall():
        cards_by_id[int(c["id"])] = (str(c["name"] or ""), str(c["last4"] or ""))

    tx_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, account_type, purchase_date, purchase_month, billing_cycle,
                   description_raw, description_clean, monto, valor_cuota,
                   is_income, tx_type, category_id, categorized_by,
                   credit_card_id, bank_account_id, COALESCE(exclude_from_summary, FALSE) AS exclude_from_summary
            FROM transactions
            WHERE COALESCE(exclude_from_summary, FALSE) = FALSE
              AND COALESCE(categorized_by, '') != 'split_parent'
            ORDER BY purchase_date ASC, id ASC
            """
        ).fetchall()
    ]

    candidate_set = set(int(x) for x in candidate_tx_ids) if candidate_tx_ids else None
    active_txs = [t for t in tx_rows if int(t["id"]) not in confirmed_tx_ids]

    sources_non_credit = [
        t for t in active_txs
        if t["account_type"] in NON_CREDIT_ACCOUNTS
        and not bool(t["is_income"])
        and abs(int(t["monto"] or 0)) > 0
    ]
    targets_non_credit_in = [
        t for t in active_txs
        if t["account_type"] in NON_CREDIT_ACCOUNTS
        and bool(t["is_income"])
        and abs(int(t["monto"] or 0)) > 0
    ]
    targets_credit_pay = [
        t for t in active_txs
        if t["account_type"] == "credit_cmr"
        and (
            t["tx_type"] in ("pago_tarjeta", "pago_anticipado")
            or (int(t["valor_cuota"] or 0) < 0 and not _is_refund(t))
        )
        and abs(int(t["valor_cuota"] or 0)) > 0
    ]

    candidates: list[dict[str, Any]] = []

    def _in_scope(src: dict[str, Any], tgt: dict[str, Any]) -> bool:
        if candidate_set is not None and int(src["id"]) not in candidate_set and int(tgt["id"]) not in candidate_set:
            return False
        if month and src.get("purchase_month") != month and tgt.get("purchase_month") != month:
            return False
        return True

    # 1. Card payment candidates
    for src in sources_non_credit:
        src_amt = abs(int(src["monto"] or 0))
        src_date = _to_date(src["purchase_date"])
        for tgt in targets_credit_pay:
            if not _in_scope(src, tgt):
                continue
            tgt_amt = abs(int(tgt["valor_cuota"] or 0))
            if src_amt != tgt_amt:
                continue
            date_diff = abs((_to_date(tgt["purchase_date"]) - src_date).days)
            if date_diff > 7:
                continue
            has_kw = _has_card_payment_signal(src, tgt, cards_by_id)
            if date_diff > 4 and not has_kw:
                continue
            if has_kw and date_diff <= 1:
                conf = 98
                reason = f"exact_amount+{date_diff}d+payment_kw"
            elif has_kw and date_diff <= 3:
                conf = 90
                reason = f"exact_amount+{date_diff}d+payment_kw"
            elif has_kw:
                conf = 82
                reason = f"exact_amount+{date_diff}d+payment_kw"
            else:
                conf = 75 if date_diff <= 1 else 70
                reason = f"exact_amount+{date_diff}d"
            candidates.append(
                {
                    "src": src,
                    "tgt": tgt,
                    "kind": "card_payment",
                    "confidence": conf,
                    "date_diff": date_diff,
                    "reason": reason,
                }
            )

    # 2. Internal transfer candidates
    for src in sources_non_credit:
        src_amt = abs(int(src["monto"] or 0))
        src_date = _to_date(src["purchase_date"])
        for tgt in targets_non_credit_in:
            if tgt["account_type"] == src["account_type"]:
                if src["account_type"] != "debit_checking":
                    continue
                if src.get("bank_account_id") == tgt.get("bank_account_id"):
                    continue
            if not _in_scope(src, tgt):
                continue
            tgt_amt = abs(int(tgt["monto"] or 0))
            if src_amt != tgt_amt:
                continue
            date_diff = abs((_to_date(tgt["purchase_date"]) - src_date).days)
            if date_diff > 3:
                continue
            has_kw = _has_internal_transfer_signal(src, tgt)
            if has_kw and date_diff <= 1:
                conf = 95
                reason = f"exact_amount+{date_diff}d+transfer_kw"
            elif has_kw:
                conf = 86
                reason = f"exact_amount+{date_diff}d+transfer_kw"
            else:
                conf = 76 if date_diff <= 1 else 70
                reason = f"exact_amount+{date_diff}d"
            candidates.append(
                {
                    "src": src,
                    "tgt": tgt,
                    "kind": "internal_transfer",
                    "confidence": conf,
                    "date_diff": date_diff,
                    "reason": reason,
                }
            )

    # Count degree per (node, kind) to detect ambiguity
    src_deg: dict[tuple[int, str], int] = {}
    tgt_deg: dict[tuple[int, str], int] = {}
    for c in candidates:
        s_id = int(c["src"]["id"])
        t_id = int(c["tgt"]["id"])
        k = c["kind"]
        if (s_id, t_id) in existing_pairs:
            continue
        src_deg[(s_id, k)] = src_deg.get((s_id, k), 0) + 1
        tgt_deg[(t_id, k)] = tgt_deg.get((t_id, k), 0) + 1

    candidates.sort(
        key=lambda c: (-int(c["confidence"]), int(c["date_diff"]), int(c["src"]["id"]), int(c["tgt"]["id"]))
    )

    used_tx_ids: set[int] = set()
    auto_confirmed = 0
    suggested = 0

    for c in candidates:
        src = c["src"]
        tgt = c["tgt"]
        s_id = int(src["id"])
        t_id = int(tgt["id"])
        k = c["kind"]
        if (s_id, t_id) in existing_pairs:
            continue
        if s_id in used_tx_ids or t_id in used_tx_ids:
            continue

        used_tx_ids.add(s_id)
        used_tx_ids.add(t_id)

        is_ambiguous = src_deg.get((s_id, k), 0) > 1 or tgt_deg.get((t_id, k), 0) > 1
        has_manual = _is_manual_categorized_expense(src) or _is_manual_categorized_expense(tgt)
        should_confirm = int(c["confidence"]) >= 85 and not is_ambiguous and not has_manual
        status = "confirmed" if should_confirm else "suggested"

        conn.insert_returning_id(
            """
            INSERT INTO transaction_reconciliations (
                source_tx_id, target_tx_id, kind, status, confidence, match_reason,
                prev_source_tx_type, prev_target_tx_type, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'auto')
            """,
            (
                s_id,
                t_id,
                k,
                status,
                int(c["confidence"]),
                c["reason"],
                src["tx_type"],
                tgt["tx_type"],
            ),
        )
        existing_pairs[(s_id, t_id)] = status
        if should_confirm:
            _apply_confirmed_tx_updates(conn, src, tgt, k, categorized_by="auto_reconciled")
            auto_confirmed += 1
        else:
            suggested += 1

    return {"auto_confirmed": auto_confirmed, "suggested": suggested}


def _fetch_rec_with_txs(conn: CompatConnection, rec_id: int) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    rec = conn.execute("SELECT * FROM transaction_reconciliations WHERE id = ?", (rec_id,)).fetchone()
    if not rec:
        raise LookupError("Conciliación no encontrada")
    src = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(rec["source_tx_id"]),)).fetchone()
    tgt = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(rec["target_tx_id"]),)).fetchone()
    if not src or not tgt:
        raise LookupError("Transacción asociada no encontrada")
    return dict(rec), dict(src), dict(tgt)


def _dismiss_other_suggestions(
    conn: CompatConnection,
    rec_id: int,
    src_id: int,
    tgt_id: int,
) -> None:
    conn.execute(
        """
        UPDATE transaction_reconciliations
        SET status = 'rejected', updated_at = CURRENT_TIMESTAMP
        WHERE id != ? AND status = 'suggested'
          AND (source_tx_id IN (?, ?) OR target_tx_id IN (?, ?))
        """,
        (rec_id, src_id, tgt_id, src_id, tgt_id),
    )


def confirm_reconciliation(conn: CompatConnection, rec_id: int) -> dict[str, Any]:
    rec, src, tgt = _fetch_rec_with_txs(conn, rec_id)
    if rec["status"] == "confirmed":
        return rec
    if src.get("categorized_by") == "split_parent" or tgt.get("categorized_by") == "split_parent":
        raise ValueError("No se puede conciliar un movimiento dividido (split_parent)")
    conflict = conn.execute(
        """
        SELECT id FROM transaction_reconciliations
        WHERE id != ? AND status = 'confirmed'
          AND (source_tx_id IN (?, ?) OR target_tx_id IN (?, ?))
        """,
        (rec_id, int(src["id"]), int(tgt["id"]), int(src["id"]), int(tgt["id"])),
    ).fetchone()
    if conflict:
        raise ValueError("Una de las transacciones ya está confirmada en otra conciliación")

    conn.execute(
        """
        UPDATE transaction_reconciliations
        SET status = 'confirmed',
            prev_source_tx_type = COALESCE(prev_source_tx_type, ?),
            prev_target_tx_type = COALESCE(prev_target_tx_type, ?),
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (src["tx_type"], tgt["tx_type"], rec_id),
    )
    _apply_confirmed_tx_updates(conn, src, tgt, str(rec["kind"]), categorized_by="manual")
    _dismiss_other_suggestions(conn, rec_id, int(src["id"]), int(tgt["id"]))
    return dict(conn.execute("SELECT * FROM transaction_reconciliations WHERE id = ?", (rec_id,)).fetchone())


def reject_reconciliation(conn: CompatConnection, rec_id: int) -> dict[str, Any]:
    rec = conn.execute("SELECT * FROM transaction_reconciliations WHERE id = ?", (rec_id,)).fetchone()
    if not rec:
        raise LookupError("Conciliación no encontrada")
    conn.execute(
        "UPDATE transaction_reconciliations SET status = 'rejected', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (rec_id,),
    )
    return dict(conn.execute("SELECT * FROM transaction_reconciliations WHERE id = ?", (rec_id,)).fetchone())


def create_manual_reconciliation(
    conn: CompatConnection,
    *,
    source_tx_id: int,
    target_tx_id: int,
    kind: str,
) -> dict[str, Any]:
    if source_tx_id == target_tx_id:
        raise ValueError("Las transacciones origen y destino deben ser distintas")
    src_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (source_tx_id,)).fetchone()
    tgt_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (target_tx_id,)).fetchone()
    if not src_row or not tgt_row:
        raise LookupError("Transacción origen o destino no encontrada")
    src = dict(src_row)
    tgt = dict(tgt_row)
    if src.get("categorized_by") == "split_parent" or tgt.get("categorized_by") == "split_parent":
        raise ValueError("No se puede conciliar un movimiento dividido (split_parent)")

    conflict = conn.execute(
        """
        SELECT id FROM transaction_reconciliations
        WHERE status = 'confirmed'
          AND NOT (source_tx_id = ? AND target_tx_id = ?)
          AND (source_tx_id IN (?, ?) OR target_tx_id IN (?, ?))
        """,
        (source_tx_id, target_tx_id, source_tx_id, target_tx_id, source_tx_id, target_tx_id),
    ).fetchone()
    if conflict:
        raise ValueError("Una de las transacciones ya pertenece a otra conciliación confirmada")

    existing = conn.execute(
        "SELECT id FROM transaction_reconciliations WHERE source_tx_id = ? AND target_tx_id = ?",
        (source_tx_id, target_tx_id),
    ).fetchone()
    if existing:
        rec_id = int(existing["id"])
        conn.execute(
            """
            UPDATE transaction_reconciliations
            SET kind = ?, status = 'confirmed', confidence = 100, match_reason = 'manual_link',
                prev_source_tx_type = ?, prev_target_tx_type = ?, created_by = 'manual',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (kind, src["tx_type"], tgt["tx_type"], rec_id),
        )
    else:
        rec_id = conn.insert_returning_id(
            """
            INSERT INTO transaction_reconciliations (
                source_tx_id, target_tx_id, kind, status, confidence, match_reason,
                prev_source_tx_type, prev_target_tx_type, created_by
            ) VALUES (?, ?, ?, 'confirmed', 100, 'manual_link', ?, ?, 'manual')
            """,
            (source_tx_id, target_tx_id, kind, src["tx_type"], tgt["tx_type"]),
        )

    _apply_confirmed_tx_updates(conn, src, tgt, kind, categorized_by="manual")
    _dismiss_other_suggestions(conn, rec_id, source_tx_id, target_tx_id)
    return dict(conn.execute("SELECT * FROM transaction_reconciliations WHERE id = ?", (rec_id,)).fetchone())


def unlink_reconciliation(
    conn: CompatConnection,
    rec_id: int,
    *,
    suppress_auto: bool = True,
) -> dict[str, Any]:
    rec, src, tgt = _fetch_rec_with_txs(conn, rec_id)
    if rec["status"] == "confirmed":
        prev_s = rec.get("prev_source_tx_type")
        if prev_s and src["tx_type"] in ("pago_tarjeta", "pago_anticipado", "traspaso_propio"):
            new_cat_by = "uncategorized" if src.get("categorized_by") == "auto_reconciled" else src.get("categorized_by")
            conn.execute(
                "UPDATE transactions SET tx_type = ?, categorized_by = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (prev_s, new_cat_by, int(src["id"])),
            )
        prev_t = rec.get("prev_target_tx_type")
        if prev_t and tgt["tx_type"] in ("traspaso_propio", "pago_tarjeta", "pago_anticipado"):
            new_cat_by = "uncategorized" if tgt.get("categorized_by") == "auto_reconciled" else tgt.get("categorized_by")
            conn.execute(
                "UPDATE transactions SET tx_type = ?, categorized_by = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (prev_t, new_cat_by, int(tgt["id"])),
            )

    if suppress_auto:
        conn.execute(
            "UPDATE transaction_reconciliations SET status = 'rejected', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (rec_id,),
        )
    else:
        conn.execute("DELETE FROM transaction_reconciliations WHERE id = ?", (rec_id,))
    return {"ok": True, "id": rec_id, "suppressed": suppress_auto}


def list_reconciliations(
    conn: CompatConnection,
    *,
    status: str = "all",
    month: str | None = None,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if status != "all":
        where.append("r.status = ?")
        params.append(status)
    if month:
        where.append("(s.purchase_month = ? OR t.purchase_month = ?)")
        params.extend([month, month])
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    rows = conn.execute(
        f"""
        SELECT
            r.id, r.source_tx_id, r.target_tx_id, r.kind, r.status, r.confidence,
            r.match_reason, r.prev_source_tx_type, r.prev_target_tx_type, r.created_by,
            r.created_at, r.updated_at,
            s.purchase_date AS source_date, s.purchase_month AS source_month,
            s.account_type AS source_account, s.description_clean AS source_description,
            s.monto AS source_monto, s.tx_type AS source_tx_type,
            t.purchase_date AS target_date, t.purchase_month AS target_month,
            t.account_type AS target_account, t.description_clean AS target_description,
            t.monto AS target_monto, t.valor_cuota AS target_valor_cuota, t.tx_type AS target_tx_type
        FROM transaction_reconciliations r
        JOIN transactions s ON s.id = r.source_tx_id
        JOIN transactions t ON t.id = r.target_tx_id
        {where_sql}
        ORDER BY
            CASE r.status WHEN 'suggested' THEN 0 WHEN 'confirmed' THEN 1 ELSE 2 END,
            r.confidence DESC,
            s.purchase_date DESC,
            r.id DESC
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def cleanup_reconciliations_for_deleted_txs(conn: CompatConnection, tx_ids: list[int]) -> int:
    """Restore surviving counterparts and delete reconciliations referencing deleted tx_ids."""
    unique_ids = [int(x) for x in dict.fromkeys(tx_ids) if x is not None]
    if not unique_ids:
        return 0
    id_set = set(unique_ids)
    placeholders = ",".join("?" for _ in unique_ids)
    rec_rows = conn.execute(
        f"""
        SELECT id, source_tx_id, target_tx_id, status, prev_source_tx_type, prev_target_tx_type
        FROM transaction_reconciliations
        WHERE source_tx_id IN ({placeholders}) OR target_tx_id IN ({placeholders})
        """,
        (*unique_ids, *unique_ids),
    ).fetchall()
    if not rec_rows:
        return 0

    for rr in rec_rows:
        if rr["status"] != "confirmed":
            continue
        src_id = int(rr["source_tx_id"])
        tgt_id = int(rr["target_tx_id"])
        if src_id not in id_set:
            prev_s = rr["prev_source_tx_type"]
            src = conn.execute(
                "SELECT id, tx_type, categorized_by FROM transactions WHERE id = ?",
                (src_id,),
            ).fetchone()
            if src and prev_s and src["tx_type"] in ("pago_tarjeta", "pago_anticipado", "traspaso_propio"):
                new_cat_by = "uncategorized" if src["categorized_by"] == "auto_reconciled" else src["categorized_by"]
                conn.execute(
                    "UPDATE transactions SET tx_type = ?, categorized_by = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (prev_s, new_cat_by, src_id),
                )
        if tgt_id not in id_set:
            prev_t = rr["prev_target_tx_type"]
            tgt = conn.execute(
                "SELECT id, tx_type, categorized_by FROM transactions WHERE id = ?",
                (tgt_id,),
            ).fetchone()
            if tgt and prev_t and tgt["tx_type"] in ("traspaso_propio", "pago_tarjeta", "pago_anticipado"):
                new_cat_by = "uncategorized" if tgt["categorized_by"] == "auto_reconciled" else tgt["categorized_by"]
                conn.execute(
                    "UPDATE transactions SET tx_type = ?, categorized_by = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (prev_t, new_cat_by, tgt_id),
                )

    conn.execute(
        f"""
        DELETE FROM transaction_reconciliations
        WHERE source_tx_id IN ({placeholders}) OR target_tx_id IN ({placeholders})
        """,
        (*unique_ids, *unique_ids),
    )
    return len(rec_rows)
