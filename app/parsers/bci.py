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
    "BANCO BCI",
    "BANCO DE CREDITO E INVERSIONES",
    "BANCO DE CRÉDITO E INVERSIONES",
    "BCI.CL",
    "BCIPLUS",
)
_FILENAME_HINTS = ("bci", "bci_tc", "bci_cc")
_CREDIT_MARKERS = (
    "TARJETA DE CREDITO",
    "ESTADO DE CUENTA",
    "CUOTA",
    "VALOR CUOTA",
    "FACTURACION",
    "VENCIMIENTO",
    "OPENSKY",
)
_DEBIT_MARKERS = (
    "CUENTA CORRIENTE",
    "CUENTA VISTA",
    "CARTOLA",
    "CARGOS",
    "ABONOS",
    "CARGO",
    "ABONO",
)


def parse_bci_credit_lines(
    lines: list[str],
    metadata_text: str | None = None,
) -> ParsedStatement:
    """Parse extracted PDF lines from a Banco BCI credit card statement."""
    return parse_credit_pdf_lines(
        lines,
        bank_id="bci",
        parser_id="bci_credit",
        metadata_text=metadata_text,
        extra_noise_prefixes=("bci.cl",),
    )


def parse_bci_credit_csv(file_bytes: bytes | BinaryIO) -> ParsedStatement:
    """Parse a Banco BCI credit card CSV export."""
    _, statement_date, next_due_date, card_last4, billing_cycle, raw_rows, skipped_usd_rows = parse_credit_csv_rows(
        file_bytes,
        required_header_groups=(
            ("fecha", "fecha transaccion", "fecha compra"),
            ("descripcion", "glosa", "comercio", "detalle"),
            ("valor cuota", "monto cuota", "monto facturado", "monto"),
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
        bank_id="bci",
        parser_id="bci_credit",
        account_type="credit_cmr",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


def parse_bci_debit_lines(
    lines: list[str],
    metadata_text: str | None = None,
) -> DebitStatement:
    """Parse extracted PDF lines from a Banco BCI checking/Cuenta Vista statement."""
    return parse_debit_pdf_lines(
        lines,
        bank_id="bci",
        parser_id="bci_debit",
        metadata_text=metadata_text,
        extra_noise_prefixes=("bci.cl",),
    )


def parse_bci_debit_csv(file_bytes: bytes | BinaryIO) -> DebitStatement:
    """Parse a Banco BCI checking/Cuenta Vista CSV export."""
    statement_date, account_number, saldo_disponible, raw_rows, skipped_usd_rows = parse_debit_csv_rows(
        file_bytes,
        required_header_groups=(
            ("fecha", "fecha transaccion", "fecha movimiento"),
            ("descripcion", "glosa", "detalle"),
            ("cargos", "cargo", "monto"),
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
        bank_id="bci",
        parser_id="bci_debit",
        account_type="debit_checking",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


class BCICreditParser(BaseStatementParser):
    """Statement parser plugin for Banco BCI credit card PDFs and CSVs."""

    parser_id = "bci_credit"
    bank_id = "bci"
    bank_name = "Banco BCI"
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
            return parse_bci_credit_csv(file_bytes)
        all_lines, first_text = extract_pdf_lines(file_bytes, password=password)
        return parse_bci_credit_lines(all_lines, metadata_text=first_text)


class BCIDebitParser(BaseStatementParser):
    """Statement parser plugin for Banco BCI checking/Cuenta Vista PDFs and CSVs."""

    parser_id = "bci_debit"
    bank_id = "bci"
    bank_name = "Banco BCI"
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
            return parse_bci_debit_csv(file_bytes)
        all_lines, first_text = extract_pdf_lines(file_bytes, password=password)
        return parse_bci_debit_lines(all_lines, metadata_text=first_text)
