"""Backward-compatible shim for legacy imports from ``app.pdf_parser``."""
from __future__ import annotations

from app.parsers.base import ParsedStatement, ParsedTransaction
from app.parsers.falabella_cmr import (
    ANULADO_PREFIX_RE,
    BILLING_PERIOD_RE,
    CARD_RE,
    DATE_RE,
    HEADER_NOISE_PREFIXES,
    MONEY_RE,
    NEXT_BILLING_RE,
    NEXT_DUE_RE,
    SPANISH_DATE_RE,
    TRAILING_ROW_RE,
    _extract_metadata,
    _is_noise_line,
    parse_falabella_lines,
    parse_falabella_pdf,
)
from app.utils import (
    SPANISH_MONTHS,
    canonical_for_key,
    clean_description,
    make_dedup_key,
    parse_clp,
    to_iso_date,
)

__all__ = [
    "ANULADO_PREFIX_RE",
    "BILLING_PERIOD_RE",
    "CARD_RE",
    "DATE_RE",
    "HEADER_NOISE_PREFIXES",
    "MONEY_RE",
    "NEXT_BILLING_RE",
    "NEXT_DUE_RE",
    "SPANISH_DATE_RE",
    "SPANISH_MONTHS",
    "TRAILING_ROW_RE",
    "ParsedStatement",
    "ParsedTransaction",
    "_extract_metadata",
    "_is_noise_line",
    "canonical_for_key",
    "clean_description",
    "make_dedup_key",
    "parse_clp",
    "parse_falabella_lines",
    "parse_falabella_pdf",
    "to_iso_date",
]
