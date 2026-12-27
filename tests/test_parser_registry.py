from __future__ import annotations

from typing import BinaryIO
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.parsers import (
    BaseStatementParser,
    DebitStatement,
    DebitTransaction,
    ParsedStatement,
    ParsedTransaction,
    ParserRegistry,
    PasswordProtectedPDFError,
    StatementContext,
    UnsupportedStatementError,
    create_default_registry,
    default_registry,
)
from app.parsers.falabella_cmr import FalabellaCMRParser, parse_falabella_lines
from app.parsers.falabella_debit import FalabellaDebitParser, parse_falabella_debit_lines


class _DummyCreditPDFParser(BaseStatementParser):
    parser_id = "dummy_bank_credit"
    bank_id = "dummy_bank"
    bank_name = "Dummy Bank"
    account_type = "credit_cmr"
    supported_formats = ("pdf",)
    priority = 50

    def __init__(self, score: float = 0.9, *, priority: int = 50, parser_id: str | None = None):
        self._score = score
        self.priority = priority
        if parser_id is not None:
            self.parser_id = parser_id

    def can_parse(self, ctx: StatementContext) -> float:
        if ctx.file_format != "pdf":
            return 0.0
        if "DUMMY BANK" in ctx.text_preview.upper():
            return self._score
        return 0.0

    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> ParsedStatement:
        return ParsedStatement(
            statement_date="2026-03-01",
            next_billing_date="2026-04-01",
            next_due_date="2026-04-15",
            billing_cycle="2026-04",
            card_last4="9999",
            transactions=[
                ParsedTransaction(
                    purchase_date="2026-03-10",
                    purchase_month="2026-03",
                    billing_cycle="2026-04",
                    description_raw="COMPRA DUMMY STORE",
                    description_clean="Dummy Store",
                    titular_adicional="Titular",
                    monto=15990,
                    cuotas_pendientes=0,
                    valor_cuota=15990,
                    occurrence_index=1,
                    dedup_key="dummy-key-1",
                )
            ],
            bank_id=self.bank_id,
            parser_id=self.parser_id,
            account_type="credit_cmr",
        )


class _DummyCSVParser(BaseStatementParser):
    parser_id = "dummy_bank_csv"
    bank_id = "dummy_bank"
    bank_name = "Dummy Bank"
    account_type = "debit_checking"
    supported_formats = ("csv",)
    priority = 20

    def can_parse(self, ctx: StatementContext) -> float:
        if ctx.file_format != "csv":
            return 0.0
        if "FECHA;DESCRIPCIÓN;CARGO" in ctx.text_preview.upper() or "FECHA;DESCRIPCION;CARGO" in ctx.text_preview.upper():
            return 0.92
        return 0.0

    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> DebitStatement:
        return DebitStatement(
            statement_date="2026-03-15",
            billing_cycle="2026-03",
            account_number="12345678",
            saldo_disponible=250000,
            transactions=[
                DebitTransaction(
                    dedup_key="dummy-csv-1",
                    occurrence_index=1,
                    purchase_date="2026-03-15",
                    purchase_month="2026-03",
                    billing_cycle="2026-03",
                    description_raw="COMPRA SUPERMERCADO",
                    description_clean="Supermercado",
                    monto=12000,
                    saldo=250000,
                    is_income=0,
                    tx_type="gasto",
                )
            ],
            bank_id=self.bank_id,
            parser_id=self.parser_id,
            account_type="debit_checking",
        )


def test_default_registry_has_all_builtin_parsers():
    parsers = default_registry.list_parsers()
    ids = {p.parser_id for p in parsers}
    assert ids == {
        "falabella_cmr_credit",
        "falabella_debit_checking",
        "banco_chile_credit",
        "banco_chile_debit",
        "santander_credit",
        "santander_debit",
        "bci_credit",
        "bci_debit",
    }

    cmr = default_registry.get("falabella_cmr_credit")
    deb = default_registry.get("falabella_debit_checking")
    assert cmr.bank_id == "falabella"
    assert cmr.account_type == "credit_cmr"
    assert deb.bank_id == "falabella"
    assert deb.account_type == "debit_checking"


def test_registry_register_replace_unregister_and_filters():
    reg = ParserRegistry()
    p1 = _DummyCreditPDFParser(priority=30)
    p2 = _DummyCSVParser()
    reg.register(p1)
    reg.register(p2)

    with pytest.raises(ValueError):
        reg.register(p1)

    p1_replacement = _DummyCreditPDFParser(score=0.95, priority=5)
    reg.register(p1_replacement, replace=True)
    assert reg.get("dummy_bank_credit") is p1_replacement

    assert [p.parser_id for p in reg.list_parsers()] == ["dummy_bank_credit", "dummy_bank_csv"]
    assert [p.parser_id for p in reg.list_parsers(file_format="csv")] == ["dummy_bank_csv"]
    assert [p.parser_id for p in reg.list_parsers(account_type="credit_cmr")] == ["dummy_bank_credit"]
    assert [p.parser_id for p in reg.list_parsers(bank_id="dummy_bank")] == [
        "dummy_bank_credit",
        "dummy_bank_csv",
    ]

    reg.unregister("dummy_bank_credit")
    with pytest.raises(KeyError):
        reg.get("dummy_bank_credit")


def test_detection_falabella_cmr_vs_debit_and_unsupported():
    reg = create_default_registry()

    cmr_ctx = StatementContext(
        filename="cmr.pdf",
        content=b"%PDF-1.4",
        file_format="pdf",
        first_page_text=(
            "Banco Falabella\nTarjeta CMR\nDetalle de Movimientos\n"
            "Próxima Facturación 25/04/2026\nTitular/Adicional\nCuotas Pendientes\nValor Cuota"
        ),
        text_preview=(
            "Banco Falabella\nTarjeta CMR\nDetalle de Movimientos\n"
            "Próxima Facturación 25/04/2026\nTitular/Adicional\nCuotas Pendientes\nValor Cuota"
        ),
    )
    assert reg.detect(b"%PDF-1.4", ctx=cmr_ctx).parser_id == "falabella_cmr_credit"

    debit_ctx = StatementContext(
        filename="debit.pdf",
        content=b"%PDF-1.4",
        file_format="pdf",
        first_page_text=(
            "Banco Falabella\nCartola de Movimientos\nCuenta Corriente\n"
            "FECHA DESCRIPCIÓN CARGO ABONO SALDO"
        ),
        text_preview=(
            "Banco Falabella\nCartola de Movimientos\nCuenta Corriente\n"
            "FECHA DESCRIPCIÓN CARGO ABONO SALDO"
        ),
    )
    assert reg.detect(b"%PDF-1.4", ctx=debit_ctx).parser_id == "falabella_debit_checking"

    unknown_ctx = StatementContext(
        filename="unknown.pdf",
        content=b"%PDF-1.4",
        file_format="pdf",
        first_page_text="Estado de cuenta genérico sin banco conocido",
        text_preview="Estado de cuenta genérico sin banco conocido",
    )
    with pytest.raises(UnsupportedStatementError):
        reg.detect(b"%PDF-1.4", ctx=unknown_ctx)


def test_detection_priority_tie_break_and_confidence_override():
    reg = ParserRegistry()
    low_prio = _DummyCreditPDFParser(score=0.80, priority=20, parser_id="dummy_low_prio")
    high_prio = _DummyCreditPDFParser(score=0.80, priority=5, parser_id="dummy_high_prio")
    reg.register(low_prio)
    reg.register(high_prio)

    ctx = StatementContext(
        filename="d.pdf",
        content=b"%PDF-1.4",
        file_format="pdf",
        first_page_text="DUMMY BANK",
        text_preview="DUMMY BANK",
    )
    # Equal score -> lower priority number wins
    assert reg.detect(b"%PDF-1.4", ctx=ctx).parser_id == "dummy_high_prio"

    # Higher confidence beats better priority
    higher_conf = _DummyCreditPDFParser(score=0.95, priority=99, parser_id="dummy_high_conf")
    reg.register(higher_conf)
    assert reg.detect(b"%PDF-1.4", ctx=ctx).parser_id == "dummy_high_conf"

    # Explicit parser_id override
    assert reg.detect(b"%PDF-1.4", ctx=ctx, parser_id="dummy_low_prio").parser_id == "dummy_low_prio"


def test_csv_context_utf8_and_latin1_fallback():
    reg = ParserRegistry()
    reg.register(_DummyCSVParser())

    utf8_csv = "Fecha;Descripción;Cargo;Abono;Saldo\n15/03/2026;Café;3500;-;100000\n".encode("utf-8")
    ctx_utf8 = reg.build_context(utf8_csv, filename="movimientos.csv")
    assert ctx_utf8.file_format == "csv"
    assert "Descripción" in ctx_utf8.text_preview
    assert reg.detect(utf8_csv, filename="movimientos.csv", ctx=ctx_utf8).parser_id == "dummy_bank_csv"

    latin1_csv = "Fecha;Descripción;Cargo;Abono;Saldo\n15/03/2026;Café;3500;-;100000\n".encode("latin-1")
    ctx_latin1 = reg.build_context(latin1_csv, filename="movimientos.csv")
    assert ctx_latin1.file_format == "csv"
    assert "Descripción" in ctx_latin1.text_preview
    assert reg.detect(latin1_csv, filename="movimientos.csv", ctx=ctx_latin1).parser_id == "dummy_bank_csv"


def test_falabella_line_parsers_and_legacy_shims_identity():
    import app.pdf_parser as legacy_pdf
    import app.debit_parser as legacy_debit

    assert legacy_pdf.ParsedTransaction is ParsedTransaction
    assert legacy_pdf.ParsedStatement is ParsedStatement
    assert legacy_pdf.parse_falabella_lines is parse_falabella_lines

    assert legacy_debit.DebitTransaction is DebitTransaction
    assert legacy_debit.DebitStatement is DebitStatement
    assert legacy_debit.parse_falabella_debit_lines is parse_falabella_debit_lines

    cmr_stmt = parse_falabella_lines(
        [
            "15 de marzo de 2026",
            "Próxima Facturación 25/03/2026",
            "Número de tarjeta XXXX 1234",
            "FECHA DESCRIPCIÓN",
            "10/03/2026 COMPRA SUPERMERCADO Titular $10.000 0 $10.000",
        ]
    )
    assert cmr_stmt.bank_id == "falabella"
    assert cmr_stmt.parser_id == "falabella_cmr_credit"
    assert cmr_stmt.account_type == "credit_cmr"
    assert len(cmr_stmt.transactions) == 1

    deb_stmt = parse_falabella_debit_lines(
        [
            "15 de marzo de 2026",
            "Saldo Disponible $150.000",
            "FECHA DESCRIPCIÓN CARGO ABONO SALDO",
            "10/03/2026 COMPRA FARMACIA $5.000 - $150.000",
        ]
    )
    assert deb_stmt.bank_id == "falabella"
    assert deb_stmt.parser_id == "falabella_debit_checking"
    assert deb_stmt.account_type == "debit_checking"
    assert len(deb_stmt.transactions) == 1


def test_api_parsers_endpoint_and_upload_integration(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "registry.db"))

    with TestClient(app) as client:
        # 1. GET /api/parsers lists registered Falabella parsers
        r = client.get("/api/parsers")
        assert r.status_code == 200
        parsers = r.json()
        ids = {p["parser_id"] for p in parsers}
        assert {"falabella_cmr_credit", "falabella_debit_checking"}.issubset(ids)

        # 2. Unknown parser_id -> 400
        r_unk = client.post(
            "/api/uploads/pdf",
            files={"file": ("test.pdf", b"%PDF-1.4", "application/pdf")},
            data={"parser_id": "nonexistent_parser"},
        )
        assert r_unk.status_code == 400

        # 3. Password-protected PDF -> 400
        with patch.object(
            default_registry,
            "build_context",
            side_effect=PasswordProtectedPDFError("PDF is encrypted"),
        ):
            r_pwd = client.post(
                "/api/uploads/pdf",
                files={"file": ("locked.pdf", b"%PDF-1.4", "application/pdf")},
            )
        assert r_pwd.status_code == 400
        assert "contraseña" in r_pwd.json()["detail"].lower()

        # 4. Valid readable PDF with unrecognized bank -> 422
        unrecognized_ctx = StatementContext(
            filename="other.pdf",
            content=b"%PDF-1.4",
            file_format="pdf",
            first_page_text="Some Unknown Bank Statement",
            text_preview="Some Unknown Bank Statement",
            pdf_read_error=None,
        )
        with patch.object(default_registry, "build_context", return_value=unrecognized_ctx):
            r_422 = client.post(
                "/api/uploads/pdf",
                files={"file": ("other.pdf", b"%PDF-1.4", "application/pdf")},
            )
        assert r_422.status_code == 422

        # 5. Custom temporarily registered parser works end-to-end via POST /api/uploads/pdf
        custom = _DummyCreditPDFParser()
        default_registry.register(custom)
        try:
            dummy_ctx = StatementContext(
                filename="dummy.pdf",
                content=b"%PDF-1.4",
                file_format="pdf",
                first_page_text="DUMMY BANK STATEMENT",
                text_preview="DUMMY BANK STATEMENT",
                pdf_read_error=None,
            )
            with patch.object(default_registry, "build_context", return_value=dummy_ctx):
                r_ok = client.post(
                    "/api/uploads/pdf",
                    files={"file": ("dummy.pdf", b"%PDF-1.4", "application/pdf")},
                )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["parser_id"] == "dummy_bank_credit"
            assert body["bank_id"] == "dummy_bank"
            assert body["inserted_rows"] == 1
        finally:
            default_registry.unregister("dummy_bank_credit")
