from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.pdf_parser import parse_falabella_lines


SAMPLE_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******0000",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "27/11/2026 COMPRA UBER* Titular $4398 0 $4398",
    "26/11/2026 COMPRA Red Movilidad Santiago* Titular $700 0 $700",
    "26/11/2026 COMPRA Red Movilidad Santiago* Titular $700 0 $700",
    "26/11/2026 COMPRA Red Movilidad Santiago* Adicional $700 0 $700",
    "26/11/2026 COMPRA JUMBO COSTANERA CENTER* Titular $11.320 0 $11.320",
    "26/11/2026 PAGO AUTOMATICO 12-12 SEG",
    "CESANTIA 75562 Titular $1947 0 $1947",
    "14/11/2026 COMPRA VNEVADO BOLET WEB BCOI Titular $250.000 10 $29.939",
    "31/10/2026 PAGO TARJETA CMR Titular $2.424.930 0 -$2.424.930",
    "08/10/2026 COMPRA FALABELLA.COM Titular $236.980 5 $44.585",
    "07/10/2026 AVANCE EN CUOTAS TRANSFERENCIAS",
    "ELECTRONICA Titular $1.300.000 14 $112.890",
    "Página 1 de 10",
]


def test_parse_falabella_lines_handles_multiline_payments_and_duplicates():
    stmt = parse_falabella_lines(SAMPLE_LINES)
    assert stmt.statement_date == "2026-11-28"
    assert stmt.next_billing_date == "2026-11-29"
    assert stmt.billing_cycle == "2026-11"
    assert stmt.card_last4 == "0000"
    assert len(stmt.transactions) == 10

    # Dos compras idénticas el mismo día como Titular mantienen occurrence_index 1 y 2
    reds = [t for t in stmt.transactions if "Red Movilidad" in t.description_raw and t.titular_adicional == "Titular"]
    assert len(reds) == 2
    assert [r.occurrence_index for r in reds] == [1, 2]
    assert reds[0].dedup_key != reds[1].dedup_key

    # Descripción multilínea reconstruida correctamente
    seg = next(t for t in stmt.transactions if "CESANTIA" in t.description_raw)
    assert seg.description_raw == "PAGO AUTOMATICO 12-12 SEG CESANTIA 75562"
    assert seg.valor_cuota == 1947

    # Pago tarjeta negativo
    pago = next(t for t in stmt.transactions if "PAGO TARJETA CMR" in t.description_raw)
    assert pago.valor_cuota == -2424930

    # Avance multilínea
    avance = next(t for t in stmt.transactions if "AVANCE EN CUOTAS" in t.description_raw)
    assert avance.monto == 1300000
    assert avance.cuotas_pendientes == 14
    assert avance.valor_cuota == 112890


def test_incremental_upload_dedup_and_projections(client: TestClient):
    stmt1 = parse_falabella_lines(SAMPLE_LINES[:17], metadata_text="\n".join(SAMPLE_LINES[:8]))
    stmt2 = parse_falabella_lines(SAMPLE_LINES, metadata_text="\n".join(SAMPLE_LINES[:8]))

    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt1):
        r1 = client.post("/api/uploads/pdf", files={"file": ("corte1.pdf", b"%PDF-1.4", "application/pdf")})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["inserted_rows"] == len(stmt1.transactions)
    assert d1["skipped_rows"] == 0

    # Subir PDF más completo: solo agrega los movimientos nuevos sin duplicar los anteriores
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt2):
        r2 = client.post("/api/uploads/pdf", files={"file": ("corte2.pdf", b"%PDF-1.4", "application/pdf")})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["skipped_rows"] == len(stmt1.transactions)
    assert d2["inserted_rows"] == len(stmt2.transactions) - len(stmt1.transactions)

    # Siguiente mes: baja cuotas_pendientes de FALABELLA.COM de 5 a 4 -> inserta la cuota de diciembre (cada ciclo conserva sus cuotas)
    next_month_lines = [
        "28 de diciembre de",
        "2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "08/10/2026 COMPRA FALABELLA.COM Titular $236.980 4 $44.585",
    ]
    stmt3 = parse_falabella_lines(next_month_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt3):
        r3 = client.post("/api/uploads/pdf", files={"file": ("dic.pdf", b"%PDF-1.4", "application/pdf")})
    assert r3.status_code == 200
    assert r3.json()["inserted_rows"] == 1
    assert r3.json()["skipped_rows"] == 0

    # Revisar resumen analítico: PAGO TARJETA CMR y AVANCE EN CUOTAS (terceros) NO inflan own_spent
    summary = client.get("/api/analytics/summary?month=2026-11").json()
    kpis = summary["kpis"]
    assert kpis["payments_total"] == 2424930
    assert kpis["third_party_total"] == 112890
    # Gasto propio en 2026-11 = UBER(4398) + 3x Red(2100) + JUMBO(11320) + SEG(1947) + VNEVADO(29939) + FALABELLA(44585) = 94289
    assert kpis["own_spent"] == 94289
    assert kpis["adicional_spent"] == 700
    assert kpis["titular_spent"] == 93589

    # Marcar FALABELLA.COM (de diciembre, la más reciente) como Terceros ("TV Familiar") con regla y verificar proyección separada
    txs = client.get("/api/transactions?month=2026-12").json()["items"]
    fal_tx = next(t for t in txs if "FALABELLA.COM" in t["description_raw"])
    patch_res = client.patch(
        f"/api/transactions/{fal_tx['id']}",
        json={
            "tx_type": "terceros",
            "third_party_name": "TV Familiar",
            "save_rule": True,
            "rule_pattern": "FALABELLA.COM",
        },
    )
    assert patch_res.status_code == 200

    proj = client.get("/api/projections?reference_cycle=2026-11&months_ahead=6").json()
    dec = next(m for m in proj["months"] if m["month"] == "2026-12")
    # En 2026-12: VNEVADO (propia, 29939) + FALABELLA (terceros, 44585) + AVANCE (terceros, 112890)
    assert dec["own_total"] == 29939
    assert dec["third_party_total"] == 44585 + 112890
    assert dec["cmr_total"] == 29939 + 44585 + 112890


def test_seeded_categories_rules_and_manual_tx(client: TestClient):
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json() == {"status": "ok"}

    cats = client.get("/api/categories").json()
    cat_names = {c["name"] for c in cats}
    assert {"Alimentación", "Comida rápida", "Auto", "Salud", "Hijos", "Mascotas"}.issubset(cat_names)

    alim = next(c for c in cats if c["name"] == "Alimentación")
    assert any(s["name"] == "Super" for s in alim["subcategories"])

    rules = client.get("/api/rules").json()
    assert len(rules) >= 40

    # Crear gasto manual sin categoría y luego aplicar diccionario
    man = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-11-28",
            "description": "COMPRA UNIMARC CENTRO",
            "monto": 9500,
        },
    )
    assert man.status_code == 200
    assert man.json()["categorized_by"] == "uncategorized"

    applied = client.post("/api/rules/apply?only_uncategorized=true").json()
    assert applied["updated"] == 1

    txs = client.get("/api/transactions?month=2026-11").json()["items"]
    assert txs[0]["category_name"] == "Alimentación"
    assert txs[0]["subcategory_name"] == "Super"


def test_debit_upload_dedup_and_account_filtering(client: TestClient):
    from app.debit_parser import DebitStatement, DebitTransaction

    debit_stmt = DebitStatement(
        statement_date="2026-11-28",
        billing_cycle="2026-11",
        account_number="10000000001",
        saldo_disponible=2315600,
        transactions=[
            DebitTransaction(
                dedup_key="deb_1",
                occurrence_index=1,
                purchase_date="2026-11-30",
                purchase_month="2026-11",
                billing_cycle="2026-11",
                description_raw="Remuneraciones",
                description_clean="Remuneraciones",
                monto=1500000,
                saldo=2315600,
                is_income=1,
                tx_type="ingreso",
            ),
            DebitTransaction(
                dedup_key="deb_2",
                occurrence_index=1,
                purchase_date="2026-11-16",
                purchase_month="2026-11",
                billing_cycle="2026-11",
                description_raw="PAGO SERVIPAG Santiago CHL",
                description_clean="PAGO SERVIPAG Santiago CHL",
                monto=69109,
                saldo=508281,
                is_income=0,
                tx_type="gasto",
            ),
            DebitTransaction(
                dedup_key="deb_3",
                occurrence_index=1,
                purchase_date="2026-11-09",
                purchase_month="2026-11",
                billing_cycle="2026-11",
                description_raw="Transf para Pago Tarjeta CMR",
                description_clean="Transf para Pago Tarjeta CMR",
                monto=422320,
                saldo=-11031,
                is_income=0,
                tx_type="pago_tarjeta",
            ),
        ],
    )

    with patch("app.routers.uploads.parse_falabella_debit_pdf", return_value=debit_stmt):
        res1 = client.post("/api/uploads/pdf/debit", files={"file": ("cartola.pdf", b"%PDF-1.4", "application/pdf")})
    assert res1.status_code == 200
    assert res1.json()["inserted_rows"] == 3

    # Re-subir el mismo PDF -> 0 nuevos, 3 omitidos
    with patch("app.routers.uploads.parse_falabella_debit_pdf", return_value=debit_stmt):
        res2 = client.post("/api/uploads/pdf/debit", files={"file": ("cartola.pdf", b"%PDF-1.4", "application/pdf")})
    assert res2.status_code == 200
    assert res2.json()["inserted_rows"] == 0
    assert res2.json()["skipped_rows"] == 3

    summary = client.get("/api/analytics/summary?month=2026-11&account_type=debit_checking").json()
    assert summary["kpis"]["debit_spent"] == 69109
    assert summary["kpis"]["debit_balance"] == 508281
    assert summary["kpis"]["credit_spent"] == 0
    assert summary["kpis"]["income_total"] == 0
    assert summary["kpis"]["payments_total"] == 422320

    # El sueldo del 30-11-2026 corresponde contablemente a 2026-12
    summary_dec = client.get("/api/analytics/summary?month=2026-12&account_type=debit_checking").json()
    assert summary_dec["kpis"]["income_total"] == 1500000
    assert summary_dec["kpis"]["debit_balance"] == 2315600

    # Saldos iniciales y movimientos manuales en Mercado Pago y Efectivo
    client.patch("/api/settings", json={"initial_balance_mercado_pago": 100000, "initial_balance_cash": 50000})
    client.post("/api/transactions/manual", json={
        "account_type": "mercado_pago", "tx_type": "gasto", "is_income": False,
        "purchase_date": "2026-11-20", "description": "Café MP", "monto": 12000,
    })
    client.post("/api/transactions/manual", json={
        "account_type": "cash", "tx_type": "ingreso", "is_income": True,
        "purchase_date": "2026-11-21", "description": "Giro cajón", "monto": 20000,
    })
    mp_sum = client.get("/api/analytics/summary?month=2026-11&account_type=mercado_pago").json()
    assert mp_sum["kpis"]["mercado_pago_balance"] == 88000
    assert mp_sum["kpis"]["cash_balance"] == 70000

    # Auto-detección vía /api/uploads/pdf cuando es PDF de débito
    with patch("app.routers.uploads._detect_pdf_account_type", return_value="debit_checking"), patch(
        "app.routers.uploads.parse_falabella_debit_pdf", return_value=debit_stmt
    ):
        auto_res = client.post("/api/uploads/pdf", files={"file": ("auto_debito.pdf", b"%PDF-1.4", "application/pdf")})
    assert auto_res.status_code == 200
    assert auto_res.json()["account_type"] == "debit_checking"
    assert auto_res.json()["skipped_rows"] == 3


def test_billed_october_period_and_installment_dedup(client: TestClient):
    nov_lines = [
        "28 de noviembre de",
        "2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/11/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "13/08/2026 COMPRA CUOTAS SIN INTERES MP *MERCADO LIBRE Titular $510.413 9 $42.534",
    ]
    oct_lines = [
        "28 de noviembre de",
        "2026",
        "Número de tarjeta ******0000",
        "Periodo de Facturación 30/09/2026 al 29/10/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "27/10/2026 COMPRA UNIMARC CENTRO Titular $6270 0 $6270",
        "14/08/2026 COMPRA EN CUOTAS MP *MERCADO LIBRE Titular $510.413 9 $42.534",
    ]
    stmt_nov = parse_falabella_lines(nov_lines)
    stmt_oct = parse_falabella_lines(oct_lines)
    assert stmt_oct.billing_cycle == "2026-10"

    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_nov):
        r_nov = client.post("/api/uploads/pdf", files={"file": ("nov.pdf", b"%PDF-1.4", "application/pdf")})
    assert r_nov.json()["inserted_rows"] == 1

    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_oct):
        r_oct = client.post("/api/uploads/pdf", files={"file": ("oct.pdf", b"%PDF-1.4", "application/pdf")})
    assert r_oct.status_code == 200
    # Tanto UNIMARC como la cuota de octubre de MERCADO LIBRE se insertan en 2026-10;
    # las proyecciones futuras deduplican el plan entre 2026-10 y 2026-11.
    assert r_oct.json()["inserted_rows"] == 2
    assert r_oct.json()["skipped_rows"] == 0
    proj = client.get("/api/projections?reference_cycle=2026-11&months_ahead=3").json()
    assert len(proj["active_plans"]) == 1
    assert proj["active_plans"][0]["billing_cycle"] == "2026-11"


def test_refunds_and_early_payments_affect_summary_and_credit_used(client: TestClient):
    lines = [
        "28 de octubre de",
        "2026",
        "Número de tarjeta ******0000",
        "Periodo de Facturación 30/09/2026 al 29/10/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "13/10/2026 COMPRA MERPAGO*SALCOBRAND Adicional $31.039 0 $31.039",
        "13/10/2026 COMPRA MERPAGO*SALCOBRAND Adicional $31.039 0 $31.039",
        "24/10/2026 DEVOLUCION COMPRA Adicional $31.039 0 -$31.039",
        "26/10/2026 PAGO ANTICIPADO CMR Titular $10.000 0 -$10.000",
        "02/10/2026 PAGO TARJETA CMR Titular $500.000 0 -$500.000",
    ]
    stmt = parse_falabella_lines(lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        res = client.post("/api/uploads/pdf", files={"file": ("oct_refund.pdf", b"%PDF-1.4", "application/pdf")})
    assert res.status_code == 200
    assert res.json()["inserted_rows"] == 5

    txs = client.get("/api/transactions?month=2026-10").json()["items"]
    dev = next(t for t in txs if "DEVOLUCION" in t["description_raw"])
    early = next(t for t in txs if "PAGO ANTICIPADO" in t["description_raw"])
    reg_pay = next(t for t in txs if "PAGO TARJETA CMR" in t["description_raw"])

    assert dev["tx_type"] == "gasto"
    assert dev["categorized_by"] == "uncategorized"
    assert early["tx_type"] == "pago_anticipado"
    assert reg_pay["tx_type"] == "pago_tarjeta"

    # En ambos modos (valor_cuota y monto), el gasto propio neto es 31.039 (2 compras - 1 devolución).
    # El pago anticipado NO baja el gasto propio, pero SÍ baja cmr_credit_used y aparece en early_payments_total.
    for mode in ("valor_cuota", "monto"):
        summary = client.get(f"/api/analytics/summary?month=2026-10&amount_mode={mode}").json()
        kpis = summary["kpis"]
        assert kpis["own_spent"] == 31039
        assert kpis["credit_spent"] == 31039
        assert kpis["early_payments_total"] == 10000
        assert kpis["payments_total"] == 510000
        assert kpis["cmr_credit_used"] == 21039


def test_credit_card_negative_without_keyword_is_refund_gasto(client: TestClient):
    """Negative TC amount without payment/refund keywords must be gasto, not pago_tarjeta."""
    lines = [
        "Detalle de Movimientos",
        "Tarjeta CMR",
        "Número de tarjeta ******0000",
        "Periodo de Facturación 30/10/2026 al 29/11/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "10/11/2026 AMAZON MARKETPLACE Titular $20.000 0 $20.000",
        "12/11/2026 AMAZON MARKETPLACE Titular $15.000 0 -$15.000",
        "15/11/2026 PAGO TARJETA CMR Titular $20.000 0 -$20.000",
    ]
    stmt = parse_falabella_lines(lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        res = client.post("/api/uploads/pdf", files={"file": ("nov_refund.pdf", b"%PDF-1.4", "application/pdf")})
    assert res.status_code == 200

    txs = client.get("/api/transactions?month=2026-11").json()["items"]
    refund = next(t for t in txs if "AMAZON" in t["description_raw"] and t["valor_cuota"] < 0)
    pay = next(t for t in txs if "PAGO TARJETA CMR" in t["description_raw"])

    assert refund["tx_type"] == "gasto"
    assert refund["categorized_by"] == "uncategorized"
    assert pay["tx_type"] == "pago_tarjeta"

    summary = client.get("/api/analytics/summary?month=2026-11&amount_mode=valor_cuota").json()
    assert summary["kpis"]["own_spent"] == 5000
    assert summary["kpis"]["payments_total"] == 20000


def test_inactive_card_stale_cycle_excluded_from_current_1c(client: TestClient):
    """A card with only an older billing cycle must not carry stale 1c debt into reference_cycle."""
    from app.db import get_conn
    from app.projections import build_installment_projections

    with get_conn() as conn:
        c1 = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) VALUES (?, ?, ?, ?, ?)",
            ("Active Card", "Falabella", "1111", 1000000, 1),
        ).lastrowid
        c2 = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) VALUES (?, ?, ?, ?, ?)",
            ("Old Card", "Falabella", "2222", 500000, 0),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, purchase_date, purchase_month, billing_cycle, account_type, tx_type,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                credit_card_id, categorized_by
            ) VALUES ('hash_old_c2', ?, ?, ?, 'credit_cmr', 'gasto', 'Compra vieja', 'Compra vieja', 40000, 0, 40000, ?, 'uncategorized')
            """,
            ("2026-06-05", "2026-06", "2026-06", c2),
        )
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, purchase_date, purchase_month, billing_cycle, account_type, tx_type,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                credit_card_id, categorized_by
            ) VALUES ('hash_cur_c1', ?, ?, ?, 'credit_cmr', 'gasto', 'Compra actual', 'Compra actual', 15000, 0, 15000, ?, 'uncategorized')
            """,
            ("2026-11-05", "2026-11", "2026-11", c1),
        )
        proj_after = build_installment_projections(conn, reference_cycle="2026-12", months_ahead=3, scenario="plan")
        proj_before = build_installment_projections(conn, reference_cycle="2026-10", months_ahead=3, scenario="plan")

    for proj in (proj_after, proj_before):
        by_card = {c["credit_card_id"]: c for c in proj["by_card"]}
        assert by_card[c1]["current_cycle_1c"] == 15000
        assert c2 not in by_card or by_card[c2]["current_cycle_1c"] == 0


def test_amount_range_rules_split_same_merchant(client: TestClient):
    cats = {c["name"]: c for c in client.get("/api/categories").json()}
    auto_cat = cats["Auto"]
    bencina_sub = next(s for s in auto_cat["subcategories"] if s["name"] == "Bencina")
    fast_cat = cats["Comida rápida"]
    pronto_sub = next(s for s in fast_cat["subcategories"] if s["name"] == "Pronto")

    r1 = client.post(
        "/api/rules",
        json={
            "pattern": "MUEVO COPEC",
            "tx_type": "gasto",
            "category_id": fast_cat["id"],
            "subcategory_id": pronto_sub["id"],
            "max_amount": 15000,
            "priority": 45,
        },
    )
    r2 = client.post(
        "/api/rules",
        json={
            "pattern": "MUEVO COPEC",
            "tx_type": "gasto",
            "category_id": auto_cat["id"],
            "subcategory_id": bencina_sub["id"],
            "min_amount": 15001,
            "priority": 45,
        },
    )
    assert r1.status_code == 200 and r2.status_code == 200

    lines = [
        "28 de noviembre de",
        "2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/11/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "14/11/2026 COMPRA MUEVO COPEC Titular $3.890 0 $3.890",
        "14/11/2026 COMPRA MUEVO COPEC Titular $35.000 0 $35.000",
    ]
    stmt = parse_falabella_lines(lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        res = client.post("/api/uploads/pdf", files={"file": ("copec.pdf", b"%PDF-1.4", "application/pdf")})
    assert res.status_code == 200

    txs = {t["valor_cuota"]: t for t in client.get("/api/transactions?month=2026-11").json()["items"]}
    assert txs[3890]["category_name"] == "Comida rápida"
    assert txs[3890]["subcategory_name"] == "Pronto"
    assert txs[35000]["category_name"] == "Auto"
    assert txs[35000]["subcategory_name"] == "Bencina"


def test_parse_stale_falabella_header_uses_real_month_and_skips_anulado():
    sep_lines = [
        "29 de noviembre de",
        "2026",
        "Detalle de Movimientos",
        "Tarjeta CMR",
        "Número de tarjeta ******0000",
        "Periodo de Facturación 30/09/2026 al 29/10/2026",
        "Listado de movimientos facturados",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "28/09/2026 CUOTIFICACION mytrip_0000000001 Adicional $832.925 6 $158.421",
        "27/09/2026 COMPRA PIZZA DI NAPOLI Titular $6028 0 $6028",
        "30/08/2026 ANULADO / COMPRA",
        "mytrip_0000000001 Adicional $832.925 0 $832.925",
    ]
    stmt = parse_falabella_lines(sep_lines)
    assert stmt.billing_cycle == "2026-09"
    assert len(stmt.transactions) == 2
    assert all(t.billing_cycle == "2026-09" for t in stmt.transactions)
    assert not any("ANULADO" in t.description_raw.upper() for t in stmt.transactions)


def test_sync_variable_expenses_includes_all_classified_months_and_late_start(tmp_path: Path):
    from app.db import get_conn, init_db
    from app.projections import sync_variable_expenses_from_history
    from app.seed_data import seed_initial_data

    db_file = tmp_path / "test_vars.db"
    init_db(db_file)
    seed_initial_data(db_file)

    with get_conn(db_file) as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        if "Viajes / Vacaciones" not in cats:
            cats["Viajes / Vacaciones"] = conn.execute(
                "INSERT INTO categories (name, color) VALUES ('Viajes / Vacaciones', '#0ea5e9')"
            ).lastrowid
        # 2026-01 sin categorizar -> no debe entrar al histórico
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                tx_type, category_id, categorized_by
            ) VALUES ('t_jan', 'credit_cmr', '2026-01-10', '2026-01', '2026-01', 'X', 'X', 50000, 0, 50000, 'gasto', NULL, 'uncategorized')
            """
        )
        # Alimentación desde Feb a Jul (6 meses: 2026-02 .. 2026-07)
        for i, ym in enumerate(["2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07"], start=1):
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                    tx_type, category_id, categorized_by
                ) VALUES (?, 'credit_cmr', ?, ?, ?, 'JUMBO', 'JUMBO', 100000, 0, 100000, 'gasto', ?, 'rule')
                """,
                (f"t_alim_{i}", f"{ym}-10", ym, ym, cats["Alimentación"]),
            )
        # Mascotas recién desde Abr a Jul (4 meses: 40.000/mes -> promedio debe ser 40.000, no 26.667)
        for i, ym in enumerate(["2026-04", "2026-05", "2026-06", "2026-07"], start=1):
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                    tx_type, category_id, categorized_by
                ) VALUES (?, 'credit_cmr', ?, ?, ?, 'PET', 'PET', 40000, 0, 40000, 'gasto', ?, 'manual')
                """,
                (f"t_masc_{i}", f"{ym}-12", ym, ym, cats["Mascotas"]),
            )
        # Viajes puntual en Abril y vacaciones invierno en Julio
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                tx_type, category_id, categorized_by
            ) VALUES ('t_viaje_abr', 'credit_cmr', '2026-04-05', '2026-04', '2026-04', 'CARIBE', 'CARIBE', 800000, 0, 800000, 'gasto', ?, 'manual')
            """,
            (cats["Viajes / Vacaciones"],),
        )
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                tx_type, category_id, categorized_by
            ) VALUES ('t_viaje_jul', 'credit_cmr', '2026-07-15', '2026-07', '2026-07', 'SKI', 'SKI', 200000, 0, 200000, 'gasto', ?, 'manual')
            """,
            (cats["Viajes / Vacaciones"],),
        )
        psico_sub = conn.execute(
            "SELECT id FROM subcategories WHERE category_id = ? AND name = 'Psicólogo'",
            (cats["Salud"],),
        ).fetchone()
        psico_sub_id = psico_sub["id"] if psico_sub else conn.execute(
            "INSERT INTO subcategories (category_id, name) VALUES (?, 'Psicólogo')",
            (cats["Salud"],),
        ).lastrowid
        # Psicologo en gastos fijos vinculado -> debe excluirse la subcategoria del variable Salud
        conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, category_id, subcategory_id) VALUES ('Psicologo', 46600, 'expense', 1, ?, ?)",
            (cats["Salud"], psico_sub_id),
        )
        farm_sub_id = conn.execute(
            "SELECT id FROM subcategories WHERE category_id = ? AND name = 'Farmacia'",
            (cats["Salud"],),
        ).fetchone()["id"]
        for i, ym in enumerate(["2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07"], start=1):
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                    tx_type, category_id, subcategory_id, categorized_by
                ) VALUES (?, 'credit_cmr', ?, ?, ?, 'PSICO', 'PSICO', 80000, 0, 80000, 'gasto', ?, ?, 'manual')
                """,
                (f"t_psico_{i}", f"{ym}-10", ym, ym, cats["Salud"], psico_sub_id),
            )
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                    tx_type, category_id, subcategory_id, categorized_by
                ) VALUES (?, 'credit_cmr', ?, ?, ?, 'FARM', 'FARM', 60000, 0, 60000, 'gasto', ?, ?, 'rule')
                """,
                (f"t_farm_{i}", f"{ym}-11", ym, ym, cats["Salud"], farm_sub_id),
            )

        synced = sync_variable_expenses_from_history(conn, reference_cycle="2026-07")
        items = {it["name"]: it for it in synced}

    assert items["Alimentación"]["amount"] == 100000
    assert "6 meses: Feb-Jul" in items["Alimentación"]["notes"]

    assert items["Mascotas"]["amount"] == 40000
    assert "4 meses: Abr-Jul" in items["Mascotas"]["notes"]

    assert items["Salud"]["amount"] == 60000
    assert "Vacaciones Invierno" not in items


def test_phases_1_to_4_scenarios_cae_networth_pacing_and_suggestions(tmp_path: Path):
    from datetime import date
    from app.analytics import compute_month_pacing, compute_net_worth, suggest_rules_from_manual
    from app.db import backup_database, get_conn, init_db
    from app.migrations import migrate
    from app.projections import build_installment_projections, estimate_installment_financing
    from app.seed_data import seed_initial_data

    db_file = tmp_path / "test_full.db"
    init_db(db_file)
    seed_initial_data(db_file)

    # Insertar movimientos que ejercitan migración v2, cuotas CAE, terceros pass-through y sugerencias
    with get_conn(db_file) as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, is_income, cuotas_pendientes, valor_cuota,
                tx_type, category_id, categorized_by
            ) VALUES
            ('fint_out', 'debit_checking', '2026-10-02', '2026-10', '2026-10', 'Transf. para Fintual AGF', 'Transf. para Fintual AGF', 500000, 0, 0, 500000, 'transferencia', NULL, 'rule'),
            ('self_in', 'debit_checking', '2026-10-03', '2026-10', '2026-10', 'Transf. de Juan Perez', 'Transf. de Juan Perez', 1000000, 1, 0, 1000000, 'traspaso_propio', NULL, 'manual'),
            ('arr_1', 'debit_checking', '2026-10-04', '2026-10', '2026-10', 'Transf. para Arriendo Depto', 'Transf. para Arriendo Depto', 550000, 0, 0, 550000, 'gasto', NULL, 'manual'),
            ('fam_1', 'debit_checking', '2026-10-05', '2026-10', '2026-10', 'Transf. para Familiar Demo', 'Transf. para Familiar Demo', 200000, 0, 0, 200000, 'gasto', NULL, 'manual'),
            ('cuot_int', 'credit_cmr', '2026-10-10', '2026-10', '2026-11', 'CUOTIFICACION AIRBNB *', 'CUOTIFICACION AIRBNB *', 354470, 0, 3, 128557, 'gasto', ?, 'manual'),
            ('cuot_zero', 'credit_cmr', '2026-10-11', '2026-10', '2026-11', 'COMPRA CUOTAS SIN INTERES MP', 'COMPRA CUOTAS SIN INTERES MP', 129990, 0, 3, 43330, 'gasto', ?, 'manual'),
            ('cuot_3rd', 'credit_cmr', '2026-10-12', '2026-10', '2026-11', 'AVANCE EN CUOTAS', 'AVANCE EN CUOTAS', 300000, 0, 3, 100000, 'terceros', NULL, 'manual'),
            ('man_1', 'credit_cmr', '2026-10-15', '2026-10', '2026-10', 'CAFE FAVORITO SPA', 'CAFE FAVORITO SPA', 5500, 0, 0, 5500, 'gasto', ?, 'manual'),
            ('man_2', 'credit_cmr', '2026-10-20', '2026-10', '2026-10', 'CAFE FAVORITO SPA', 'CAFE FAVORITO SPA', 6200, 0, 0, 6200, 'gasto', ?, 'manual')
            """,
            (cats["Otros"], cats["Otros"], cats["Comida rápida"], cats["Comida rápida"]),
        )
        conn.execute(
            "UPDATE transactions SET saldo = 1500000 WHERE dedup_key = 'fam_1'"
        )

    # Ejecutar migración v2 (incluye backup automático)
    migrate(db_file)

    with get_conn(db_file) as conn:
        tx_map = {r["dedup_key"]: dict(r) for r in conn.execute("SELECT * FROM transactions").fetchall()}
        assert tx_map["fint_out"]["tx_type"] == "ahorro_inversion"
        assert conn.execute("SELECT 1 FROM categories WHERE name = 'Arriendo'").fetchone() is not None
        assert conn.execute("SELECT 1 FROM rules WHERE pattern = 'FINTUAL AGF'").fetchone() is not None

        # Verificar proyecciones: Terceros NO infla total_income, escenarios Plan vs History funcionan sin mutar BD
        conn.execute("DELETE FROM fixed_expenses WHERE entry_type = 'variable'")
        conn.execute("INSERT INTO fixed_expenses (name, amount, entry_type, is_active) VALUES ('Plan Meta', 500000, 'variable', 1)")
        proj_plan = build_installment_projections(conn, reference_cycle="2026-11", months_ahead=3, scenario="plan")
        proj_hist = build_installment_projections(conn, reference_cycle="2026-11", months_ahead=3, scenario="history")

        dec_plan = proj_plan["months"][0]
        assert dec_plan["third_party_total"] == 100000
        assert dec_plan["total_income"] == dec_plan["fixed_income_total"] + dec_plan["partner_income"]
        assert dec_plan["total_income"] - (dec_plan["fixed_total"] + dec_plan["own_total"] + dec_plan["variable_total"]) == dec_plan["projected_balance"]
        assert proj_plan["scenario"] == "plan"
        assert proj_hist["scenario"] == "history"
        # Plan sigue intacto en BD tras consultar history
        assert conn.execute("SELECT amount FROM fixed_expenses WHERE entry_type='variable'").fetchone()[0] == 500000

        # Verificar cálculo CAE / financiamiento
        fin_int = estimate_installment_financing(354470, 128557, 3, "CUOTIFICACION AIRBNB *", 3)
        assert fin_int["has_interest"] is True
        assert fin_int["interest_total"] == 31201
        assert fin_int["estimated_cae_pct"] > 45.0

        fin_zero = estimate_installment_financing(129990, 43330, 3, "COMPRA CUOTAS SIN INTERES MP", 3)
        assert fin_zero["has_interest"] is False
        assert fin_zero["interest_total"] == 0
        assert fin_zero["estimated_cae_pct"] == 0.0

        # Verificar Patrimonio Neto
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('investment_balance_fintual', '2000000')")
        nw = compute_net_worth(conn)
        assert nw["assets"]["debit_balance"] == 1500000
        assert nw["assets"]["fintual_balance"] == 2000000
        assert nw["assets"]["liquid_cash"] == 3500000
        assert nw["assets"]["third_party_receivable"] == 300000
        assert nw["liabilities"]["own_installments_debt"] == 3 * (128557 + 43330)
        assert nw["liabilities"]["current_cycle_due"] >= 0
        assert nw["assets"]["net_liquid_cash"] == nw["assets"]["liquid_cash"] - nw["liabilities"]["current_cycle_due"]
        assert nw["assets"]["emergency_liquid_cash"] == max(0, nw["assets"]["net_liquid_cash"])
        assert nw["emergency_months"] == round(nw["assets"]["emergency_liquid_cash"] / nw["monthly_base_burn"], 2)
        assert nw["emergency_months"] > 0

        # Verificar sugeridor de reglas desde manuales
        suggs = suggest_rules_from_manual(conn, min_count=2)
        assert any(s["pattern"] == "CAFE FAVORITO SPA" and s["count"] == 2 for s in suggs)

    # Verificar Pacing diario
    p_cur = compute_month_pacing("2026-11", today=date(2026, 11, 15))
    assert p_cur is not None and p_cur["elapsed_pct"] == 50.0 and p_cur["can_project"] is True
    assert compute_month_pacing("2026-10", today=date(2026, 11, 15)) is None

    # Verificar backup rotativo
    bkp = backup_database(db_file, reason="unit_test", keep=3)
    assert bkp is not None and bkp.exists()


def test_cmr_pending_star_to_settled_reconciliation_prevents_duplicates(client: TestClient):
    """Re-subir PDF actualizado del mismo ciclo reconcilia pendientes (* y 'COMPRA') sin duplicar ni perder categorías."""
    cats = {c["name"]: c for c in client.get("/api/categories").json()}
    masc_cat = cats["Mascotas"]
    entret_cat = cats["Otros"]

    first_pdf_lines = [
        "30 de noviembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "30/11/2026 COMPRA Titular $13.431 0 $13.431",
        "29/11/2026 COMPRA UNIMARC CENTRO* Titular $5.921 0 $5.921",
        "28/11/2026 COMPRA SUPERZOO COSTANERA CEN* Adicional $26.990 0 $26.990",
        "28/11/2026 COMPRA TEATRO CAUPOLICAN* Titular $8.000 0 $8.000",
        "27/11/2026 COMPRA DL*GOOGLE YOUTUBE* Titular $5.400 0 $5.400",
        "27/11/2026 COMPRA PedidosYa*Propina* Titular $800 0 $800",
    ]
    stmt1 = parse_falabella_lines(first_pdf_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt1):
        r1 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12.pdf", b"%PDF-1.4", "application/pdf")})
    assert r1.status_code == 200
    assert r1.json()["inserted_rows"] == 6

    # Categorizar manualmente dos compras aún pendientes (*)
    txs1 = client.get("/api/transactions?month=2026-12").json()["items"]
    superzoo = next(t for t in txs1 if "SUPERZOO" in t["description_raw"])
    teatro = next(t for t in txs1 if "TEATRO CAUPOLICAN" in t["description_raw"])
    assert client.patch(f"/api/transactions/{superzoo['id']}", json={"category_id": masc_cat["id"]}).status_code == 200
    assert client.patch(f"/api/transactions/{teatro['id']}", json={"category_id": entret_cat["id"]}).status_code == 200

    # Segundo PDF al día siguiente:
    # - 5 pendientes se confirman (sin '*', PedidosYa cambia fecha +1 día, SUPERZOO trunca 'N', 'COMPRA' toma comercio real)
    # - 1 sigue pendiente igual (UNIMARC 29/11 -> skip)
    # - 2 propinas nuevas el 29/11 (deben insertarse sin chocar con la del 27/11 -> 28/11)
    second_pdf_lines = [
        "1 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "01/12/2026 COMPRA UNIMARC CENTRO Titular $13.431 0 $13.431",
        "29/11/2026 COMPRA PedidosYa*Propina* Titular $800 0 $800",
        "29/11/2026 COMPRA PedidosYa*Propina* Titular $800 0 $800",
        "29/11/2026 COMPRA UNIMARC CENTRO* Titular $5.921 0 $5.921",
        "28/11/2026 COMPRA SUPERZOO COSTANERA CE Adicional $26.990 0 $26.990",
        "28/11/2026 COMPRA TEATRO CAUPOLICAN Titular $8.000 0 $8.000",
        "28/11/2026 COMPRA PedidosYa*Propina Titular $800 0 $800",
        "27/11/2026 COMPRA DL*GOOGLE YOUTUBE Titular $5.400 0 $5.400",
    ]
    stmt2 = parse_falabella_lines(second_pdf_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt2):
        r2 = client.post("/api/uploads/pdf", files={"file": ("Diciembre.pdf", b"%PDF-1.4", "application/pdf")})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["inserted_rows"] == 2
    assert d2["updated_rows"] == 5
    assert d2["skipped_rows"] == 1

    txs2 = client.get("/api/transactions?month=2026-12").json()["items"]
    assert len(txs2) == 8

    # Verificar que se conservaron categorías manuales y se actualizaron descripciones/fechas
    sz_after = next(t for t in txs2 if t["id"] == superzoo["id"])
    assert sz_after["description_raw"] == "COMPRA SUPERZOO COSTANERA CE"
    assert sz_after["category_id"] == masc_cat["id"]
    assert sz_after["categorized_by"] == "manual"

    te_after = next(t for t in txs2 if t["id"] == teatro["id"])
    assert te_after["description_raw"] == "COMPRA TEATRO CAUPOLICAN"
    assert te_after["category_id"] == entret_cat["id"]
    assert te_after["categorized_by"] == "manual"

    # La compra genérica 'COMPRA' de $13.431 quedó actualizada y auto-categorizada por regla de UNIMARC
    unimarc_upgraded = next(t for t in txs2 if t["monto"] == 13431)
    assert unimarc_upgraded["description_raw"] == "COMPRA UNIMARC CENTRO"
    assert unimarc_upgraded["purchase_date"] == "2026-12-01"
    assert unimarc_upgraded["category_name"] == "Alimentación"

    # Las 3 propinas de $800 existen sin duplicados (1 confirmada el 28/11 + 2 pendientes el 29/11)
    propinas = [t for t in txs2 if "Propina" in t["description_raw"]]
    assert len(propinas) == 3
    assert sorted(t["purchase_date"] for t in propinas) == ["2026-11-28", "2026-11-29", "2026-11-29"]

    # Re-subir el PDF antiguo (con '*') no debe duplicar ni sobrescribir las filas ya confirmadas
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt1):
        r3 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12-viejo.pdf", b"%PDF-1.4", "application/pdf")})
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["inserted_rows"] == 0
    assert d3["updated_rows"] == 0
    assert d3["skipped_rows"] == 6
    assert len(client.get("/api/transactions?month=2026-12").json()["items"]) == 8


def test_import_fixed_expenses_pending_items_marks_already_paid(client: TestClient):
    """Importar gastos fijos a Por Pagar detecta los ya pagados en el mes y evita duplicados."""
    from app.db import get_conn

    # Limpiar pending_items precargados y gastos fijos para prueba controlada
    with get_conn() as conn:
        conn.execute("DELETE FROM pending_items")
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('pending_auto_seeded:2026-12', '1')"
        )
    for fx in client.get("/api/fixed-expenses").json():
        if fx["entry_type"] == "expense":
            client.delete(f"/api/fixed-expenses/{fx['id']}")

    client.post("/api/fixed-expenses", json={"name": "Arriendo", "amount": 550000, "entry_type": "expense", "notes": "Depto"})
    client.post("/api/fixed-expenses", json={"name": "CAE", "amount": 250000, "entry_type": "expense", "notes": "Tesorería"})
    client.post("/api/fixed-expenses", json={"name": "Entel", "amount": 16990, "entry_type": "expense"})
    client.post("/api/fixed-expenses", json={"name": "Gemini", "amount": 5400, "entry_type": "expense"})
    client.post("/api/fixed-expenses", json={"name": "Patente", "amount": 80000, "entry_type": "expense", "active_months": "3"})

    # Simular que CAE (TGR) y Entel ya se pagaron en 2026-12, y YouTube ($5.400) NO debe marcar Gemini
    lines = [
        "1 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "30/11/2026 COMPRA MERPAGO*ENTELPCSMOVIL* Titular $16.990 0 $16.990",
        "29/11/2026 COMPRA TGR* Titular $250.000 0 $250.000",
        "27/11/2026 COMPRA DL*GOOGLE YOUTUBE Titular $5.400 0 $5.400",
    ]
    stmt = parse_falabella_lines(lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        assert client.post("/api/uploads/pdf", files={"file": ("dic.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 200

    res = client.post("/api/pending-items/import-fixed-expenses?month=2026-12")
    assert res.status_code == 200
    d = res.json()
    assert d["inserted"] == 4  # Patente (solo marzo) excluida
    assert d["already_paid"] == 2  # CAE y Entel

    pend = client.get("/api/pending-items?month=2026-12").json()
    by_name = {it["name"]: it for it in pend["items"] if it["direction"] == "payable"}
    assert by_name["Arriendo"]["is_done"] == 0
    assert by_name["Gemini"]["is_done"] == 0
    assert by_name["CAE"]["is_done"] == 1
    assert by_name["Entel"]["is_done"] == 1
    assert pend["payable_total"] == 550000 + 5400

    # Re-ejecutar no duplica
    res2 = client.post("/api/pending-items/import-fixed-expenses?month=2026-12").json()
    assert res2["inserted"] == 0


def test_third_party_summary_and_plan_propagation(client: TestClient):
    """Resumen por persona de cuotas de terceros y propagación de responsable al plan completo."""
    # Cargar el mismo plan en dos ciclos (Nov y Dic) con leve ajuste de redondeo (+5 en última cuota)
    nov_lines = [
        "1 de noviembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/11/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "03/01/2026 AVANCE EN CUOTAS TRANSFERENCIAS Titular $300.000 2 $29.240",
        "08/10/2026 EN CUOTAS FALABELLA.COM Titular $200.000 5 $44.585",
    ]
    dec_lines = [
        "1 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "03/01/2026 AVANCE EN CUOTAS TRANSFERENCIAS Titular $300.000 1 $29.245",
        "07/10/2026 AVANCE EN CUOTAS TRANSFERENCIAS Titular $1.200.000 13 $112.890",
        "08/10/2026 EN CUOTAS FALABELLA.COM Titular $200.000 4 $44.585",
    ]
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=parse_falabella_lines(nov_lines)):
        assert client.post("/api/uploads/pdf", files={"file": ("nov.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 200
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=parse_falabella_lines(dec_lines)):
        assert client.post("/api/uploads/pdf", files={"file": ("dic.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 200

    dec_txs = client.get("/api/transactions?month=2026-12").json()["items"]
    av_final = next(t for t in dec_txs if t["valor_cuota"] == 29245)
    fal_tx = next(t for t in dec_txs if "FALABELLA" in t["description_clean"])

    # Asignar responsable "Familiar" al avance final con propagate_plan=True -> actualiza ciclo Nov también
    r_patch1 = client.patch(
        f"/api/transactions/{av_final['id']}",
        json={"tx_type": "terceros", "third_party_name": "Familiar", "propagate_plan": True},
    )
    assert r_patch1.status_code == 200
    assert r_patch1.json()["propagated_count"] == 1

    # Verificar que la fila de Nov heredó "Familiar"
    nov_txs = client.get("/api/transactions?month=2026-11").json()["items"]
    av_nov = next(t for t in nov_txs if t["valor_cuota"] == 29240)
    assert av_nov["third_party_name"] == "Familiar"

    # Marcar Falabella como terceros de "familiar " (variación mayúscula/espacio) -> debe agruparse junto a "Familiar"
    r_patch2 = client.patch(
        f"/api/transactions/{fal_tx['id']}",
        json={"tx_type": "terceros", "third_party_name": "  familiar ", "propagate_plan": True},
    )
    assert r_patch2.status_code == 200
    assert r_patch2.json()["propagated_count"] == 1

    # Consultar proyecciones con referencia 2026-12
    proj = client.get("/api/projections?reference_cycle=2026-12&months_ahead=6").json()
    summary = {s["name"].lower(): s for s in proj["third_party_summary"]}

    # "Familiar" agrupa ambos planes: en 2026-12 cobra 29245 + 44585 = 73830; en 2027-01 solo 44585 (el avance terminó en Dic)
    assert "familiar" in summary
    fam = summary["familiar"]
    assert fam["count"] == 2
    assert fam["current_cycle_amount"] == 29245 + 44585
    assert fam["next_cycle_amount"] == 44585
    assert fam["total_remaining"] == 29245 + 44585 * 4
    assert fam["is_unassigned"] is False

    # El avance grande sigue con "Avance por cobrar" -> marcado como is_unassigned=True
    assert "avance por cobrar" in summary
    unassigned = summary["avance por cobrar"]
    assert unassigned["count"] == 1
    assert unassigned["current_cycle_amount"] == 112890
    assert unassigned["next_cycle_amount"] == 112890
    assert unassigned["is_unassigned"] is True


def test_history_excludes_current_month_from_avg_and_dedups_compra_total(client: TestClient):
    """El promedio histórico excluye el mes actual en curso y Compra Total no duplica cuotas entre ciclos."""
    from datetime import datetime as _dt
    from app.db import get_conn

    cur_ym = _dt.now().strftime("%Y-%m")
    cur_yr, cur_mo = map(int, cur_ym.split("-"))
    # Dos meses cerrados anteriores + el mes actual en curso
    m1_tot = cur_yr * 12 + (cur_mo - 1) - 2
    m2_tot = cur_yr * 12 + (cur_mo - 1) - 1
    m1 = f"{m1_tot // 12:04d}-{(m1_tot % 12) + 1:02d}"
    m2 = f"{m2_tot // 12:04d}-{(m2_tot % 12) + 1:02d}"

    with get_conn() as conn:
        # Compra en 3 cuotas ($300.000 total, $100.000/cuota) que aparece en m1, m2 y cur_ym
        # + 1 compra normal en cada mes
        conn.executemany(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, valor_cuota,
                cuotas_pendientes, tx_type, categorized_by
            ) VALUES (?, 'credit_cmr', ?, ?, ?, ?, ?, 'Titular', ?, ?, ?, 'gasto', 'manual')
            """,
            [
                ("inst_m1", f"{m1}-10", m1, m1, "COMPRA CUOTAS TV", "COMPRA CUOTAS TV", 300000, 100000, 3),
                ("inst_m2", f"{m1}-10", m1, m2, "COMPRA CUOTAS TV", "COMPRA CUOTAS TV", 300000, 100000, 2),
                ("inst_cur", f"{m1}-10", m1, cur_ym, "COMPRA CUOTAS TV", "COMPRA CUOTAS TV", 300000, 100000, 1),
                ("reg_m1", f"{m1}-15", m1, m1, "JUMBO", "JUMBO", 50000, 50000, 0),
                ("reg_m2", f"{m2}-15", m2, m2, "JUMBO", "JUMBO", 70000, 70000, 0),
                ("reg_cur", f"{cur_ym}-01", cur_ym, cur_ym, "CAFE", "CAFE", 5000, 5000, 0),
            ],
        )

    # 1) Valor Cuota: m1=150k, m2=170k, cur=105k -> promedio solo de meses cerrados (m1, m2) = 160k
    mat_cuota = client.get("/api/analytics/category-matrix?amount_mode=valor_cuota").json()
    assert mat_cuota["closed_months"] == [m1, m2]
    assert mat_cuota["partial_months"] == [cur_ym]
    assert mat_cuota["month_totals"][m1] == 150000
    assert mat_cuota["month_totals"][m2] == 170000
    assert mat_cuota["month_totals"][cur_ym] == 105000
    assert mat_cuota["avg_total"] == 160000

    # 2) Compra Total (monto): la TV de $300k solo cuenta en m1 (no se repite en m2 ni cur_ym)
    mat_monto = client.get("/api/analytics/category-matrix?amount_mode=monto").json()
    assert mat_monto["month_totals"][m1] == 350000
    assert mat_monto["month_totals"][m2] == 70000
    assert mat_monto["month_totals"][cur_ym] == 5000
    assert mat_monto["avg_total"] == 210000

    # Mismo resultado consistente en /api/analytics/summary?amount_mode=monto
    sum_monto = client.get(f"/api/analytics/summary?month={m2}&amount_mode=monto").json()
    hist_by_m = {h["month"]: h["own_spent"] for h in sum_monto["monthly_history"]}
    assert hist_by_m[m1] == 350000
    assert hist_by_m[m2] == 70000
    assert hist_by_m[cur_ym] == 5000
    assert sum_monto["kpis"]["own_spent"] == 70000

    # El mes siguiente al actual siempre está disponible en available_months de Resumen
    next_tot = cur_yr * 12 + (cur_mo - 1) + 1
    next_ym = f"{next_tot // 12:04d}-{(next_tot % 12) + 1:02d}"
    sum_default = client.get("/api/analytics/summary").json()
    assert next_ym in sum_default["available_months"]
    assert sum_default["selected_month"] == cur_ym


def test_auto_seed_next_month_pending_items_and_grouping(client: TestClient):
    """Al abrir Resumen o cambiar de mes, se crean automáticamente Por Pagar y Por Cobrar del mes siguiente sin re-crear borrados."""
    from datetime import datetime as _dt
    from app.db import get_conn
    from app.projections import add_months

    cur_ym = _dt.now().strftime("%Y-%m")
    next_ym = add_months(cur_ym, 1)

    # Limpiar fixed_expenses de prueba y crear 2 gastos fijos + 1 cobro recurrente tipo suscripción
    for fx in client.get("/api/fixed-expenses").json():
        if fx["entry_type"] == "expense":
            client.delete(f"/api/fixed-expenses/{fx['id']}")
    client.post("/api/fixed-expenses", json={"name": "Arriendo", "amount": 700000, "entry_type": "expense"})
    client.post("/api/fixed-expenses", json={"name": "Entel", "amount": 17000, "entry_type": "expense"})
    client.post("/api/fixed-expenses", json={"name": "TNT premium", "amount": 5142, "entry_type": "income"})

    # Insertar cuotas de terceros vigentes en cur_ym y next_ym (incluyendo 2 de Familiar A con mismo monto)
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, valor_cuota,
                cuotas_pendientes, tx_type, third_party_name, categorized_by
            ) VALUES (?, 'credit_cmr', ?, ?, ?, 'AVANCE EN CUOTAS', 'AVANCE EN CUOTAS', 'Titular', ?, ?, ?, 'terceros', ?, 'manual')
            """,
            [
                ("tp_s1", f"{cur_ym}-01", cur_ym, cur_ym, 200000, 29509, 5, "Familiar A"),
                ("tp_s2", f"{cur_ym}-02", cur_ym, cur_ym, 210000, 29509, 6, "Familiar A"),
                ("tp_c1", f"{cur_ym}-03", cur_ym, cur_ym, 1300000, 112890, 12, "Amigo B"),
                ("tp_v1", f"{cur_ym}-04", cur_ym, cur_ym, 300000, 29245, 1, "Familiar C"),  # termina en cur_ym
            ],
        )

    # Al sembrar explícitamente vía POST /api/pending-items/seed (no en GET), crea Por Pagar y Por Cobrar de next_ym
    seed_res = client.post("/api/pending-items/seed")
    assert seed_res.status_code == 200
    assert next_ym in seed_res.json()["seeded_months"]
    summary = client.get("/api/analytics/summary").json()
    assert next_ym in summary["available_months"]

    pend = client.get(f"/api/pending-items?month={next_ym}").json()
    payables = {it["name"]: it for it in pend["items"] if it["direction"] == "payable"}
    receivables = {it["name"]: it for it in pend["items"] if it["direction"] == "receivable"}

    assert set(payables.keys()) == {"Arriendo", "Entel"}
    assert payables["Arriendo"]["amount"] == 700000
    # En next_ym: Familiar A suma sus 2 cuotas (59.018), Amigo B (112.890), TNT premium (5.142); Sueldo/Aguinaldo y Familiar C (terminó) no aparecen
    assert set(receivables.keys()) == {"Familiar A", "Amigo B", "TNT premium"}
    assert receivables["Familiar A"]["amount"] == 29509 * 2
    assert receivables["Amigo B"]["amount"] == 112890
    assert receivables["TNT premium"]["amount"] == 5142

    # Si el usuario borra un ítem, volver a abrir Resumen/Pendientes NO lo vuelve a crear
    del_id = payables["Entel"]["id"]
    assert client.delete(f"/api/pending-items/{del_id}").status_code == 200
    client.get("/api/analytics/summary")
    pend_after = client.get(f"/api/pending-items?month={next_ym}").json()
    assert not any(it["name"] == "Entel" for it in pend_after["items"])


def test_audit_regression_fixes_dedup_networth_filters_and_rules(client: TestClient):
    """Regresión: dedup de cuotas hasta 35d, Patrimonio Neto con pasivo terceros, filtros tx_type, saldo débito multi-carga y edición de reglas."""
    from datetime import datetime as _dt
    from app.db import get_conn
    from app.projections import add_months, compute_variable_expenses_from_history

    cur_ym = _dt.now().strftime("%Y-%m")
    prev_ym = add_months(cur_ym, -1)
    prev2_ym = add_months(cur_ym, -2)

    cats = {c["name"]: c for c in client.get("/api/categories").json()}
    alim_id = cats["Alimentación"]["id"]
    otros_id = cats["Otros"]["id"]

    with get_conn() as conn:
        up1 = conn.execute("INSERT INTO uploads (filename, account_type) VALUES ('d1.pdf', 'debit_checking')").lastrowid
        up2 = conn.execute("INSERT INTO uploads (filename, account_type) VALUES ('d2.pdf', 'debit_checking')").lastrowid
        # 1) Mismo plan cuotificado con 27 días de diferencia entre ciclos (ej. compra 01 vs cuotificación 28)
        conn.executemany(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, valor_cuota,
                cuotas_pendientes, tx_type, category_id, third_party_name, categorized_by, upload_id, saldo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Titular', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("mytrip_old", "credit_cmr", f"{prev2_ym}-28", prev2_ym, prev2_ym, "CUOTIFICACION MYTRIP", "CUOTIFICACION MYTRIP", 832925, 158421, 5, "gasto", otros_id, None, "manual", None, None),
                ("mytrip_cur", "credit_cmr", f"{prev2_ym}-01", prev2_ym, cur_ym, "CUOTIFICACION MYTRIP", "CUOTIFICACION MYTRIP", 832925, 158421, 4, "gasto", otros_id, None, "manual", None, None),
                # Plan terceros para validar que se compense en Patrimonio Neto
                ("tp_plan", "credit_cmr", f"{prev_ym}-10", prev_ym, cur_ym, "AVANCE EN CUOTAS", "AVANCE EN CUOTAS", 300000, 100000, 3, "terceros", None, "Amigo B", "manual", None, None),
                # Gasto 1c en meses cerrados vs mes en curso (el mes en curso NO debe diluir promedio histórico)
                ("alim_closed2", "credit_cmr", f"{prev2_ym}-12", prev2_ym, prev2_ym, "JUMBO", "JUMBO", 200000, 200000, 0, "gasto", alim_id, None, "rule", None, None),
                ("alim_closed", "credit_cmr", f"{prev_ym}-12", prev_ym, prev_ym, "JUMBO", "JUMBO", 200000, 200000, 0, "gasto", alim_id, None, "rule", None, None),
                ("alim_partial", "credit_cmr", f"{cur_ym}-01", cur_ym, cur_ym, "JUMBO", "JUMBO", 10000, 10000, 0, "gasto", alim_id, None, "rule", None, None),
                # Movimientos ahorro_inversion y traspaso_propio para filtro GET /api/transactions
                ("sav_1", "debit_checking", f"{prev_ym}-05", prev_ym, prev_ym, "Transf. para Fintual AGF", "Transf. para Fintual AGF", 250000, 250000, 0, "ahorro_inversion", None, None, "rule", up1, 1000000),
                ("self_1", "debit_checking", f"{prev_ym}-05", prev_ym, prev_ym, "Transf. de 000000123456", "Transf. de 000000123456", 300000, 300000, 0, "traspaso_propio", None, None, "rule", up2, 1300000),
            ],
        )

        # Verificar que compute_variable_expenses_from_history excluye cur_ym (promedio = 200.000, no 105.000)
        hist_vars = {it["name"]: it["amount"] for it in compute_variable_expenses_from_history(conn, reference_cycle=cur_ym)}
        assert hist_vars["Alimentación"] == 200000

    # Verificar que active_plans deduplica mytrip (27 días diff) -> solo 2 planes activos (mytrip_cur + tp_plan)
    proj = client.get(f"/api/projections?reference_cycle={cur_ym}&months_ahead=6").json()
    assert len(proj["active_plans"]) == 2
    mytrip_plans = [p for p in proj["active_plans"] if "MYTRIP" in p["description"]]
    assert len(mytrip_plans) == 1
    assert mytrip_plans[0]["cuotas_pendientes"] == 4

    # Verificar Patrimonio Neto: debit_balance toma upload_id=2 (1.300.000), y terceros se compensa en activos y pasivos
    nw = client.get("/api/analytics/net-worth").json()
    assert nw["assets"]["debit_balance"] == 1300000
    assert nw["assets"]["third_party_receivable"] == 300000
    assert nw["liabilities"]["third_party_installments_debt"] == 300000
    assert nw["liabilities"]["own_installments_debt"] == 4 * 158421
    # Issue #153: sin pagos registrados, los 1c de prev2_ym (200000) y prev_ym (200000) siguen impagos
    billed_unpaid_1c = 200000 + 200000
    assert nw["liabilities"]["cmr_current_1c"] == 10000 + billed_unpaid_1c
    assert nw["liabilities"]["current_cycle_own_installments"] == 158421
    due = 10000 + 158421 + billed_unpaid_1c
    assert nw["liabilities"]["current_cycle_due"] == due
    assert nw["assets"]["net_liquid_cash"] == 1300000 - due
    assert nw["assets"]["emergency_liquid_cash"] == 1300000 - due
    assert nw["emergency_months"] == round(nw["assets"]["emergency_liquid_cash"] / nw["monthly_base_burn"], 2)
    assert nw["net_worth"] == 1300000 - (4 * 158421) - 10000 - billed_unpaid_1c
    liab = nw["liabilities"]
    assert liab["total_liabilities"] == (
        liab["own_installments_debt"] + liab["third_party_installments_debt"] + liab["cmr_current_1c"]
    )

    # Verificar filtros GET /api/transactions con ahorro_inversion y traspaso_propio (antes daba 422)
    r_sav = client.get("/api/transactions?tx_type=ahorro_inversion")
    assert r_sav.status_code == 200 and len(r_sav.json()["items"]) == 1
    r_self = client.get("/api/transactions?tx_type=traspaso_propio")
    assert r_self.status_code == 200 and len(r_self.json()["items"]) == 1

    # Verificar PATCH transaction: cambiar solo exclude_from_summary preserva categorized_by='rule'; cambiar a traspaso_propio limpia category_id
    alim_tx = next(t for t in client.get(f"/api/transactions?month={prev_ym}").json()["items"] if t["description_clean"] == "JUMBO")
    p_excl = client.patch(f"/api/transactions/{alim_tx['id']}", json={"exclude_from_summary": True}).json()["transaction"]
    assert p_excl["categorized_by"] == "rule"
    p_self = client.patch(f"/api/transactions/{alim_tx['id']}", json={"tx_type": "traspaso_propio"}).json()["transaction"]
    assert p_self["category_id"] is None and p_self["subcategory_id"] is None

    # Verificar PATCH /api/rules/{id} limpiando rango y cambiando tipo
    created_r = client.post("/api/rules", json={"pattern": "TEST_EDIT_RULE", "tx_type": "gasto", "category_id": otros_id, "min_amount": 5000, "priority": 30, "apply_now": False}).json()["rule"]
    edited_r = client.patch(
        f"/api/rules/{created_r['id']}",
        json={"tx_type": "traspaso_propio", "min_amount": None, "max_amount": None, "priority": 80},
    )
    assert edited_r.status_code == 200
    ed = edited_r.json()
    assert ed["tx_type"] == "traspaso_propio"
    assert ed["category_id"] is None
    assert ed["min_amount"] is None
    assert ed["priority"] == 80

    # Verificar que una transferencia saliente de débito sin regla entra como 'uncategorized'
    from app.debit_parser import DebitStatement, DebitTransaction

    deb_stmt = DebitStatement(
        statement_date=f"{cur_ym}-02",
        billing_cycle=cur_ym,
        account_number="10000000001",
        saldo_disponible=1250000,
        transactions=[
            DebitTransaction(
                dedup_key="deb_unmatched_trf",
                occurrence_index=1,
                purchase_date=f"{cur_ym}-02",
                purchase_month=cur_ym,
                billing_cycle=cur_ym,
                description_raw="Transf. para Clinica Vet Nueva",
                description_clean="Transf. para Clinica Vet Nueva",
                monto=45000,
                saldo=1250000,
                is_income=0,
                tx_type="transferencia",
            ),
        ],
    )
    with patch("app.routers.uploads.parse_falabella_debit_pdf", return_value=deb_stmt):
        up_res = client.post("/api/uploads/pdf/debit", files={"file": ("deb_trf.pdf", b"%PDF-1.4", "application/pdf")})
    assert up_res.status_code == 200
    assert up_res.json()["uncategorized_new"] == 1
    trf_rows = [t for t in client.get(f"/api/transactions?month={cur_ym}&account_type=debit_checking").json()["items"] if t["dedup_key"] == "deb_unmatched_trf"]
    assert len(trf_rows) == 1 and trf_rows[0]["categorized_by"] == "uncategorized"

    # Verificar que en un mes futuro sin PDF CMR cargado aún, summary expone cuotas CMR proyectadas
    next_ym = add_months(cur_ym, 1)
    sum_next = client.get(f"/api/analytics/summary?month={next_ym}").json()
    assert sum_next["kpis"]["credit_spent"] == 0
    assert sum_next["kpis"]["projected_cmr_own"] == 158421
    assert sum_next["kpis"]["projected_cmr_third_party"] == 100000
    assert sum_next["kpis"]["projected_cmr_total"] == 258421

    # Al cargar un movimiento manual 1-cuota CMR en ese mes futuro, las cuotas proyectadas se conservan
    client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": f"{next_ym}-01",
            "billing_cycle": next_ym,
            "description": "COMPRA TEST FUTURO",
            "monto": 12000,
            "tx_type": "gasto",
            "category_id": otros_id,
        },
    )
    sum_next_real = client.get(f"/api/analytics/summary?month={next_ym}").json()
    assert sum_next_real["kpis"]["credit_spent"] == 12000
    assert sum_next_real["kpis"]["projected_cmr_own"] == 158421
    assert sum_next_real["kpis"]["projected_cmr_third_party"] == 100000
    assert sum_next_real["kpis"]["projected_cmr_total"] == 258421

    # Al cargar un movimiento manual en cuotas en ese mes futuro, entra en credit_spent y NO se duplica en projected_cmr_total
    client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": f"{next_ym}-02",
            "billing_cycle": next_ym,
            "description": "COMPRA CUOTAS FUTURO",
            "monto": 90000,
            "cuotas_pendientes": 3,
            "valor_cuota": 30000,
            "tx_type": "gasto",
            "category_id": otros_id,
        },
    )
    sum_next_inst = client.get(f"/api/analytics/summary?month={next_ym}").json()
    assert sum_next_inst["kpis"]["credit_spent"] == 42000
    assert sum_next_inst["kpis"]["projected_cmr_own"] == 158421
    assert sum_next_inst["kpis"]["projected_cmr_third_party"] == 100000
    assert sum_next_inst["kpis"]["projected_cmr_total"] == 258421

    # Al subir el PDF real de estado de cuenta CMR para ese mes futuro, projected_cmr_total pasa a 0
    from app.parsers.base import ParsedStatement, ParsedTransaction

    cmr_next_stmt = ParsedStatement(
        statement_date=f"{next_ym}-20",
        next_billing_date=None,
        next_due_date=None,
        billing_cycle=next_ym,
        card_last4=None,
        transactions=[
            ParsedTransaction(
                purchase_date=f"{next_ym}-05",
                purchase_month=next_ym,
                billing_cycle=next_ym,
                description_raw="SUPERMERCADO ESTADO CUENTA",
                description_clean="SUPERMERCADO ESTADO CUENTA",
                titular_adicional="Titular",
                monto=50000,
                cuotas_pendientes=0,
                valor_cuota=50000,
                occurrence_index=1,
                dedup_key="cmr_next_stmt_1",
            )
        ],
    )
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=cmr_next_stmt):
        up_cmr_res = client.post(
            "/api/uploads/pdf",
            files={"file": ("cmr_next.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert up_cmr_res.status_code == 200
    sum_next_uploaded = client.get(f"/api/analytics/summary?month={next_ym}").json()
    assert sum_next_uploaded["kpis"]["projected_cmr_total"] == 0

    # Verificar arrastre de pendientes abiertos de meses anteriores al mes actual (cur_ym)
    with get_conn() as conn:
        conn.execute("DELETE FROM pending_items")
    prev_rec = client.post(
        "/api/pending-items",
        json={"month": prev_ym, "name": "Deuda Amigo", "amount": 37000, "direction": "receivable"},
    ).json()
    cur_rec = client.post(
        "/api/pending-items",
        json={"month": cur_ym, "name": "Cuota Familiar", "amount": 112890, "direction": "receivable"},
    ).json()
    pend_cur = client.get(f"/api/pending-items?month={cur_ym}").json()
    assert pend_cur["carryover_receivable_total"] == 37000
    assert pend_cur["receivable_total"] == 37000 + 112890
    assert any(it["id"] == prev_rec["id"] and it["is_carryover"] is True for it in pend_cur["items"])
    # Al marcarlo como completado en cur_ym, deja de sumar en cur_ym pero congela prev_ym
    patched = client.patch(
        f"/api/pending-items/{prev_rec['id']}",
        json={"is_done": True, "settled_month": cur_ym},
    ).json()
    assert patched["settled_month"] == cur_ym

    pend_cur_after = client.get(f"/api/pending-items?month={cur_ym}").json()
    assert pend_cur_after["carryover_receivable_total"] == 0
    assert pend_cur_after["receivable_total"] == 112890
    assert any(it["id"] == cur_rec["id"] for it in pend_cur_after["items"])
    # Sigue visible (tachado) en cur_ym para permitir deshacer si fue por error
    assert any(
        it["id"] == prev_rec["id"] and it["is_carryover"] is True and it["is_open_in_view"] is False
        for it in pend_cur_after["items"]
    )

    # El mes anterior (prev_ym) mantiene intacto su total por cobrar (neto congelado)
    pend_prev_after = client.get(f"/api/pending-items?month={prev_ym}").json()
    assert pend_prev_after["receivable_total"] == 37000
    assert any(
        it["id"] == prev_rec["id"] and it["is_open_in_view"] is True and it["settled_month"] == cur_ym
        for it in pend_prev_after["items"]
    )

    # Al desmarcarlo en cur_ym, vuelve a abrirse en cur_ym y borra settled_month
    reopened = client.patch(
        f"/api/pending-items/{prev_rec['id']}",
        json={"is_done": False, "settled_month": None},
    ).json()
    assert reopened["settled_month"] is None
    pend_cur_reopened = client.get(f"/api/pending-items?month={cur_ym}").json()
    assert pend_cur_reopened["carryover_receivable_total"] == 37000
    assert pend_cur_reopened["receivable_total"] == 37000 + 112890

    # Verificar separación 1-cuota vs cuotas en by_category, month_forecast y proyección unificada desde categories.monthly_budget
    mascotas_id = next(c["id"] for c in client.get("/api/categories").json() if c["name"] == "Mascotas")
    with get_conn() as conn:
        conn.execute("DELETE FROM fixed_expenses WHERE entry_type = 'variable'")
        conn.execute("UPDATE categories SET monthly_budget = 0 WHERE id != ?", (mascotas_id,))
        conn.execute("UPDATE categories SET monthly_budget = 45000 WHERE id = ?", (mascotas_id,))
    client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": f"{cur_ym}-01",
            "billing_cycle": cur_ym,
            "description": "SUPERZOO 1C",
            "monto": 20000,
            "cuotas_pendientes": 0,
            "valor_cuota": 20000,
            "tx_type": "gasto",
            "category_id": mascotas_id,
        },
    )
    client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": f"{prev_ym}-10",
            "billing_cycle": cur_ym,
            "description": "VET EN CUOTAS",
            "monto": 120000,
            "cuotas_pendientes": 2,
            "valor_cuota": 40000,
            "tx_type": "gasto",
            "category_id": mascotas_id,
        },
    )
    sum_cur = client.get(f"/api/analytics/summary?month={cur_ym}").json()
    masc_row = next(c for c in sum_cur["by_category"] if c["name"] == "Mascotas")
    assert masc_row["spent"] == 60000
    assert masc_row["spent_1c"] == 20000
    assert masc_row["spent_installments"] == 40000
    assert masc_row["spent_budget"] == 20000

    mf = sum_cur["month_forecast"]
    assert mf is not None
    assert mf["is_current_month"] is True
    assert mf["estimated_total"] == 45000
    assert mf["spent_total"] == 20000
    assert mf["remaining_total"] == 25000
    assert mf["days_remaining"] >= 1

    # Proyección Plan también lee directo el presupuesto base unificado (45.000)
    proj_unified = client.get(f"/api/projections?reference_cycle={cur_ym}&months_ahead=2&scenario=plan").json()
    assert proj_unified["active_variable_total"] == 45000
    assert proj_unified["months"][0]["variable_total"] == 45000

    # Verificar override de presupuesto solo para cur_ym sin tocar prev_ym ni el tope base
    ov_res = client.put(f"/api/budgets/{cur_ym}/{mascotas_id}", json={"budget": 30000})
    assert ov_res.status_code == 200 and ov_res.json()["has_monthly_override"] is True
    sum_cur_ov = client.get(f"/api/analytics/summary?month={cur_ym}").json()
    masc_cur_ov = next(c for c in sum_cur_ov["by_category"] if c["name"] == "Mascotas")
    assert masc_cur_ov["budget"] == 30000
    assert masc_cur_ov["base_budget"] == 45000
    assert masc_cur_ov["has_monthly_override"] is True
    assert sum_cur_ov["month_forecast"]["estimated_total"] == 30000
    assert sum_cur_ov["month_forecast"]["remaining_total"] == 10000

    # Mes anterior conserva su presupuesto base intacto
    sum_prev_ov = client.get(f"/api/analytics/summary?month={prev_ym}").json()
    masc_prev_ov = next(c for c in sum_prev_ov["by_category"] if c["name"] == "Mascotas")
    assert masc_prev_ov["budget"] == 45000
    assert masc_prev_ov["has_monthly_override"] is False

    # Al resetear el override vuelve al tope base
    assert client.delete(f"/api/budgets/{cur_ym}/{mascotas_id}").status_code == 200
    sum_cur_reset = client.get(f"/api/analytics/summary?month={cur_ym}").json()
    assert sum_cur_reset["month_forecast"]["estimated_total"] == 45000


def test_cmr_pending_reconciliation_handles_preauth_amount_adjustments(client: TestClient):
    """Reconcilia compras pendientes (*) cuyo monto ajusta al confirmarse (Uber, Red Movilidad) sin falsos positivos."""
    cats = {c["name"]: c for c in client.get("/api/categories").json()}
    trans_cat = cats["Transporte"]

    first_pdf_lines = [
        "05 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "03/12/2026 COMPRA UBER* Titular $16.498 0 $16.498",
        "03/12/2026 COMPRA UBER* Titular $7.694 0 $7.694",
        "03/12/2026 COMPRA Red Movilidad Santiago* Titular $700 0 $700",
        "02/12/2026 COMPRA Red Movilidad Santiago* Titular $700 0 $700",
    ]
    stmt1 = parse_falabella_lines(first_pdf_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt1):
        r1 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12-05.pdf", b"%PDF-1.4", "application/pdf")})
    assert r1.status_code == 200
    assert r1.json()["inserted_rows"] == 4

    # Categorizar manualmente el Uber de $16.498 para verificar que se conserva la categoría al actualizar monto
    txs1 = client.get("/api/transactions?month=2026-12").json()["items"]
    uber_big = next(t for t in txs1 if t["monto"] == 16498)
    assert client.patch(f"/api/transactions/{uber_big['id']}", json={"category_id": trans_cat["id"]}).status_code == 200

    # Segundo PDF actualizado (08/12):
    # - UBER* $16.498 -> UBER $15.987 (ajuste -$511)
    # - UBER* $7.694 (03/12) -> UBER $7.694 (04/12, monto exacto)
    # - Dos Red Movilidad* $700 (02/12 y 03/12) -> dos Red Movilidad $815 (03/12 y 04/12)
    # - Compras nuevas en Unimarc confirmada (05/12 $4.248) y pendiente posterior (07/12 $7.540*) -> ambas deben insertarse
    second_pdf_lines = [
        "08 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "07/12/2026 COMPRA UNIMARC CENTRO* Titular $7.540 0 $7.540",
        "05/12/2026 COMPRA UNIMARC CENTRO Titular $4.248 0 $4.248",
        "04/12/2026 COMPRA UBER Titular $7.694 0 $7.694",
        "04/12/2026 COMPRA Red Movilidad Santiago Titular $815 0 $815",
        "03/12/2026 COMPRA Red Movilidad Santiago Titular $815 0 $815",
        "03/12/2026 COMPRA UBER Titular $15.987 0 $15.987",
    ]
    stmt2 = parse_falabella_lines(second_pdf_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt2):
        r2 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12-08.pdf", b"%PDF-1.4", "application/pdf")})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["updated_rows"] == 4
    assert d2["inserted_rows"] == 2
    assert d2["skipped_rows"] == 0

    txs2 = client.get("/api/transactions?month=2026-12").json()["items"]
    assert len(txs2) == 6

    uber_after = next(t for t in txs2 if t["id"] == uber_big["id"])
    assert uber_after["description_raw"] == "COMPRA UBER"
    assert uber_after["monto"] == 15987
    assert uber_after["valor_cuota"] == 15987
    assert uber_after["categorized_by"] == "manual"
    assert uber_after["category_id"] == trans_cat["id"]

    reds = [t for t in txs2 if "Red Movilidad" in t["description_raw"]]
    assert len(reds) == 2
    assert sorted(t["monto"] for t in reds) == [815, 815]
    assert sorted(t["purchase_date"] for t in reds) == ["2026-12-03", "2026-12-04"]

    unimarcs = [t for t in txs2 if "UNIMARC" in t["description_raw"]]
    assert len(unimarcs) == 2
    assert sorted(t["monto"] for t in unimarcs) == [4248, 7540]

    # Re-subir el PDF antiguo con '*' y montos preautorizados NO debe duplicar ni revertir montos
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt1):
        r3 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12-05-reupload.pdf", b"%PDF-1.4", "application/pdf")})
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["inserted_rows"] == 0
    assert d3["updated_rows"] == 0
    assert d3["skipped_rows"] == 4
    assert len(client.get("/api/transactions?month=2026-12").json()["items"]) == 6


def test_budget_inclusion_metadata_and_transactions_scope_filter(client: TestClient):
    """Separa en summary y /api/transactions lo que suma al presupuesto vs gasto fijo y cuotas."""
    cats = {c["name"]: c for c in client.get("/api/categories").json()}
    salud = cats["Salud"]
    subs = {s["name"]: s["id"] for s in salud["subcategories"]}
    farm_id = subs["Farmacia"]
    psico_id = subs["Psicólogo"]
    dent_id = subs["Dentista"]

    # Asegurar presupuesto en Salud y gasto fijo activo para Psicólogo
    assert client.patch(f"/api/categories/{salud['id']}", json={"monthly_budget": 110000}).status_code == 200
    fxs = client.get("/api/fixed-expenses").json()
    if not any("psicolog" in f["name"].lower() and f["entry_type"] == "expense" for f in fxs):
        assert client.post(
            "/api/fixed-expenses",
            json={
                "name": "Psicologo",
                "amount": 80000,
                "entry_type": "expense",
                "category_id": salud["id"],
                "subcategory_id": psico_id,
            },
        ).status_code == 200

    # 1) Compra Farmacia en 1 cuota -> EN presupuesto
    r_farm = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": "2026-12-06",
            "description": "CRUZ VERDE TEST",
            "monto": 25000,
            "tx_type": "gasto",
            "category_id": salud["id"],
            "subcategory_id": farm_id,
        },
    )
    assert r_farm.status_code == 200

    # 2) Pago Psicólogo en débito -> FUERA de presupuesto (gasto_fijo)
    r_psico = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "debit_checking",
            "purchase_date": "2026-12-07",
            "description": "Transf. para Consulta Psicologo",
            "monto": 40000,
            "tx_type": "gasto",
            "category_id": salud["id"],
            "subcategory_id": psico_id,
        },
    )
    assert r_psico.status_code == 200

    # 3) Compra Dentista en cuotas -> FUERA de presupuesto (cuota)
    r_dent = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": "2026-12-05",
            "description": "ODONTOLOGIA TEST",
            "monto": 180000,
            "valor_cuota": 30000,
            "cuotas_pendientes": 5,
            "tx_type": "gasto",
            "category_id": salud["id"],
            "subcategory_id": dent_id,
        },
    )
    assert r_dent.status_code == 200

    # Verificar summary: count_budget=1 (solo Farmacia) y subcategorías separadas
    summary = client.get("/api/analytics/summary?month=2026-12").json()
    salud_cat = next(c for c in summary["by_category"] if c["name"] == "Salud")
    assert salud_cat["count"] == 3
    assert salud_cat["count_1c"] == 2
    assert salud_cat["count_budget"] == 1
    assert salud_cat["spent_budget"] == 25000
    assert salud_cat["spent_fixed_excluded"] == 40000
    assert salud_cat["spent_installments"] == 30000

    sub_by_name = {s["name"]: s for s in salud_cat["subcategories"]}
    assert sub_by_name["Farmacia"]["spent_budget"] == 25000
    assert sub_by_name["Farmacia"]["count_budget"] == 1
    assert sub_by_name["Psicólogo"]["spent_budget"] == 0
    assert sub_by_name["Psicólogo"]["spent_fixed_excluded"] == 40000
    assert sub_by_name["Dentista"]["spent_budget"] == 0
    assert sub_by_name["Dentista"]["spent_installments"] == 30000

    # Verificar /api/transactions con budget_scope
    tx_in = client.get(f"/api/transactions?month=2026-12&category_id={salud['id']}&budget_scope=in_budget").json()["items"]
    assert len(tx_in) == 1
    assert tx_in[0]["description_clean"] == "CRUZ VERDE TEST"
    assert tx_in[0]["in_budget"] is True
    assert tx_in[0]["budget_exclusion_reason"] is None

    tx_out = client.get(f"/api/transactions?month=2026-12&category_id={salud['id']}&budget_scope=out_budget").json()["items"]
    assert len(tx_out) == 2
    reasons = {t["description_clean"]: t["budget_exclusion_reason"] for t in tx_out}
    assert reasons == {
        "Transf. para Consulta Psicologo": "gasto_fijo",
        "ODONTOLOGIA TEST": "cuota",
    }


def test_cmr_disappeared_pending_preauth_is_cleaned_up_on_reupload(client: TestClient):
    """Pre-autorizaciones (*) desaparecidas en una cartola más reciente del mismo ciclo se eliminan automáticamente."""
    first_pdf_lines = [
        "18 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "14/12/2026 COMPRA DLUberRides* Titular $3.555 0 $3.555",
        "15/12/2026 COMPRA UNIMARC CENTRO* Titular $5.000 0 $5.000",
        "16/12/2026 COMPRA COPEC VITACURA* Titular $12.000 0 $12.000",
    ]
    stmt1 = parse_falabella_lines(first_pdf_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt1):
        r1 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12-18.pdf", b"%PDF-1.4", "application/pdf")})
    assert r1.status_code == 200
    assert r1.json()["inserted_rows"] == 3
    assert r1.json()["deleted_rows"] == 0

    # Transacción manual en el mismo ciclo con '*' en la descripción: nunca debe eliminarse
    r_manual = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": "2026-12-14",
            "description": "GASTO MANUAL*",
            "monto": 1000,
            "tx_type": "gasto",
        },
    )
    assert r_manual.status_code == 200

    # Segunda cartola del mismo ciclo (23/12):
    # - COMPRA DLUberRides* ($3.555) desaparece (reversada/expirada)
    # - COMPRA UNIMARC CENTRO* se confirma sin '*'
    # - COMPRA COPEC VITACURA* sigue pendiente con '*'
    second_pdf_lines = [
        "23 de diciembre de 2026",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/12/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
        "15/12/2026 COMPRA UNIMARC CENTRO Titular $5.000 0 $5.000",
        "16/12/2026 COMPRA COPEC VITACURA* Titular $12.000 0 $12.000",
    ]
    stmt2 = parse_falabella_lines(second_pdf_lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt2):
        r2 = client.post("/api/uploads/pdf", files={"file": ("cmr-2026-12-23.pdf", b"%PDF-1.4", "application/pdf")})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["updated_rows"] == 1
    assert d2["skipped_rows"] == 1
    assert d2["deleted_rows"] == 1

    txs = client.get("/api/transactions?month=2026-12").json()["items"]
    raw_descs = {t["description_raw"] for t in txs}
    assert "COMPRA DLUberRides*" not in raw_descs
    assert raw_descs == {"COMPRA UNIMARC CENTRO", "COMPRA COPEC VITACURA*", "GASTO MANUAL*"}

    # El total del ciclo debe cuadrar sin el cobro fantasma: 5.000 + 12.000 + 1.000 = 18.000
    summary = client.get("/api/analytics/summary?month=2026-12").json()
    assert summary["kpis"]["own_spent"] == 18000
















from app.debit_parser import DebitStatement, DebitTransaction

def test_debit_upload_normalizes_negative_amount_and_dedups(client, tmp_path):
    tx = DebitTransaction(
        dedup_key="deb_test_neg",
        occurrence_index=1,
        purchase_date="2026-12-01",
        purchase_month="2026-12",
        billing_cycle="2026-12",
        description_raw="TRANSFERENCIA BANCARIA",
        description_clean="TRANSFERENCIA BANCARIA",
        monto=-69109,
        saldo=100000,
        is_income=0,
        tx_type="gasto"
    )
    stmt = DebitStatement(
        statement_date="2026-12-31",
        billing_cycle="2026-12",
        account_number="123456",
        saldo_disponible=100000,
        transactions=[tx]
    )
    with patch("app.routers.uploads.parse_falabella_debit_pdf", return_value=stmt):
        r1 = client.post("/api/uploads/pdf/debit", files={"file": ("debit.pdf", b"%PDF-1.4", "application/pdf")})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["inserted_rows"] == 1

    txs = client.get("/api/transactions?month=2026-12").json()["items"]
    assert len(txs) == 1
    assert txs[0]["monto"] == 69109
    assert txs[0]["valor_cuota"] == 69109

    with patch("app.routers.uploads.parse_falabella_debit_pdf", return_value=stmt):
        r2 = client.post("/api/uploads/pdf/debit", files={"file": ("debit.pdf", b"%PDF-1.4", "application/pdf")})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["inserted_rows"] == 0
    assert d2["skipped_rows"] == 1


def test_manual_debit_vs_credit_transaction_amounts(client):
    res_debit = client.post("/api/transactions/manual", json={
        "account_type": "debit_checking",
        "purchase_date": "2026-12-02",
        "description": "Supermercado Lider",
        "monto": -15000,
        "tx_type": "gasto",
        "is_income": False
    })
    assert res_debit.status_code == 200
    assert res_debit.json()["monto"] == 15000
    assert res_debit.json()["valor_cuota"] == 15000

    res_credit = client.post("/api/transactions/manual", json={
        "account_type": "credit_cmr",
        "purchase_date": "2026-12-02",
        "description": "Devolucion",
        "monto": -5000,
        "tx_type": "pago_anticipado",
        "is_income": True
    })
    assert res_credit.status_code == 200
    assert res_credit.json()["monto"] == -5000


def test_used_limit_includes_billed_unpaid_1c_when_new_cycle_open(client: TestClient):
    """Issue #153: 1-installment charges of the previous billed cycle still count in used_limit."""
    from app.db import get_conn
    from app.projections import build_installment_projections

    def _ins(conn, key, cycle, tx_type, amount, cid):
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, purchase_date, purchase_month, billing_cycle, account_type, tx_type,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                credit_card_id, categorized_by
            ) VALUES (?, ?, ?, ?, 'credit_cmr', ?, 'x', 'x', ?, 0, ?, ?, 'uncategorized')
            """,
            (key, f"{cycle}-05", cycle, cycle, tx_type, amount, amount, cid),
        )

    with get_conn() as conn:
        a = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) VALUES ('A','F','1111',1000000,1)"
        ).lastrowid
        b = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) VALUES ('B','F','2222',1000000,1)"
        ).lastrowid
        _ins(conn, "a_old", "2026-10", "gasto", 30000, a)
        _ins(conn, "a_new", "2026-11", "gasto", 10000, a)
        _ins(conn, "b_old", "2026-10", "gasto", 50000, b)
        _ins(conn, "b_pay", "2026-10", "pago_anticipado", -20000, b)
        _ins(conn, "b_over", "2026-10", "pago_anticipado", -100000, b)
        proj = build_installment_projections(conn, reference_cycle="2026-11", months_ahead=2, scenario="plan")

    by_card = {c["credit_card_id"]: c for c in proj["by_card"]}
    ca = by_card[a]
    assert ca["current_cycle_1c"] == 10000
    assert ca["billed_unpaid_1c"] == 30000
    assert ca["used_limit"] == 40000
    assert ca["available_limit"] == 960000
    assert ca["utilization_pct"] == 4.0
    assert ca["current_cycle_due"] == 40000
    # Overpayment on B clamps at 0 and does not affect A.
    assert by_card[b]["billed_unpaid_1c"] == 0
    assert by_card[b]["used_limit"] == 0


def test_billed_unpaid_1c_respects_payments_and_older_cycles(client: TestClient):
    """Issue #153: paid cycles are not counted; older unpaid cycles are."""
    from app.db import get_conn
    from app.projections import build_installment_projections

    def _ins(conn, key, cycle, tx_type, amount, cid):
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, purchase_date, purchase_month, billing_cycle, account_type, tx_type,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                credit_card_id, categorized_by
            ) VALUES (?, ?, ?, ?, 'credit_cmr', ?, 'x', 'x', ?, 0, ?, ?, 'uncategorized')
            """,
            (key, f"{cycle}-05", cycle, cycle, tx_type, amount, amount, cid),
        )

    with get_conn() as conn:
        ids = {}
        for n, l4 in (("P", "1"), ("O", "2"), ("S", "3"), ("T", "4")):
            ids[n] = conn.execute(
                "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) "
                f"VALUES ('{n}','F','{l4 * 4}',1000000,1)"
            ).lastrowid
        # P: prior cycle fully paid by pago_tarjeta in the open cycle.
        _ins(conn, "p1", "2026-11", "gasto", 40000, ids["P"])
        _ins(conn, "p2", "2026-12", "pago_tarjeta", -40000, ids["P"])
        _ins(conn, "p3", "2026-12", "gasto", 5000, ids["P"])
        # O: two older unpaid cycles; partial payment is applied FIFO.
        _ins(conn, "o1", "2026-10", "gasto", 30000, ids["O"])
        _ins(conn, "o2", "2026-11", "gasto", 20000, ids["O"])
        _ins(conn, "o3", "2026-12", "pago_tarjeta", -35000, ids["O"])
        _ins(conn, "o4", "2026-12", "gasto", 1000, ids["O"])
        # S: only the latest cycle exists -> nothing billed-unpaid.
        _ins(conn, "s1", "2026-12", "gasto", 7000, ids["S"])
        # T: no payments, only the immediately previous cycle.
        _ins(conn, "t1", "2026-11", "gasto", 9000, ids["T"])
        _ins(conn, "t2", "2026-12", "gasto", 1000, ids["T"])
        proj = build_installment_projections(conn, reference_cycle="2026-12", months_ahead=2, scenario="plan")

    by = {c["credit_card_id"]: c for c in proj["by_card"]}
    assert by[ids["P"]]["billed_unpaid_1c"] == 0
    assert by[ids["P"]]["used_limit"] == 5000
    # FIFO: 35000 pays 2026-10 (30000) and 5000 of 2026-11 -> 15000 left unpaid.
    assert by[ids["O"]]["billed_unpaid_1c"] == 15000
    assert by[ids["O"]]["used_limit"] == 16000
    assert by[ids["S"]]["billed_unpaid_1c"] == 0
    assert by[ids["S"]]["used_limit"] == 7000
    assert by[ids["T"]]["billed_unpaid_1c"] == 9000
    assert by[ids["T"]]["used_limit"] == 10000


def test_billed_unpaid_1c_multi_cycle_paid_in_full_fifo(client: TestClient):
    """Multi-cycle paid-in-full history must not produce phantom billed_unpaid_1c debt."""
    from app.db import get_conn
    from app.projections import build_installment_projections

    def _ins(conn, key, cycle, tx_type, amount, cid):
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, purchase_date, purchase_month, billing_cycle, account_type, tx_type,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                credit_card_id, categorized_by
            ) VALUES (?, ?, ?, ?, 'credit_cmr', ?, 'x', 'x', ?, 0, ?, ?, 'uncategorized')
            """,
            (key, f"{cycle}-05", cycle, cycle, tx_type, amount, amount, cid),
        )

    with get_conn() as conn:
        full_id = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) "
            "VALUES ('Full','F','5555',1000000,1)"
        ).lastrowid
        # 4 consecutive cycles, each paid in full in the following cycle.
        _ins(conn, "f1", "2026-09", "gasto", 100000, full_id)
        _ins(conn, "f2", "2026-10", "pago_tarjeta", -100000, full_id)
        _ins(conn, "f3", "2026-10", "gasto", 100000, full_id)
        _ins(conn, "f4", "2026-11", "pago_tarjeta", -100000, full_id)
        _ins(conn, "f5", "2026-11", "gasto", 100000, full_id)
        _ins(conn, "f6", "2026-12", "pago_tarjeta", -100000, full_id)
        _ins(conn, "f7", "2026-12", "gasto", 50000, full_id)

        # Overpayment in 2026-11 settles 2026-10, but must not settle 2026-11 itself.
        same_id = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) "
            "VALUES ('Same','F','6666',1000000,1)"
        ).lastrowid
        _ins(conn, "s_oct", "2026-10", "gasto", 100000, same_id)
        _ins(conn, "s_nov_pay", "2026-11", "pago_tarjeta", -150000, same_id)
        _ins(conn, "s_nov_chg", "2026-11", "gasto", 100000, same_id)

        proj = build_installment_projections(conn, reference_cycle="2026-12", months_ahead=2, scenario="plan")

    by = {c["credit_card_id"]: c for c in proj["by_card"]}
    assert by[full_id]["billed_unpaid_1c"] == 0
    assert by[full_id]["used_limit"] == 50000
    assert by[same_id]["billed_unpaid_1c"] == 100000
    assert by[same_id]["used_limit"] == 100000


def test_export_transactions_csv_handles_null_and_set_third_party(client: TestClient):
    """CSV export avoids duplicate third_party_name column and maps None to empty string."""
    r1 = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "debit_checking",
            "purchase_date": "2026-11-10",
            "billing_cycle": "2026-11",
            "description": "Sin tercero",
            "monto": 1000,
            "tx_type": "gasto",
        },
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "debit_checking",
            "purchase_date": "2026-11-11",
            "billing_cycle": "2026-11",
            "description": "Con tercero",
            "monto": 2000,
            "tx_type": "terceros",
            "third_party_name": "Ana",
        },
    )
    assert r2.status_code == 200

    res = client.get("/api/export/transactions.csv?month=2026-11")
    assert res.status_code == 200
    text = res.content.decode("utf-8-sig")
    assert "Sin tercero" in text
    assert "Con tercero" in text
    assert ";Ana;" in text
