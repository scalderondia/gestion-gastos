from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass


@dataclass
class MatchResult:
    tx_type: str
    category_id: int | None
    subcategory_id: int | None
    third_party_name: str | None
    categorized_by: str
    rule_id: int | None
    exclude_from_summary: int = 0


def _rule_matches(pattern: str, match_type: str, text_upper: str) -> bool:
    pat_upper = pattern.upper().strip()
    if not pat_upper:
        return False
    if match_type == "exact":
        return text_upper == pat_upper
    if match_type == "regex":
        try:
            return re.search(pattern, text_upper, re.IGNORECASE) is not None
        except re.error:
            return False
    return pat_upper in text_upper


REFUND_KEYWORDS = (
    "DEVOLUCION",
    "DEVOLUCIÓN",
    "ANULACION",
    "ANULACIÓN",
    "REVERSO",
    "REEMBOLSO",
    "NOTA DE CREDITO",
    "NOTA DE CRÉDITO",
)

EARLY_PAYMENT_KEYWORDS = (
    "PAGO ANTICIPADO",
    "PREPAGO",
)


def match_transaction(
    conn: sqlite3.Connection,
    description_raw: str,
    description_clean: str,
    titular_adicional: str,
    valor_cuota: int,
) -> MatchResult:
    desc_raw_up = " ".join(description_raw.upper().split())
    desc_clean_up = " ".join(description_clean.upper().split())

    rules = conn.execute(
        """
        SELECT id, pattern, match_type, titular_filter, tx_type, category_id, subcategory_id,
               third_party_name, min_amount, max_amount, priority,
               COALESCE(exclude_from_summary, 0) AS exclude_from_summary
        FROM rules
        ORDER BY priority DESC,
                 (CASE WHEN min_amount IS NOT NULL OR max_amount IS NOT NULL THEN 1 ELSE 0 END) DESC,
                 LENGTH(pattern) DESC,
                 id ASC
        """
    ).fetchall()

    abs_amt = abs(int(valor_cuota or 0))
    for r in rules:
        tf = (r["titular_filter"] or "all").lower()
        if tf != "all" and tf != titular_adicional.lower():
            continue
        if r["min_amount"] is not None and abs_amt < int(r["min_amount"]):
            continue
        if r["max_amount"] is not None and abs_amt > int(r["max_amount"]):
            continue
        if _rule_matches(r["pattern"], r["match_type"], desc_raw_up) or _rule_matches(
            r["pattern"], r["match_type"], desc_clean_up
        ):
            return MatchResult(
                tx_type=r["tx_type"],
                category_id=r["category_id"],
                subcategory_id=r["subcategory_id"],
                third_party_name=r["third_party_name"],
                categorized_by="rule",
                rule_id=r["id"],
                exclude_from_summary=int(r["exclude_from_summary"] or 0),
            )

    # Pagos anticipados de la tarjeta CMR (rebajan deuda/cupo sin descontar gasto propio)
    if any(kw in desc_raw_up or kw in desc_clean_up for kw in EARLY_PAYMENT_KEYWORDS):
        return MatchResult(
            tx_type="pago_anticipado",
            category_id=None,
            subcategory_id=None,
            third_party_name=None,
            categorized_by="auto_payment",
            rule_id=None,
        )

    # Devoluciones / anulaciones / reversos de compras: quedan como gasto negativo para descontar del resumen
    if valor_cuota < 0 and any(kw in desc_raw_up or kw in desc_clean_up for kw in REFUND_KEYWORDS):
        return MatchResult(
            tx_type="gasto",
            category_id=None,
            subcategory_id=None,
            third_party_name=None,
            categorized_by="uncategorized",
            rule_id=None,
        )

    # Respaldo automático si es un abono o pago de tarjeta negativo
    if "PAGO TARJETA" in desc_raw_up or valor_cuota < 0:
        return MatchResult(
            tx_type="pago_tarjeta",
            category_id=None,
            subcategory_id=None,
            third_party_name=None,
            categorized_by="auto_payment",
            rule_id=None,
        )

    return MatchResult(
        tx_type="gasto",
        category_id=None,
        subcategory_id=None,
        third_party_name=None,
        categorized_by="uncategorized",
        rule_id=None,
    )


def apply_rules_to_existing(conn: sqlite3.Connection, only_uncategorized: bool = True) -> int:
    where = "WHERE categorized_by = 'uncategorized'" if only_uncategorized else "WHERE categorized_by != 'manual'"
    rows = conn.execute(
        f"SELECT id, description_raw, description_clean, titular_adicional, valor_cuota FROM transactions {where}"
    ).fetchall()

    updated = 0
    for row in rows:
        res = match_transaction(
            conn,
            row["description_raw"],
            row["description_clean"],
            row["titular_adicional"],
            row["valor_cuota"],
        )
        if res.categorized_by != "uncategorized":
            conn.execute(
                """
                UPDATE transactions
                SET tx_type = ?, category_id = ?, subcategory_id = ?, third_party_name = ?,
                    categorized_by = ?, rule_id = ?, exclude_from_summary = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    res.tx_type,
                    res.category_id,
                    res.subcategory_id,
                    res.third_party_name,
                    res.categorized_by,
                    res.rule_id,
                    res.exclude_from_summary,
                    row["id"],
                ),
            )
            updated += 1
    return updated
