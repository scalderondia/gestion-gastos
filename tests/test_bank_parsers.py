from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.parsers import (
    StatementContext,
    UnsupportedStatementError,
    create_default_registry,
    default_registry,
)
from app.parsers.banco_chile import (
    parse_banco_chile_credit_csv,
    parse_banco_chile_credit_lines,
    parse_banco_chile_debit_csv,
    parse_banco_chile_debit_lines,
)
from app.parsers.bci import (
    parse_bci_credit_csv,
    parse_bci_credit_lines,
    parse_bci_debit_csv,
    parse_bci_debit_lines,
)
from app.parsers.common import (
    extract_csv_table,
    has_other_bank_brand,
    parse_chilean_date,
    parse_clp_amount,
    parse_installment_spec,
)
from app.parsers.santander import (
    parse_santander_credit_csv,
    parse_santander_credit_lines,
    parse_santander_debit_csv,
    parse_santander_debit_lines,
)


# ---------------------------------------------------------------------------
# 1. Shared primitives (app/parsers/common.py)
# ---------------------------------------------------------------------------


def test_parse_chilean_date_formats_and_rollover():
    assert parse_chilean_date("15/03/2026") == "2026-03-15"
    assert parse_chilean_date("15-03-2026") == "2026-03-15"
    assert parse_chilean_date("15/03/26") == "2026-03-15"
    assert parse_chilean_date("2026-03-15") == "2026-03-15"
    assert parse_chilean_date("15 de marzo de 2026") == "2026-03-15"
    assert parse_chilean_date("15 mar 2026") == "2026-03-15"
    assert parse_chilean_date("15/Mar/2026") == "2026-03-15"
    # DD/MM with Dec -> Jan rollover
    assert parse_chilean_date("28/12", reference_date="2026-01-10") == "2025-12-28"
    assert parse_chilean_date("05/01", reference_date="2026-01-10") == "2026-01-05"
    assert parse_chilean_date("invalid") is None


def test_parse_clp_amount_handles_decimals_and_signs():
    assert parse_clp_amount("$15.990") == 15990
    assert parse_clp_amount("-$1.250.000") == -1250000
    assert parse_clp_amount("($12.500)") == -12500
    assert parse_clp_amount("12.500-") == -12500
    assert parse_clp_amount("15000,00") == 15000
    assert parse_clp_amount("15.000,00") == 15000
    assert parse_clp_amount("15000.00") == 15000
    assert parse_clp_amount("15.000,50") == 15001
    assert parse_clp_amount("-") is None
    assert parse_clp_amount("--") is None
    assert parse_clp_amount("") is None
    assert parse_clp_amount(None) is None


def test_parse_installment_spec_variants():
    assert parse_installment_spec("03/06") == (3, 6, 3)
    assert parse_installment_spec("06/06") == (6, 6, 0)
    assert parse_installment_spec("1/1") == (1, 1, 0)
    assert parse_installment_spec("2 de 12") == (2, 12, 10)
    assert parse_installment_spec("-") == (1, 1, 0)
    assert parse_installment_spec("") == (1, 1, 0)


def test_extract_csv_table_skips_preamble_and_handles_encodings():
    raw_latin1 = (
        "Banco de Chile\n"
        "Cuenta Corriente N° 00-123-45678-90\n"
        "Saldo Disponible;$450.000\n"
        "\n"
        "Fecha;Descripción;Cargos (CLP);Abonos (CLP);Saldo\n"
        "10/03/2026;Café del Centro;3.500,00;-;446.500,00\n"
    ).encode("latin-1")
    from app.parsers.common import decode_csv_text

    text = decode_csv_text(raw_latin1)
    preamble, headers, rows = extract_csv_table(
        text,
        (("fecha",), ("descripcion", "glosa"), ("cargos", "cargo")),
    )
    assert len(preamble) == 3
    assert headers == ["fecha", "descripcion", "cargos clp", "abonos clp", "saldo"]
    assert len(rows) == 1
    assert rows[0][1] == "Café del Centro"

    # UTF-8-SIG with comma delimiter
    raw_utf8 = (
        "\ufeffFecha,Glosa,Monto,Saldo\n"
        "11/03/2026,Transferencia,-15000,431500\n"
    ).encode("utf-8")
    text2 = decode_csv_text(raw_utf8)
    _, headers2, rows2 = extract_csv_table(
        text2,
        (("fecha",), ("glosa", "descripcion"), ("monto",)),
    )
    assert headers2 == ["fecha", "glosa", "monto", "saldo"]
    assert rows2[0] == ["11/03/2026", "Transferencia", "-15000", "431500"]


def test_has_other_bank_brand_header_vs_body_transfer():
    # Header has Banco de Chile; body mentions Santander in a transfer description
    text_with_transfer = "\n".join(
        [
            "BANCO DE CHILE",
            "CARTOLA CUENTA CORRIENTE",
            "CUENTA N° 00-123-45678-90",
            *[f"0{i}/03/2026 COMPRA COMERCIO {i} 1.000 - 100.000" for i in range(1, 10)],
            "12/03/2026 TEF A BANCO SANTANDER 50.000 - 50.000",
            "13/03/2026 COMPRA SUPERMERCADO 10.000 - 40.000",
            "14/03/2026 COMPRA FARMACIA 5.000 - 35.000",
            "15/03/2026 COMPRA PANADERIA 2.000 - 33.000",
            "16/03/2026 COMPRA LIBRERIA 3.000 - 30.000",
            "17/03/2026 TEF DESDE BANCO SANTANDER - 80.000 110.000",
        ]
    )
    assert has_other_bank_brand(text_with_transfer, "banco_chile") is False
    assert has_other_bank_brand(text_with_transfer, "santander") is True


# ---------------------------------------------------------------------------
# 2. Banco de Chile (Credit + Debit, PDF lines + CSV)
# ---------------------------------------------------------------------------


def test_banco_chile_credit_pdf_lines():
    lines = [
        "BANCO DE CHILE",
        "ESTADO DE CUENTA TARJETA DE CRÉDITO VISA",
        "N° Tarjeta: XXXX XXXX XXXX 4321",
        "Fecha Estado de Cuenta: 20/03/2026",
        "Fecha Vencimiento: 05/04/2026",
        "TITULAR",
        "FECHA DESCRIPCIÓN MONTO OPERACIÓN CUOTA VALOR CUOTA",
        "05/03/2026 SANTIAGO COMPRA FALABELLA TIENDA",
        "LAS CONDES $120.000 02/06 $20.000",
        "10/03/2026 COMPRA SUPERMERCADO JUMBO $45.990 01/01 $45.990",
        "12/03/2026 DEVOLUCION COMERCIO -$10.000",
        "TARJETA ADICIONAL",
        "15/03/2026 FARMACIA AHUMADA $12.500",
        "TOTAL OPERACIONES $168.490",
        "Página 1 de 1",
    ]
    stmt = parse_banco_chile_credit_lines(lines)
    assert stmt.bank_id == "banco_chile"
    assert stmt.parser_id == "banco_chile_credit"
    assert stmt.account_type == "credit_cmr"
    assert stmt.card_last4 == "4321"
    assert stmt.statement_date == "2026-03-20"
    assert stmt.next_due_date == "2026-04-05"
    assert stmt.billing_cycle == "2026-03"
    assert len(stmt.transactions) == 4

    tx0, tx1, tx2, tx3 = stmt.transactions
    assert tx0.purchase_date == "2026-03-05"
    assert tx0.monto == 120000
    assert tx0.cuotas_pendientes == 4
    assert tx0.valor_cuota == 20000
    assert tx0.titular_adicional == "Titular"
    assert tx1.cuotas_pendientes == 0
    assert tx1.valor_cuota == 45990
    assert tx2.monto == -10000
    assert tx3.titular_adicional == "Adicional"
    assert tx3.monto == 12500


def test_banco_chile_credit_csv():
    csv_bytes = (
        "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
        "N° Tarjeta;**** 4321\n"
        "Fecha Estado de Cuenta;20/03/2026\n"
        "\n"
        "Fecha;Descripción;Monto Total;Cuotas;Valor Cuota;Titular\n"
        "05/03/2026;COMPRA TIENDA TECH;120.000,00;02/06;20.000,00;Titular\n"
        "06/03/2026;CAFE DEL CENTRO;4.500,00;01/01;4.500,00;Titular\n"
        "06/03/2026;CAFE DEL CENTRO;4.500,00;01/01;4.500,00;Titular\n"
        "TOTAL;;129.000,00;;29.000,00;\n"
    ).encode("utf-8-sig")

    stmt = parse_banco_chile_credit_csv(csv_bytes)
    assert stmt.bank_id == "banco_chile"
    assert stmt.parser_id == "banco_chile_credit"
    assert stmt.card_last4 == "4321"
    assert stmt.statement_date == "2026-03-20"
    assert len(stmt.transactions) == 3
    assert stmt.transactions[0].cuotas_pendientes == 4
    assert stmt.transactions[0].valor_cuota == 20000
    assert stmt.transactions[1].occurrence_index == 1
    assert stmt.transactions[2].occurrence_index == 2
    assert stmt.transactions[1].dedup_key != stmt.transactions[2].dedup_key


def test_banco_chile_debit_pdf_lines_and_csv():
    lines = [
        "BANCO DE CHILE",
        "CARTOLA CUENTA FAN",
        "Cuenta FAN N° 00-987-65432-10",
        "Fecha Cartola: 25/03/2026",
        "Saldo Disponible $320.000",
        "FECHA DESCRIPCIÓN CANAL CARGOS ABONOS SALDO",
        "10/03/2026 ABONO REMUNERACION EMPRESA",
        "MENSUAL - $800.000 $800.000",
        "12/03/2026 PAGO TARJETA VISA BANCO CHILE $150.000 - $650.000",
        "14/03/2026 TEF A JUAN PEREZ $50.000 - $600.000",
        "16/03/2026 COMPRA SUPERMERCADO LIDER $280.000 - $320.000",
        "SALDO FINAL $320.000",
    ]
    stmt = parse_banco_chile_debit_lines(lines)
    assert stmt.bank_id == "banco_chile"
    assert stmt.parser_id == "banco_chile_debit"
    assert stmt.account_type == "debit_checking"
    assert stmt.account_number == "00-987-65432-10"
    assert stmt.saldo_disponible == 320000
    assert len(stmt.transactions) == 4
    assert [t.tx_type for t in stmt.transactions] == ["ingreso", "pago_tarjeta", "transferencia", "gasto"]
    assert stmt.transactions[0].is_income == 1
    assert stmt.transactions[3].is_income == 0

    csv_bytes = (
        "Banco de Chile;Cartola Cuenta Corriente\n"
        "Cuenta Corriente N°;00-987-65432-10\n"
        "Saldo Disponible;$320.000\n"
        "Fecha;Descripción;Canal o Sucursal;Cargos;Abonos;Saldo\n"
        "10/03/2026;REMUNERACION;Internet;0;800.000,00;800.000,00\n"
        "16/03/2026;COMPRA SUPERMERCADO;POS;280.000,00;0;520.000,00\n"
    ).encode("latin-1")
    csv_stmt = parse_banco_chile_debit_csv(csv_bytes)
    assert csv_stmt.bank_id == "banco_chile"
    assert csv_stmt.account_number == "00-987-65432-10"
    assert len(csv_stmt.transactions) == 2
    assert csv_stmt.transactions[0].is_income == 1
    assert csv_stmt.transactions[0].monto == 800000
    assert csv_stmt.transactions[1].is_income == 0
    assert csv_stmt.transactions[1].monto == 280000


# ---------------------------------------------------------------------------
# 3. Banco Santander (Credit + Debit, PDF lines + CSV)
# ---------------------------------------------------------------------------


def test_santander_credit_pdf_lines_and_csv():
    lines = [
        "BANCO SANTANDER CHILE",
        "ESTADO DE CUENTA TARJETA DE CRÉDITO WORLDMEMBER",
        "N° Tarjeta XXXX-XXXX-XXXX-8899",
        "Fecha de Facturación 18/03/2026",
        "Fecha de Vencimiento 02/04/2026",
        "COMPRAS EN CUOTAS",
        "FECHA DESCRIPCIÓN MONTO TOTAL CUOTA MONTO CUOTA",
        "04/03/2026 COMPRA MERCADOLIBRE $90.000 01/03 $30.000",
        "08/03/2026 COMPRA UBER EATS $14.500",
        "11/03/2026 ABONO DEVOLUCION -$5.000",
        "TOTAL FACTURADO $39.500",
    ]
    stmt = parse_santander_credit_lines(lines)
    assert stmt.bank_id == "santander"
    assert stmt.parser_id == "santander_credit"
    assert stmt.card_last4 == "8899"
    assert stmt.statement_date == "2026-03-18"
    assert stmt.next_due_date == "2026-04-02"
    assert len(stmt.transactions) == 3
    assert stmt.transactions[0].cuotas_pendientes == 2
    assert stmt.transactions[0].valor_cuota == 30000
    assert stmt.transactions[1].monto == 14500
    assert stmt.transactions[2].monto == -5000

    csv_bytes = (
        "Banco Santander Chile,Tarjeta de Crédito\n"
        "N° Tarjeta,**** 8899\n"
        "Fecha Compra,Descripción,Cuotas,Monto Facturado,Monto Total\n"
        "04/03/2026,COMPRA MERCADOLIBRE,01/03,30000.00,90000.00\n"
        "08/03/2026,COMPRA UBER EATS,01/01,14500.00,14500.00\n"
    ).encode("utf-8")
    csv_stmt = parse_santander_credit_csv(csv_bytes)
    assert csv_stmt.bank_id == "santander"
    assert csv_stmt.card_last4 == "8899"
    assert len(csv_stmt.transactions) == 2
    assert csv_stmt.transactions[0].cuotas_pendientes == 2
    assert csv_stmt.transactions[0].monto == 90000
    assert csv_stmt.transactions[0].valor_cuota == 30000


def test_santander_debit_dual_and_signed_cuenta_life():
    # Signed single-column PDF (Cuenta Life)
    life_lines = [
        "BANCO SANTANDER",
        "CARTOLA CUENTA LIFE",
        "Cuenta Life N° 0-000-1234567-8",
        "Fecha Emisión: 22/03/2026",
        "Saldo Disponible $215.000",
        "FECHA DESCRIPCIÓN MONTO SALDO",
        "05/03/2026 DEPOSITO SUELDO $500.000 $500.000",
        "06/03/2026 PAGO TARJETA CREDITO -$120.000 $380.000",
        "08/03/2026 COMPRA FARMACIA -$15.000 $365.000",
    ]
    stmt_life = parse_santander_debit_lines(life_lines)
    assert stmt_life.bank_id == "santander"
    assert stmt_life.parser_id == "santander_debit"
    assert stmt_life.account_number == "0-000-1234567-8"
    assert len(stmt_life.transactions) == 3
    assert stmt_life.transactions[0].is_income == 1
    assert stmt_life.transactions[0].monto == 500000
    assert stmt_life.transactions[1].tx_type == "pago_tarjeta"
    assert stmt_life.transactions[2].is_income == 0
    assert stmt_life.transactions[2].monto == 15000

    # Dual-column CSV
    dual_csv = (
        "Banco Santander;Cartola Cuenta Corriente\n"
        "Fecha;Descripción;N° Documento;Cargo;Abono;Saldo\n"
        "05/03/2026;ABONO TRANSFERENCIA;101;-;500.000;500.000\n"
        "08/03/2026;COMPRA SUPERMERCADO;102;35.000;-;465.000\n"
    ).encode("utf-8")
    stmt_dual = parse_santander_debit_csv(dual_csv)
    assert len(stmt_dual.transactions) == 2
    assert stmt_dual.transactions[0].is_income == 1
    assert stmt_dual.transactions[1].is_income == 0
    assert stmt_dual.transactions[1].monto == 35000

    # Signed single-column CSV
    signed_csv = (
        "Banco Santander;Cuenta Life\n"
        "Fecha;Detalle;Monto;Saldo\n"
        "05/03/2026;SUELDO;500000;500000\n"
        "08/03/2026;COMPRA CAFE;-4500;495500\n"
    ).encode("utf-8")
    stmt_signed = parse_santander_debit_csv(signed_csv)
    assert len(stmt_signed.transactions) == 2
    assert stmt_signed.transactions[0].is_income == 1
    assert stmt_signed.transactions[1].is_income == 0
    assert stmt_signed.transactions[1].monto == 4500


# ---------------------------------------------------------------------------
# 4. Banco BCI (Credit + Debit, PDF lines + CSV)
# ---------------------------------------------------------------------------


def test_bci_credit_pdf_lines_and_csv():
    lines = [
        "BANCO DE CRÉDITO E INVERSIONES",
        "ESTADO DE CUENTA TARJETA DE CRÉDITO BCI",
        "Tarjeta N° **** 7766",
        "Fecha de Facturación: 21/03/2026",
        "Pagar hasta: 06/04/2026",
        "DETALLE DE MOVIMIENTOS",
        "FECHA DESCRIPCIÓN CUOTAS VALOR CUOTA",
        "03/03/2026 COMPRA PARIS PARQUE ARAUCO 03/06 $25.000",
        "09/03/2026 COMPRA SPOTIFY 01/01 $4.550",
        "14/03/2026 ABONO PAGO ANTERIOR -$50.000",
        "TOTAL A PAGAR $29.550",
    ]
    stmt = parse_bci_credit_lines(lines)
    assert stmt.bank_id == "bci"
    assert stmt.parser_id == "bci_credit"
    assert stmt.card_last4 == "7766"
    assert stmt.statement_date == "2026-03-21"
    assert stmt.next_due_date == "2026-04-06"
    assert len(stmt.transactions) == 3
    assert stmt.transactions[0].cuotas_pendientes == 3
    assert stmt.transactions[0].valor_cuota == 25000
    assert stmt.transactions[0].monto == 150000
    assert stmt.transactions[1].cuotas_pendientes == 0
    assert stmt.transactions[2].monto == -50000

    csv_bytes = (
        "Banco BCI;Estado de Cuenta Tarjeta de Crédito\n"
        "Tarjeta N°;**** 7766\n"
        "Fecha Transacción;Comercio;Cuota;Valor Cuota\n"
        "03/03/2026;PARIS PARQUE ARAUCO;03/06;25000\n"
        "09/03/2026;SPOTIFY;01/01;4550\n"
    ).encode("utf-8")
    csv_stmt = parse_bci_credit_csv(csv_bytes)
    assert csv_stmt.bank_id == "bci"
    assert csv_stmt.card_last4 == "7766"
    assert len(csv_stmt.transactions) == 2
    assert csv_stmt.transactions[0].cuotas_pendientes == 3


def test_bci_debit_pdf_lines_and_csv():
    lines = [
        "BANCO BCI",
        "CARTOLA CUENTA CORRIENTE",
        "Cuenta Corriente N° 44556677",
        "Fecha Cartola: 24/03/2026",
        "Saldo Final $180.000",
        "FECHA DESCRIPCIÓN N° DOCTO CARGOS ABONOS SALDO",
        "02-03-2026 TRANSFERENCIA RECIBIDA 1122 - $250.000 $250.000",
        "05-03-2026 COMPRA SUPERMERCADO SANTA ISABEL 1123 $70.000 - $180.000",
    ]
    stmt = parse_bci_debit_lines(lines)
    assert stmt.bank_id == "bci"
    assert stmt.parser_id == "bci_debit"
    assert stmt.account_number == "44556677"
    assert stmt.saldo_disponible == 180000
    assert len(stmt.transactions) == 2
    assert stmt.transactions[0].is_income == 1
    assert stmt.transactions[0].monto == 250000
    assert stmt.transactions[1].is_income == 0
    assert stmt.transactions[1].monto == 70000

    csv_bytes = (
        "Banco de Credito e Inversiones;Cartola Cuenta Vista\n"
        "Cuenta Vista N°;44556677\n"
        "Fecha;Glosa;N° Docto;Cargos;Abonos;Saldo\n"
        "02/03/2026;TRANSFERENCIA RECIBIDA;1122;0;250.000,00;250.000,00\n"
        "05/03/2026;COMPRA SANTA ISABEL;1123;70.000,00;0;180.000,00\n"
    ).encode("utf-8")
    csv_stmt = parse_bci_debit_csv(csv_bytes)
    assert csv_stmt.bank_id == "bci"
    assert len(csv_stmt.transactions) == 2
    assert csv_stmt.transactions[0].is_income == 1
    assert csv_stmt.transactions[1].is_income == 0


# ---------------------------------------------------------------------------
# 5. Cross-bank detection isolation matrix (all 8 parsers, PDF & CSV)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "file_format", "preview", "expected_parser_id"),
    [
        (
            "falabella_cmr.pdf",
            "pdf",
            "Banco Falabella\nTarjeta CMR\nPróxima Facturación 25/04/2026\nCuotas Pendientes\nValor Cuota",
            "falabella_cmr_credit",
        ),
        (
            "falabella_deb.pdf",
            "pdf",
            "Banco Falabella\nCartola de Movimientos\nCuenta Corriente\nFECHA DESCRIPCIÓN CARGO ABONO SALDO",
            "falabella_debit_checking",
        ),
        (
            "bchile_tc.pdf",
            "pdf",
            "Banco de Chile\nEstado de Cuenta Tarjeta de Crédito\nValor Cuota\nCuotas",
            "banco_chile_credit",
        ),
        (
            "bchile_tc.csv",
            "csv",
            "Banco de Chile\nFecha;Descripción;Monto Total;Cuotas;Valor Cuota",
            "banco_chile_credit",
        ),
        (
            "bchile_cc.pdf",
            "pdf",
            "Banco de Chile\nCartola Cuenta Corriente\nFECHA DESCRIPCIÓN CARGOS ABONOS SALDO",
            "banco_chile_debit",
        ),
        (
            "bchile_cc.csv",
            "csv",
            "Banco de Chile\nFecha;Descripción;Cargos;Abonos;Saldo",
            "banco_chile_debit",
        ),
        (
            "santander_tc.pdf",
            "pdf",
            "Banco Santander Chile\nEstado de Cuenta Tarjeta de Crédito WorldMember\nMonto Cuota\nCuotas",
            "santander_credit",
        ),
        (
            "santander_tc.csv",
            "csv",
            "Banco Santander Chile,Tarjeta de Crédito\nFecha Compra,Descripción,Cuotas,Monto Facturado",
            "santander_credit",
        ),
        (
            "santander_life.pdf",
            "pdf",
            "Banco Santander\nCartola Cuenta Life\nFECHA DESCRIPCIÓN MONTO SALDO",
            "santander_debit",
        ),
        (
            "santander_cc.csv",
            "csv",
            "Banco Santander;Cartola Cuenta Corriente\nFecha;Descripción;Cargo;Abono;Saldo",
            "santander_debit",
        ),
        (
            "bci_tc.pdf",
            "pdf",
            "Banco de Crédito e Inversiones\nEstado de Cuenta Tarjeta de Crédito BCI\nValor Cuota\nCuotas",
            "bci_credit",
        ),
        (
            "bci_tc.csv",
            "csv",
            "Banco BCI\nFecha Transacción;Comercio;Cuota;Valor Cuota",
            "bci_credit",
        ),
        (
            "bci_cc.pdf",
            "pdf",
            "Banco BCI\nCartola Cuenta Corriente\nFECHA DESCRIPCIÓN CARGOS ABONOS SALDO",
            "bci_debit",
        ),
        (
            "bci_cc.csv",
            "csv",
            "Banco de Credito e Inversiones;Cartola Cuenta Vista\nFecha;Glosa;Cargos;Abonos;Saldo",
            "bci_debit",
        ),
    ],
)
def test_cross_bank_detection_matrix(filename, file_format, preview, expected_parser_id):
    reg = create_default_registry()
    ctx = StatementContext(
        filename=filename,
        content=preview.encode("utf-8"),
        file_format=file_format,
        first_page_text=preview if file_format == "pdf" else None,
        text_preview=preview,
    )
    detected = reg.detect(ctx.content, filename=filename, ctx=ctx)
    assert detected.parser_id == expected_parser_id


# ---------------------------------------------------------------------------
# 6. End-to-end API integration (TestClient + isolated GASTOS_DB_PATH)
# ---------------------------------------------------------------------------


def test_api_upload_csv_all_banks_dedup_and_card_matching(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "bank_parsers.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))

    with TestClient(app) as client:
        # 1. Verify /api/parsers exposes all 8 parsers
        r_parsers = client.get("/api/parsers")
        assert r_parsers.status_code == 200
        parser_ids = {p["parser_id"] for p in r_parsers.json()}
        assert parser_ids == {
            "falabella_cmr_credit",
            "falabella_debit_checking",
            "banco_chile_credit",
            "banco_chile_debit",
            "santander_credit",
            "santander_debit",
            "bci_credit",
            "bci_debit",
        }

        # 2. Seed a Banco de Chile credit card with last4='4321'
        r_card = client.post(
            "/api/credit-cards",
            json={
                "name": "Visa Banco de Chile",
                "bank": "Banco de Chile",
                "last4": "4321",
                "credit_limit": 2000000,
            },
        )
        assert r_card.status_code in (200, 201)
        card_id = r_card.json()["id"]

        # 3. Upload Banco de Chile credit CSV -> auto-matches card_id + idempotent re-upload
        bchile_credit_csv = (
            "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
            "N° Tarjeta;**** 4321\n"
            "Fecha Estado de Cuenta;20/03/2026\n"
            "Fecha;Descripción;Monto Total;Cuotas;Valor Cuota\n"
            "05/03/2026;COMPRA SUPERMERCADO;45.000,00;01/01;45.000,00\n"
            "06/03/2026;COMPRA NOTEBOOK;180.000,00;02/06;30.000,00\n"
        ).encode("utf-8")
        r_up1 = client.post(
            "/api/uploads/pdf",
            files={"file": ("bchile_tc.csv", bchile_credit_csv, "text/csv")},
        )
        assert r_up1.status_code == 200
        body1 = r_up1.json()
        assert body1["parser_id"] == "banco_chile_credit"
        assert body1["bank_id"] == "banco_chile"
        assert body1["credit_card_id"] == card_id
        assert body1["inserted_rows"] == 2

        r_up1_dup = client.post(
            "/api/uploads/pdf",
            files={"file": ("bchile_tc.csv", bchile_credit_csv, "text/csv")},
        )
        assert r_up1_dup.status_code == 200
        assert r_up1_dup.json()["inserted_rows"] == 0
        assert r_up1_dup.json()["skipped_rows"] == 2

        # 4. Upload Santander debit CSV + BCI credit & debit CSV
        santander_deb_csv = (
            "Banco Santander;Cuenta Life\n"
            "Fecha;Detalle;Monto;Saldo\n"
            "10/03/2026;SUELDO;950000;950000\n"
            "11/03/2026;COMPRA FARMACIA;-18000;932000\n"
        ).encode("utf-8")
        r_sdeb = client.post(
            "/api/uploads/pdf",
            files={"file": ("santander_life.csv", santander_deb_csv, "text/csv")},
        )
        assert r_sdeb.status_code == 200
        assert r_sdeb.json()["parser_id"] == "santander_debit"
        assert r_sdeb.json()["bank_id"] == "santander"
        assert r_sdeb.json()["inserted_rows"] == 2

        bci_cred_csv = (
            "Banco BCI;Tarjeta de Crédito\n"
            "Tarjeta N°;**** 7766\n"
            "Fecha Transacción;Comercio;Cuota;Valor Cuota\n"
            "12/03/2026;COMPRA TIENDA BCI;01/01;22000\n"
        ).encode("utf-8")
        r_bcred = client.post(
            "/api/uploads/pdf",
            files={"file": ("bci_tc.csv", bci_cred_csv, "text/csv")},
        )
        assert r_bcred.status_code == 200
        assert r_bcred.json()["parser_id"] == "bci_credit"
        assert r_bcred.json()["bank_id"] == "bci"
        assert r_bcred.json()["inserted_rows"] == 1

        # 5. Format mismatch with explicit parser_id -> 422; unsupported ext -> 400
        r_mismatch = client.post(
            "/api/uploads/pdf",
            files={"file": ("bchile_tc.csv", bchile_credit_csv, "text/csv")},
            data={"parser_id": "falabella_cmr_credit"},
        )
        assert r_mismatch.status_code == 422

        r_bad_ext = client.post(
            "/api/uploads/pdf",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        assert r_bad_ext.status_code == 400

    # 6. Verify rows persisted in isolated SQLite DB
    conn = sqlite3.connect(db_path)
    count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    conn.close()
    assert count == 5


def test_falabella_debit_account_number_10_and_11_digits():
    from app.parsers.falabella_debit import parse_falabella_debit_lines

    stmt_11 = parse_falabella_debit_lines(
        [
            "Cartola de Movimientos",
            "Cuenta Corriente",
            "1 999 045437 6",
            "15 de marzo de 2026",
            "Saldo Disponible $150.000",
            "FECHA DESCRIPCIÓN CARGO ABONO SALDO",
            "10/03/2026 COMPRA FARMACIA $5.000 - $150.000",
        ]
    )
    assert stmt_11.account_number == "19990454376"

    stmt_11_prefixed = parse_falabella_debit_lines(
        [
            "Cartola de Movimientos",
            "Cuenta Corriente N° 1 999 045437 6",
            "15 de marzo de 2026",
            "FECHA DESCRIPCIÓN CARGO ABONO SALDO",
            "10/03/2026 COMPRA FARMACIA $5.000 - $150.000",
        ]
    )
    assert stmt_11_prefixed.account_number == "19990454376"

    stmt_10 = parse_falabella_debit_lines(
        [
            "Cartola de Movimientos",
            "Cuenta Vista",
            "999 045437 6",
            "15 de marzo de 2026",
            "FECHA DESCRIPCIÓN CARGO ABONO SALDO",
            "10/03/2026 COMPRA FARMACIA $5.000 - $150.000",
        ]
    )
    assert stmt_10.account_number == "9990454376"


# ---------------------------------------------------------------------------
# Issue #101: Guard against silent USD -> CLP amount corruption
# ---------------------------------------------------------------------------


def test_parse_clp_amount_rejects_usd_markers():
    from app.parsers.common import parse_clp_amount

    for raw in (
        "USD 19.99",
        "US$ 19.99",
        "US$19,99",
        "U$S 12.50",
        "-USD 50.00",
        "(US$ 10.00)",
        "49.99 USD",
        "US $ 15.00",
        "$US 25.00",
        "U$D 30.00",
    ):
        assert parse_clp_amount(raw) is None, f"Expected None for {raw!r}"

    assert parse_clp_amount("CLP 15.000") == 15000
    assert parse_clp_amount("$15.990") == 15990
    assert parse_clp_amount("15.000,00") == 15000


def test_pdf_mixed_national_and_international_sections_credit_and_falabella():
    from app.parsers.banco_chile import parse_banco_chile_credit_lines
    from app.parsers.bci import parse_bci_credit_lines
    from app.parsers.falabella_cmr import parse_falabella_lines
    from app.parsers.santander import parse_santander_credit_lines

    common_lines = [
        "Fecha Estado de Cuenta: 20/03/2026",
        "MOVIMIENTOS NACIONALES",
        "FECHA DESCRIPCION VALOR CUOTA",
        "05/03/2026 SUPERMERCADO JUMBO $45.000",
        "MOVIMIENTOS INTERNACIONALES (USD)",
        "FECHA DESCRIPCION MONTO USD",
        "06/03/2026 OPENAI 20.00",
        "07/03/2026 AMAZON US$ 49.99",
        "COMPRAS NACIONALES",
        "FECHA DESCRIPCION VALOR CUOTA",
        "08/03/2026 FARMACIA AHUMADA $12.500",
    ]
    for parser_fn in (
        parse_banco_chile_credit_lines,
        parse_santander_credit_lines,
        parse_bci_credit_lines,
    ):
        stmt = parser_fn(common_lines)
        assert [t.monto for t in stmt.transactions] == [45000, 12500]
        assert stmt.skipped_foreign_currency_rows >= 2

    falabella_lines = [
        "15 de marzo de 2026",
        "Tarjeta CMR",
        "MOVIMIENTOS NACIONALES",
        "FECHA DESCRIPCIÓN",
        "05/03/2026 SUPERMERCADO JUMBO Titular $45.000 0 $45.000",
        "FACTURACIÓN INTERNACIONAL",
        "FECHA DESCRIPCIÓN",
        "06/03/2026 OPENAI *CHATGPT Titular $20.00 0 $20.00",
        "MOVIMIENTOS NACIONALES",
        "FECHA DESCRIPCIÓN",
        "08/03/2026 FARMACIA AHUMADA Titular $12.500 0 $12.500",
    ]
    f_stmt = parse_falabella_lines(falabella_lines)
    assert [t.monto for t in f_stmt.transactions] == [45000, 12500]
    assert f_stmt.skipped_foreign_currency_rows >= 1


def test_pdf_clp_line_with_usd_reference_in_description_not_rejected():
    from app.parsers.banco_chile import parse_banco_chile_credit_lines

    lines = [
        "Banco de Chile - Estado de Cuenta",
        "Fecha Estado de Cuenta: 20/03/2026",
        "FECHA DESCRIPCION VALOR CUOTA",
        "10/03/2026 COMPRA AMAZON USD 10.00 $9.500",
    ]
    stmt = parse_banco_chile_credit_lines(lines)
    assert len(stmt.transactions) == 1
    assert stmt.transactions[0].monto == 9500
    assert stmt.skipped_foreign_currency_rows == 0


def test_pdf_usd_only_raises_parser_error():
    from app.parsers.banco_chile import parse_banco_chile_credit_lines, parse_banco_chile_debit_lines
    from app.parsers.base import ParserError
    from app.parsers.falabella_cmr import parse_falabella_lines
    from app.parsers.falabella_debit import parse_falabella_debit_lines

    credit_usd = [
        "Banco de Chile - Estado de Cuenta",
        "MOVIMIENTOS INTERNACIONALES",
        "FECHA DESCRIPCION MONTO USD",
        "06/03/2026 OPENAI 20.00",
        "07/03/2026 AMAZON US$ 49.99",
    ]
    with pytest.raises(ParserError):
        parse_banco_chile_credit_lines(credit_usd)

    debit_usd = [
        "Banco de Chile - Cartola Cuenta Corriente",
        "OPERACIONES EN DOLARES",
        "FECHA DESCRIPCION CARGO ABONO SALDO",
        "06/03/2026 COMPRA AMAZON US$ 49.99 - US$ 500.00",
    ]
    with pytest.raises(ParserError):
        parse_banco_chile_debit_lines(debit_usd)

    fal_credit_usd = [
        "15 de marzo de 2026",
        "Tarjeta CMR",
        "FACTURACION INTERNACIONAL",
        "FECHA DESCRIPCIÓN",
        "06/03/2026 OPENAI Titular $20.00 0 $20.00",
    ]
    with pytest.raises(ParserError):
        parse_falabella_lines(fal_credit_usd)

    fal_debit_usd = [
        "Cartola de Movimientos",
        "Cuenta Corriente",
        "OPERACIONES EN DOLARES",
        "FECHA DESCRIPCIÓN CARGO ABONO SALDO",
        "10/03/2026 AMAZON $49.99 - $500.00",
    ]
    with pytest.raises(ParserError):
        parse_falabella_debit_lines(fal_debit_usd)


def test_csv_mixed_moneda_column_and_dual_columns_and_usd_only():
    from app.parsers.banco_chile import parse_banco_chile_credit_csv, parse_banco_chile_debit_csv
    from app.parsers.base import ParserError

    credit_mixed_csv = (
        "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
        "Fecha;Descripción;Moneda;Cuotas;Valor Cuota\n"
        "05/03/2026;SUPERMERCADO;CLP;01/01;45000\n"
        "06/03/2026;OPENAI;USD;01/01;20.00\n"
    ).encode("utf-8")
    stmt_c = parse_banco_chile_credit_csv(credit_mixed_csv)
    assert [t.monto for t in stmt_c.transactions] == [45000]
    assert stmt_c.skipped_foreign_currency_rows == 1

    debit_mixed_csv = (
        "Banco de Chile;Cartola Cuenta Corriente\n"
        "Fecha;Descripción;Moneda;Cargos;Abonos;Saldo\n"
        "05/03/2026;FARMACIA;CLP;15000;;100000\n"
        "06/03/2026;AMAZON;USD;49.99;;500.00\n"
    ).encode("utf-8")
    stmt_d = parse_banco_chile_debit_csv(debit_mixed_csv)
    assert [t.monto for t in stmt_d.transactions] == [15000]
    assert stmt_d.skipped_foreign_currency_rows == 1

    dual_cols_csv = (
        "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
        "Fecha;Descripción;Monto (USD);Monto (CLP);Cuotas\n"
        "05/03/2026;SUPERMERCADO;50.00;48000;01/01\n"
    ).encode("utf-8")
    stmt_dual = parse_banco_chile_credit_csv(dual_cols_csv)
    assert [t.monto for t in stmt_dual.transactions] == [48000]

    usd_only_csv = (
        "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
        "Fecha;Descripción;Cuotas;Monto (USD)\n"
        "06/03/2026;OPENAI;01/01;20.00\n"
    ).encode("utf-8")
    with pytest.raises(ParserError):
        parse_banco_chile_credit_csv(usd_only_csv)


def test_upload_pdf_endpoint_reports_skipped_usd_and_rejects_usd_only(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    db_path = tmp_path / "test_usd_upload.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))

    with TestClient(app) as client:
        mixed_csv = (
            "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
            "Fecha Estado de Cuenta;20/03/2026\n"
            "Fecha;Descripción;Moneda;Cuotas;Valor Cuota\n"
            "05/03/2026;SUPERMERCADO;CLP;01/01;45000\n"
            "06/03/2026;OPENAI;USD;01/01;20.00\n"
        ).encode("utf-8")
        r_mixed = client.post(
            "/api/uploads/pdf",
            files={"file": ("bchile_mixed.csv", mixed_csv, "text/csv")},
        )
        assert r_mixed.status_code == 200
        body = r_mixed.json()
        assert body["inserted_rows"] == 1
        assert body["skipped_foreign_currency_rows"] == 1

        usd_only_csv = (
            "Banco de Chile;Estado de Cuenta Tarjeta de Crédito\n"
            "Fecha;Descripción;Cuotas;Monto (USD)\n"
            "06/03/2026;OPENAI;01/01;20.00\n"
        ).encode("utf-8")
        r_usd = client.post(
            "/api/uploads/pdf",
            files={"file": ("bchile_usd.csv", usd_only_csv, "text/csv")},
        )
        assert r_usd.status_code == 422
        assert "USD" in r_usd.json()["detail"] or "dólar" in r_usd.json()["detail"].lower()
