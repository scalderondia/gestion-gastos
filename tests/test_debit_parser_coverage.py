from __future__ import annotations

import io
from datetime import date

import pytest

from app import debit_parser as dp_shim
from app.parsers.base import ParserError, StatementContext
from app.parsers.common import (
    build_debit_transactions,
    classify_debit_tx_type,
    decode_csv_text,
    detect_csv_delimiter,
    extract_account_number,
    extract_csv_table,
    extract_labeled_date,
    extract_saldo_disponible,
    parse_chilean_date,
    parse_clp_amount,
    parse_debit_csv_rows,
    parse_debit_pdf_lines,
    score_bank_statement,
)
from app.parsers.falabella_debit import (
    FalabellaDebitParser,
    _guess_tx_type,
    _is_noise,
    parse_falabella_debit_lines,
    parse_falabella_debit_pdf,
)


def test_debit_parser_shim_exports():
    assert dp_shim.parse_falabella_debit_pdf is parse_falabella_debit_pdf
    assert dp_shim.parse_falabella_debit_lines is parse_falabella_debit_lines
    assert dp_shim._guess_tx_type is _guess_tx_type
    assert dp_shim._is_noise is _is_noise
    assert callable(dp_shim.make_debit_dedup_key)


def test_falabella_debit_noise_and_guess_tx_type():
    assert _is_noise("") is True
    assert _is_noise("   ") is True
    assert _is_noise("Cartola de Movimientos") is True
    assert _is_noise("Saldo Disponible $100.000") is True
    assert _is_noise("20/03/2026 COMPRA SUPERMERCADO") is False

    # is_income == 1
    assert _guess_tx_type("REMUNERACION EMPRESA", 1) == "ingreso"
    assert _guess_tx_type("ABONO SUELDO", 1) == "ingreso"
    assert _guess_tx_type("SALARIO MENSUAL", 1) == "ingreso"
    assert _guess_tx_type("SUBSIDIO ESTATAL", 1) == "ingreso"
    assert _guess_tx_type("DEVOLUCION COMPRA", 1) == "ingreso"

    # is_income == 0
    assert _guess_tx_type("PAGO TARJETA CMR FALABELLA", 0) == "pago_tarjeta"
    assert _guess_tx_type("TRANSF. PARA JUAN", 0) == "transferencia"
    assert _guess_tx_type("TRANSFERENCIA PARA MARIA", 0) == "transferencia"
    assert _guess_tx_type("COMPRA JUMBO", 0) == "gasto"


def test_parse_falabella_debit_lines_full_and_edge_cases():
    lines = [
        "BANCO FALABELLA",
        "Estado de Cuenta Corriente",
        "Cuenta N° 123 456789 0",
        "Emitido el 31 de marzo de 2026",
        "Saldo Disponible $ 500.000",
        "Pre-header line ignored",
        "FECHA DESCRIPCION CARGO ABONO SALDO",
        "",
        "Saldo Inicial $400.000",
        "10/03/2026 REMUNERACION ACME - $200.000 $600.000",
        "12/03/2026 COMPRA EN",
        "SUPERMERCADO JUMBO $50.000 - $550.000",
        "12/03/2026 CAFE $3.500 - $546.500",
        "12/03/2026 CAFE $3.500 - $543.000",
        "15/03/2026 PAGO TARJETA CMR -$20.000 - -$10.000",
    ]
    stmt = parse_falabella_debit_lines(lines, first_text="\n".join(lines[:6]))
    assert stmt.account_number == "1234567890"
    assert stmt.statement_date == "2026-03-31"
    assert stmt.billing_cycle == "2026-03"
    assert stmt.saldo_disponible == 500000
    assert len(stmt.transactions) == 5

    # First row: income
    t0 = stmt.transactions[0]
    assert t0.is_income == 1
    assert t0.tx_type == "ingreso"
    assert t0.monto == 200000

    # Second row: multi-line wrapped description
    t1 = stmt.transactions[1]
    assert "SUPERMERCADO JUMBO" in t1.description_raw
    assert t1.monto == 50000

    # Third & fourth: same-day duplicate occurrence_index
    assert stmt.transactions[2].occurrence_index == 1
    assert stmt.transactions[3].occurrence_index == 2
    assert stmt.transactions[2].dedup_key != stmt.transactions[3].dedup_key

    # Fifth: pago_tarjeta with negative cargo normalized to abs
    assert stmt.transactions[4].tx_type == "pago_tarjeta"
    assert stmt.transactions[4].monto == 20000

    # Empty lines / fallback saldo_disponible & billing_cycle
    empty_stmt = parse_falabella_debit_lines(["BANCO FALABELLA", "Emitido el 10 de mesfalso de 2026"])
    assert empty_stmt.transactions == []
    assert empty_stmt.saldo_disponible is None
    assert len(empty_stmt.billing_cycle) == 7

    # Fallback saldo_disponible from first row when header lacks Saldo Disponible
    no_header_saldo = parse_falabella_debit_lines([
        "FECHA DESCRIPCION CARGO ABONO SALDO",
        "10/03/2026 COMPRA TIENDA $10.000 - $90.000",
    ])
    assert no_header_saldo.saldo_disponible == 90000


def test_falabella_debit_parser_can_parse_and_parse(monkeypatch):
    parser = FalabellaDebitParser()

    assert parser.can_parse(StatementContext(filename="x.csv", content=b"", file_format="csv", text_preview="BANCO FALABELLA")) == 0.0
    assert parser.can_parse(StatementContext(filename="x.pdf", content=b"", file_format="pdf", text_preview="")) == 0.0
    assert parser.can_parse(StatementContext(filename="x.pdf", content=b"", file_format="pdf", text_preview="BANCO DE CHILE CARGO ABONO SALDO")) == 0.0
    assert parser.can_parse(StatementContext(filename="x.pdf", content=b"", file_format="pdf", text_preview="CUENTA CORRIENTE CARGO ABONO SALDO")) == 0.85
    assert parser.can_parse(StatementContext(filename="x.pdf", content=b"", file_format="pdf", text_preview="MOVIMIENTOS CARGO ABONO SALDO")) == 0.70
    assert parser.can_parse(StatementContext(filename="x.pdf", content=b"", file_format="pdf", text_preview="CARGO ABONO SALDO CUOTAS PENDIENTES")) == 0.0

    captured = {}

    def fake_extract(file_bytes, password=None):
        captured["password"] = password
        return (["FECHA DESCRIPCION CARGO ABONO SALDO", "10/03/2026 COMPRA $5.000 - $45.000"], "first")

    monkeypatch.setattr("app.parsers.falabella_debit.extract_pdf_lines", fake_extract)
    stmt = parse_falabella_debit_pdf(b"%PDF-1.4...", password="secret")
    assert captured["password"] == "secret"
    assert len(stmt.transactions) == 1
    assert stmt.transactions[0].monto == 5000


def test_common_debit_helpers_and_edge_cases():
    # extract_account_number
    assert extract_account_number("Cuenta RUT: 12345678-9") == "12345678-9"
    assert extract_account_number("N° de Cuenta 00 987 65432 10") == "009876543210"
    assert extract_account_number("Cuenta Corriente 12345678-") == "12345678"
    assert extract_account_number("Sin cuenta") is None

    # extract_saldo_disponible
    assert extract_saldo_disponible("Saldo Contable: -$50.000") == -50000
    assert extract_saldo_disponible("Saldo Disponible: ($12.345)") == -12345
    assert extract_saldo_disponible("Saldo Disponible: 50.000-") == -50000
    assert extract_saldo_disponible("Sin saldo") is None

    # classify_debit_tx_type
    for kw in ("PAGO CMR", "PAGO VISA", "PAGO MASTERCARD", "PAGO TC", "PAC TARJETA", "PAGO LÍNEA"):
        assert classify_debit_tx_type(kw, 0) == "pago_tarjeta"
    for kw in ("TRANSF. A JUAN", "TRANSF A PEDRO", "TRANSFERENCIA", "TEF PARA ANA", "TRASPASO", "GIRO A"):
        assert classify_debit_tx_type(kw, 0) == "transferencia"
    assert classify_debit_tx_type("PAGO TARJETA", 1) == "ingreso"

    # build_debit_transactions
    empty_txs, empty_cycle = build_debit_transactions([])
    assert empty_txs == []
    assert len(empty_cycle) == 7

    txs, cycle = build_debit_transactions([
        ("2026-03-01", "CAFE", -3500, 0, None),
        ("2026-03-01", "CAFE", 3500, 0, None),
        ("2026-04-02", "SUELDO", 500000, 1, 500000),
        ("2026-04-03", "SUPERMERCADO", 10000, 0, 490000),
        ("2026-04-04", "FARMACIA", 8000, 0, 482000),
    ])
    assert cycle == "2026-04"
    assert txs[0].monto == 3500 and txs[0].saldo is None
    assert txs[0].occurrence_index == 1 and txs[1].occurrence_index == 2


def test_parse_debit_csv_rows_and_pdf_lines_edge_cases():
    csv_text = (
        "Fecha Cartola;15/03/2026\n"
        "Fecha Transaccion;Movimiento;Cheques;Depositos;Saldo Contable\n"
        "10/03;SALDO INICIAL;0;0;100000\n"
        "11/03;COMPRA PANADERIA;5000;0;95000\n"
        "12/03;ABONO SUELDO;0;200000;295000\n"
        "13/03;FILA CERO;0;0;295000\n"
        "99/99;FECHA INVALIDA;1000;0;294000\n"
        "14/03;SALDO FINAL;0;0;295000\n"
    )
    stmt_date, acct_num, saldo_disp, rows = parse_debit_csv_rows(
        io.BytesIO(csv_text.encode("utf-8")),
        required_header_groups=(("fecha",), ("movimiento",)),
    )
    assert stmt_date == "2026-03-15"
    assert acct_num is None
    assert saldo_disp == 295000
    assert len(rows) == 2
    assert rows[0][0] == "2026-03-11" and rows[0][2] == 5000 and rows[0][3] == 0
    assert rows[1][0] == "2026-03-12" and rows[1][2] == 200000 and rows[1][3] == 1

    # Single-column monto CSV without saldo column
    csv_single = "Fecha;Detalle;Importe\n10/03/2026;COMPRA;-12.000\n11/03/2026;CERO;0\n"
    _, _, saldo_s, rows_s = parse_debit_csv_rows(
        csv_single.encode("utf-8"),
        required_header_groups=(("fecha",), ("detalle",), ("importe",)),
    )
    assert len(rows_s) == 1
    assert rows_s[0][2] == 12000 and rows_s[0][4] is None
    assert saldo_s is None

    # parse_debit_pdf_lines with signed format, wrapped lines, extra_noise_prefixes
    pdf_lines = [
        "Emitido el 20 de marzo de 2026",
        "Cuenta Corriente 99887766",
        "Pre-table line",
        "FECHA DETALLE MONTO SALDO",
        "RUIDO PERSONALIZADO 123",
        "10/03 COMPRA EN",
        "LOCAL COMERCIAL -$15.000 $85.000",
        "31/02 FECHA MALA -$1.000 $84.000",
        "11/03 MONTO CERO $0 $85.000",
    ]
    stmt = parse_debit_pdf_lines(
        pdf_lines,
        bank_id="bci",
        parser_id="bci_debit",
        metadata_text="\n".join(pdf_lines[:3]),
        extra_noise_prefixes=("ruido personalizado",),
    )
    assert stmt.account_number == "99887766"
    assert stmt.saldo_disponible == 85000
    assert len(stmt.transactions) == 1
    assert stmt.transactions[0].purchase_date == "2026-03-10"
    assert "LOCAL COMERCIAL" in stmt.transactions[0].description_raw


def test_score_bank_statement_debit_and_shared_primitives():
    # score_bank_statement debit branches
    score_kw = dict(
        bank_id="bci",
        account_type="debit_checking",
        supported_formats=("pdf",),
        brand_markers=("BCI", "BANCO DE CREDITO E INVERSIONES"),
        filename_hints=("cartola_bci",),
        credit_markers=("TARJETA DE CREDITO", "VALOR CUOTA"),
        debit_markers=("CARGO", "ABONO", "SALDO"),
    )
    assert score_bank_statement(StatementContext(filename="a.pdf", content=b"", file_format="pdf", text_preview=""), **score_kw) == 0.0
    assert score_bank_statement(StatementContext(filename="a.pdf", content=b"", file_format="pdf", text_preview="BANCO SANTANDER FECHA SALDO"), **score_kw) == 0.0
    assert score_bank_statement(StatementContext(filename="a.pdf", content=b"", file_format="pdf", text_preview="BCI TARJETA DE CREDITO VALOR CUOTA"), **score_kw) == 0.0
    assert score_bank_statement(
        StatementContext(filename="a.pdf", content=b"", file_format="pdf", text_preview="BCI FECHA SALDO"),
        **{**score_kw, "debit_markers": ("CARGO", "ABONO")},
    ) == 0.85
    assert score_bank_statement(StatementContext(filename="cartola_bci.pdf", content=b"", file_format="pdf", text_preview="CARGO ABONO SALDO"), **score_kw) == 0.75

    # parse_chilean_date invalid calendar & missing reference_date
    assert parse_chilean_date(None) is None
    assert parse_chilean_date("   ") is None
    assert parse_chilean_date("31/02/2026") is None
    assert parse_chilean_date("2026-13-01") is None
    assert parse_chilean_date("31 de febrero de 2026") is None
    assert parse_chilean_date("15/03", reference_date="2025-03-20") == "2025-03-15"
    assert parse_chilean_date("15/03", reference_date="2026-03-20") == "2026-03-15"

    # parse_clp_amount edge cases
    assert parse_clp_amount("N/A") is None
    assert parse_clp_amount("$-") is None
    assert parse_clp_amount("abc") is None
    assert parse_clp_amount("+$15.000") == 15000
    assert parse_clp_amount("CLP 15.000") == 15000
    assert parse_clp_amount("- $15.000") == -15000

    # decode_csv_text, detect_csv_delimiter, extract_csv_table, extract_labeled_date
    assert decode_csv_text("café".encode("cp1252")) == "café"
    assert isinstance(decode_csv_text(b"\x81\x8d\x8f"), str)
    assert detect_csv_delimiter(["a\tb\tc"]) == "\t"
    assert detect_csv_delimiter(["sin delimitador"]) == ";"
    with pytest.raises(ParserError):
        extract_csv_table("col1;col2\n1;2", required_header_groups=[("noexiste",)])
    assert extract_labeled_date("Fecha: no es fecha", ("fecha",)) is None
