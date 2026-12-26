"""Backward-compatible shim for legacy imports from ``app.debit_parser``."""
from __future__ import annotations

from app.parsers.base import DebitStatement, DebitTransaction
from app.parsers.falabella_debit import (
    ACCT_NUMBER_RE,
    DATE_RE,
    HEADER_NOISE,
    MONEY_RE,
    ROW_RE,
    SALDO_DISP_RE,
    STATEMENT_DATE_ES,
    _guess_tx_type,
    _is_noise,
    parse_falabella_debit_lines,
    parse_falabella_debit_pdf,
)
from app.utils import (
    SPANISH_MONTHS,
    canonical_for_key,
    clean_description,
    make_debit_dedup_key,
    parse_clp,
    to_iso_date,
)

__all__ = [
    "ACCT_NUMBER_RE",
    "DATE_RE",
    "DebitStatement",
    "DebitTransaction",
    "HEADER_NOISE",
    "MONEY_RE",
    "ROW_RE",
    "SALDO_DISP_RE",
    "SPANISH_MONTHS",
    "STATEMENT_DATE_ES",
    "_guess_tx_type",
    "_is_noise",
    "canonical_for_key",
    "clean_description",
    "make_debit_dedup_key",
    "parse_clp",
    "parse_falabella_debit_lines",
    "parse_falabella_debit_pdf",
    "to_iso_date",
]
