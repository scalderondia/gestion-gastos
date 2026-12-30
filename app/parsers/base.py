from __future__ import annotations

import io
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, BinaryIO, Literal

import pdfplumber

FileFormat = Literal["pdf", "csv"]
StatementAccountType = Literal["credit_cmr", "debit_checking"]


class ParserError(Exception):
    """Base error for statement parsing failures."""


class PasswordProtectedPDFError(ParserError):
    """Raised when a PDF requires a password or the provided password is invalid."""


class UnsupportedStatementError(ParserError):
    """Raised when no registered parser can handle the uploaded statement."""


@dataclass(frozen=True)
class StatementContext:
    """Lightweight pre-extracted context shared across parser plugins during detection."""

    filename: str
    content: bytes
    file_format: FileFormat
    first_page_text: str | None = None
    text_preview: str = ""
    pdf_read_error: Exception | None = None


@dataclass
class ParsedTransaction:
    purchase_date: str         # YYYY-MM-DD
    purchase_month: str        # YYYY-MM
    billing_cycle: str         # YYYY-MM
    description_raw: str
    description_clean: str
    titular_adicional: str
    monto: int
    cuotas_pendientes: int
    valor_cuota: int
    occurrence_index: int
    dedup_key: str


@dataclass
class ParsedStatement:
    statement_date: str | None
    next_billing_date: str | None
    next_due_date: str | None
    billing_cycle: str
    card_last4: str | None
    transactions: list[ParsedTransaction]
    bank_id: str = "falabella"
    parser_id: str | None = None
    account_type: StatementAccountType = "credit_cmr"
    skipped_foreign_currency_rows: int = 0


@dataclass
class DebitTransaction:
    dedup_key: str
    occurrence_index: int
    purchase_date: str
    purchase_month: str
    billing_cycle: str
    description_raw: str
    description_clean: str
    monto: int
    saldo: int | None
    is_income: int              # 1 = abono, 0 = cargo
    tx_type: str                # gasto | ingreso | pago_tarjeta | transferencia


@dataclass
class DebitStatement:
    statement_date: str | None
    billing_cycle: str
    account_number: str | None
    saldo_disponible: int | None
    transactions: list[DebitTransaction]
    bank_id: str = "falabella"
    parser_id: str | None = None
    account_type: StatementAccountType = "debit_checking"
    skipped_foreign_currency_rows: int = 0


AnyParsedStatement = ParsedStatement | DebitStatement


def is_pdf_password_error(exc: Exception) -> bool:
    """Return True if an exception from pdfplumber/pdfminer indicates an encrypted PDF."""
    msg = str(exc).lower()
    cls_name = type(exc).__name__.lower()
    return "password" in msg or "encrypted" in msg or "password" in cls_name


def extract_pdf_lines(
    file_bytes: bytes | BinaryIO,
    password: str | None = None,
) -> tuple[list[str], str]:
    """Extract all text lines and page-0 text from a PDF, normalizing password errors."""
    stream = io.BytesIO(file_bytes) if isinstance(file_bytes, (bytes, bytearray)) else file_bytes
    all_lines: list[str] = []
    first_page_text = ""

    try:
        with pdfplumber.open(stream, password=password or "") as pdf:
            for idx, page in enumerate(pdf.pages):
                txt = page.extract_text(layout=False) or ""
                if idx == 0:
                    first_page_text = txt
                all_lines.extend(txt.splitlines())
    except Exception as exc:
        if is_pdf_password_error(exc):
            raise PasswordProtectedPDFError(str(exc)) from exc
        raise

    return all_lines, first_page_text


class BaseStatementParser(ABC):
    """Abstract base class for bank statement parser plugins."""

    parser_id: str
    bank_id: str
    bank_name: str
    account_type: StatementAccountType
    supported_formats: tuple[FileFormat, ...] = ("pdf",)
    priority: int = 100

    @abstractmethod
    def can_parse(self, ctx: StatementContext) -> float:
        """Return confidence score in [0.0, 1.0]; 0.0 means unsupported."""

    @abstractmethod
    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> AnyParsedStatement:
        """Parse statement bytes into a normalized ParsedStatement or DebitStatement."""

    def describe(self) -> dict[str, Any]:
        """Return serializable metadata describing this parser plugin."""
        return {
            "parser_id": self.parser_id,
            "bank_id": self.bank_id,
            "bank_name": self.bank_name,
            "account_type": self.account_type,
            "supported_formats": list(self.supported_formats),
            "priority": self.priority,
        }
