from __future__ import annotations

from app.parsers.base import (
    AnyParsedStatement,
    BaseStatementParser,
    DebitStatement,
    DebitTransaction,
    FileFormat,
    ParsedStatement,
    ParsedTransaction,
    ParserError,
    PasswordProtectedPDFError,
    StatementAccountType,
    StatementContext,
    UnsupportedStatementError,
    extract_pdf_lines,
)
from app.parsers.falabella_cmr import FalabellaCMRParser, parse_falabella_lines, parse_falabella_pdf
from app.parsers.falabella_debit import (
    FalabellaDebitParser,
    parse_falabella_debit_lines,
    parse_falabella_debit_pdf,
)
from app.parsers.registry import ParserRegistry, create_default_registry, default_registry

__all__ = [
    "AnyParsedStatement",
    "BaseStatementParser",
    "DebitStatement",
    "DebitTransaction",
    "FalabellaCMRParser",
    "FalabellaDebitParser",
    "FileFormat",
    "ParsedStatement",
    "ParsedTransaction",
    "ParserError",
    "ParserRegistry",
    "PasswordProtectedPDFError",
    "StatementAccountType",
    "StatementContext",
    "UnsupportedStatementError",
    "create_default_registry",
    "default_registry",
    "extract_pdf_lines",
    "parse_falabella_debit_lines",
    "parse_falabella_debit_pdf",
    "parse_falabella_lines",
    "parse_falabella_pdf",
]
