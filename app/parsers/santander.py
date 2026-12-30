from __future__ import annotations

from typing import BinaryIO

from app.parsers.base import (
    BaseStatementParser,
    DebitStatement,
    ParsedStatement,
    StatementContext,
    extract_pdf_lines,
)
from app.parsers.common import (
    build_credit_transactions,
    build_debit_transactions,
    parse_credit_csv_rows,
    parse_credit_pdf_lines,
    parse_debit_csv_rows,
    parse_debit_pdf_lines,
    score_bank_statement,
)

_BRAND_MARKERS = (
    "BANCO SANTANDER",
    "SANTANDER CHILE",
    "SANTANDER.CL",
    "CUENTA LIFE",
    "WORLDMEMBER",
)
_FILENAME_HINTS = ("santander", "cuentalife", "worldmember")
_CREDIT_MARKERS = (
    "TARJETA DE CREDITO",
    "ESTADO DE CUENTA",
    "CUOTA",
    "MONTO CUOTA",
    "VALOR CUOTA",
    "MONTO FACTURADO",
    "FACTURACION",
    "VENCIMIENTO",
    "COMPRAS EN CUOTAS",
    "WORLDMEMBER",
)
_DEBIT_MARKERS = (
    "CUENTA CORRIENTE",
    "CUENTA LIFE",
    "CUENTA VISTA",
    "CARTOLA",
    "CARGO",
    "ABONO",
)


def parse_santander_credit_lines(
    lines: list[str],
    metadata_text: str | None = None,
) -> ParsedStatement:
    """Parse extracted PDF lines from a Banco Santander credit card statement."""
    return parse_credit_pdf_lines(
        lines,
        bank_id="santander",
        parser_id="santander_credit",
        metadata_text=metadata_text,
        extra_noise_prefixes=("santander.cl",),
    )


def parse_santander_credit_csv(file_bytes: bytes | BinaryIO) -> ParsedStatement:
    """Parse a Banco Santander credit card CSV export."""
    _, statement_date, next_due_date, card_last4, billing_cycle, raw_rows, skipped_usd_rows = parse_credit_csv_rows(
        file_bytes,
        required_header_groups=(
            ("fecha", "fecha compra", "fecha transaccion"),
            ("descripcion", "glosa", "comercio", "detalle"),
            ("monto facturado", "monto cuota", "valor cuota", "monto"),
        ),
        return_skipped=True,
    )
    transactions = build_credit_transactions(raw_rows, billing_cycle=billing_cycle)
    return ParsedStatement(
        statement_date=statement_date,
        next_billing_date=None,
        next_due_date=next_due_date,
        billing_cycle=billing_cycle,
        card_last4=card_last4,
        transactions=transactions,
        bank_id="santander",
        parser_id="santander_credit",
        account_type="credit_cmr",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


def parse_santander_debit_lines(
    lines: list[str],
    metadata_text: str | None = None,
) -> DebitStatement:
    """Parse extracted PDF lines from a Banco Santander checking/Cuenta Life statement."""
    return parse_debit_pdf_lines(
        lines,
        bank_id="santander",
        parser_id="santander_debit",
        metadata_text=metadata_text,
        extra_noise_prefixes=("santander.cl",),
    )


def parse_santander_debit_csv(file_bytes: bytes | BinaryIO) -> DebitStatement:
    """Parse a Banco Santander checking/Cuenta Life CSV export (dual or signed layout)."""
    statement_date, account_number, saldo_disponible, raw_rows, skipped_usd_rows = parse_debit_csv_rows(
        file_bytes,
        required_header_groups=(
            ("fecha", "fecha transaccion", "fecha movimiento"),
            ("descripcion", "glosa", "detalle"),
            ("cargo", "cargos", "monto", "importe"),
        ),
        return_skipped=True,
    )
    transactions, billing_cycle = build_debit_transactions(raw_rows)
    return DebitStatement(
        statement_date=statement_date,
        billing_cycle=billing_cycle,
        account_number=account_number,
        saldo_disponible=saldo_disponible,
        transactions=transactions,
        bank_id="santander",
        parser_id="santander_debit",
        account_type="debit_checking",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


class SantanderCreditParser(BaseStatementParser):
    """Statement parser plugin for Banco Santander credit card PDFs and CSVs."""

    parser_id = "santander_credit"
    bank_id = "santander"
    bank_name = "Banco Santander"
    account_type = "credit_cmr"
    supported_formats = ("pdf", "csv")
    priority = 20

    def can_parse(self, ctx: StatementContext) -> float:
        return score_bank_statement(
            ctx,
            bank_id=self.bank_id,
            account_type=self.account_type,
            supported_formats=self.supported_formats,
            brand_markers=_BRAND_MARKERS,
            filename_hints=_FILENAME_HINTS,
            credit_markers=_CREDIT_MARKERS,
            debit_markers=_DEBIT_MARKERS,
        )

    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> ParsedStatement:
        if filename and filename.lower().strip().endswith(".csv"):
            return parse_santander_credit_csv(file_bytes)
        all_lines, first_text = extract_pdf_lines(file_bytes, password=password)
        return parse_santander_credit_lines(all_lines, metadata_text=first_text)


class SantanderDebitParser(BaseStatementParser):
    """Statement parser plugin for Banco Santander checking/Cuenta Life PDFs and CSVs."""

    parser_id = "santander_debit"
    bank_id = "santander"
    bank_name = "Banco Santander"
    account_type = "debit_checking"
    supported_formats = ("pdf", "csv")
    priority = 20

    def can_parse(self, ctx: StatementContext) -> float:
        return score_bank_statement(
            ctx,
            bank_id=self.bank_id,
            account_type=self.account_type,
            supported_formats=self.supported_formats,
            brand_markers=_BRAND_MARKERS,
            filename_hints=_FILENAME_HINTS,
            credit_markers=_CREDIT_MARKERS,
            debit_markers=_DEBIT_MARKERS,
        )

    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> DebitStatement:
        if filename and filename.lower().strip().endswith(".csv"):
            return parse_santander_debit_csv(file_bytes)
        all_lines, first_text = extract_pdf_lines(file_bytes, password=password)
        return parse_santander_debit_lines(all_lines, metadata_text=first_text)
