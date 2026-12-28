from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import functools
import re
import re._constants as _re_constants
import re._parser as _re_parser
import sqlite3

MAX_REGEX_PATTERN_LENGTH = 200
_MAX_REGEX_INPUT_LENGTH = 500


@dataclass
class MatchResult:
    tx_type: str
    category_id: int | None
    subcategory_id: int | None
    third_party_name: str | None
    categorized_by: str
    rule_id: int | None
    exclude_from_summary: int = 0


def _check_safe_regex_ast(subpattern, in_repeat: bool = False) -> None:
    repeat_ops = {
        _re_constants.MAX_REPEAT,
        _re_constants.MIN_REPEAT,
        getattr(_re_constants, "POSSESSIVE_REPEAT", None),
    }
    for op, av in subpattern:
        if op in repeat_ops:
            if in_repeat:
                raise ValueError("Patrón regex rechazado: cuantificadores anidados no permitidos.")
            _check_safe_regex_ast(av[2], in_repeat=True)
        elif op == _re_constants.BRANCH:
            if in_repeat:
                raise ValueError("Patrón regex rechazado: alternancias dentro de cuantificadores no permitidas.")
            for branch in av[1]:
                _check_safe_regex_ast(branch, in_repeat=in_repeat)
        elif op == _re_constants.SUBPATTERN:
            _check_safe_regex_ast(av[-1], in_repeat=in_repeat)
        elif op in (_re_constants.GROUPREF, _re_constants.GROUPREF_EXISTS):
            raise ValueError("Patrón regex rechazado: backreferences no permitidas.")
        elif op in (_re_constants.ASSERT, _re_constants.ASSERT_NOT):
            if in_repeat:
                raise ValueError("Patrón regex rechazado: lookarounds dentro de cuantificadores no permitidos.")
            _check_safe_regex_ast(av[1], in_repeat=in_repeat)


def validate_regex_pattern(pattern: str) -> re.Pattern[str]:
    """Validate that a rule regex pattern is syntactically valid and free of ReDoS constructs."""
    if len(pattern) > MAX_REGEX_PATTERN_LENGTH:
        raise ValueError(f"El patrón regex excede el máximo de {MAX_REGEX_PATTERN_LENGTH} caracteres.")
    try:
        parsed = _re_parser.parse(pattern)
        _check_safe_regex_ast(parsed)
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Patrón regex inválido: {exc}") from exc


@functools.lru_cache(maxsize=512)
def _compile_safe_regex(pattern: str) -> re.Pattern[str] | None:
    try:
        return validate_regex_pattern(pattern)
    except ValueError:
        return None


def _rule_matches(pattern: str, match_type: str, text_upper: str) -> bool:
    pat_upper = pattern.upper().strip()
    if not pat_upper:
        return False
    if match_type == "exact":
        return text_upper == pat_upper
    if match_type == "regex":
        compiled = _compile_safe_regex(pattern)
        if compiled is None:
            return False
        return compiled.search(text_upper[:_MAX_REGEX_INPUT_LENGTH]) is not None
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


def load_ordered_rules(conn: sqlite3.Connection) -> list[dict]:
    """Carga y pre-normaliza las reglas ordenadas por prioridad para evitar N+1 queries."""
    rows = conn.execute(
        """
        SELECT id, pattern, match_type, titular_filter, tx_type, category_id, subcategory_id,
               third_party_name, min_amount, max_amount, priority,
               COALESCE(exclude_from_summary, FALSE) AS exclude_from_summary
        FROM rules
        ORDER BY priority DESC,
                 (CASE WHEN min_amount IS NOT NULL OR max_amount IS NOT NULL THEN 1 ELSE 0 END) DESC,
                 LENGTH(pattern) DESC,
                 id ASC
        """
    ).fetchall()
    return [
        {
            "id": r["id"],
            "pattern": r["pattern"],
            "match_type": r["match_type"],
            "titular_filter": (r["titular_filter"] or "all").lower(),
            "tx_type": r["tx_type"],
            "category_id": r["category_id"],
            "subcategory_id": r["subcategory_id"],
            "third_party_name": r["third_party_name"],
            "min_amount": int(r["min_amount"]) if r["min_amount"] is not None else None,
            "max_amount": int(r["max_amount"]) if r["max_amount"] is not None else None,
            "priority": r["priority"],
            "exclude_from_summary": int(r["exclude_from_summary"] or 0),
        }
        for r in rows
    ]


def match_transaction(
    conn: sqlite3.Connection,
    description_raw: str,
    description_clean: str,
    titular_adicional: str,
    valor_cuota: int,
    *,
    rules: Sequence[dict] | None = None,
) -> MatchResult:
    desc_raw_up = " ".join(description_raw.upper().split())
    desc_clean_up = " ".join(description_clean.upper().split())

    active_rules = rules if rules is not None else load_ordered_rules(conn)

    abs_amt = abs(int(valor_cuota or 0))
    titular_low = titular_adicional.lower()
    for r in active_rules:
        tf = (r["titular_filter"] or "all").lower()
        if tf != "all" and tf != titular_low:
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
    where = (
        "WHERE categorized_by = 'uncategorized'"
        if only_uncategorized
        else "WHERE categorized_by NOT IN ('manual', 'split_parent')"
    )
    rows = conn.execute(
        f"SELECT id, description_raw, description_clean, titular_adicional, valor_cuota FROM transactions {where}"
    ).fetchall()
    rules = load_ordered_rules(conn)

    updated = 0
    for row in rows:
        res = match_transaction(
            conn,
            row["description_raw"],
            row["description_clean"],
            row["titular_adicional"],
            row["valor_cuota"],
            rules=rules,
        )
        if res.categorized_by != "uncategorized":
            conn.execute(
                """
                UPDATE transactions
                SET tx_type = ?, category_id = ?, subcategory_id = ?, third_party_name = ?,
                    categorized_by = ?, rule_id = ?, exclude_from_summary = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    res.tx_type,
                    res.category_id,
                    res.subcategory_id,
                    res.third_party_name,
                    res.categorized_by,
                    res.rule_id,
                    bool(res.exclude_from_summary),
                    row["id"],
                ),
            )
            updated += 1
    return updated
