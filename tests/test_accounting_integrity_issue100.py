from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.db import get_conn
from app.pdf_parser import parse_falabella_lines

FAKE_PDF = b"%PDF-1.4\n%fake\n"

CMR_INST_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******1111",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "25/11/2026 COMPRA FALABELLA CUOTA Titular $100.000 4 $25.000",
    "26/11/2026 COMPRA JUMBO Titular $20.000 0 $20.000",
]


def _db_path() -> Path:
    return Path(os.environ["GASTOS_DB_PATH"])


def _upload_cmr(client: TestClient, lines: list[str], credit_card_id: int | None = None) -> int:
    stmt = parse_falabella_lines(lines)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        data = {}
        if credit_card_id is not None:
            data["credit_card_id"] = str(credit_card_id)
        resp = client.post(
            "/api/uploads/pdf",
            files={"file": ("cmr.pdf", FAKE_PDF, "application/pdf")},
            data=data,
        )
    assert resp.status_code == 200, resp.text
    return resp.json()["upload_id"]


def _get_category_id(client: TestClient, name: str = "Alimentación") -> int:
    cats = client.get("/api/categories").json()
    for c in cats:
        if c["name"] == name:
            return c["id"]
    return cats[0]["id"]


# ---------------------------------------------------------------------------
# 1. Splits sin duplicación 200%
# ---------------------------------------------------------------------------


def test_split_installment_no_200pct_duplication_in_projections_cards_and_net_worth(
    client: TestClient,
):
    card_resp = client.post(
        "/api/credit-cards",
        json={"name": "CMR Principal", "bank": "Falabella", "last4": "1111", "credit_limit": 1_000_000},
    )
    assert card_resp.status_code in (200, 201)
    card_id = card_resp.json()["id"]

    _upload_cmr(client, CMR_INST_LINES, credit_card_id=card_id)

    txs = client.get("/api/transactions", params={"month": "all", "limit": 50}).json()["items"]
    inst_tx = next(t for t in txs if "FALABELLA" in t["description_clean"])
    cat_id = _get_category_id(client)

    # Dividir compra en cuotas ($25.000/cuota, monto $100.000, 4 cuotas) en 2 partes: 15.000 + 10.000
    split_resp = client.post(
        f"/api/transactions/{inst_tx['id']}/split",
        json={
            "parts": [
                {"description": "Parte propia", "amount": 15000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "Parte terceros", "amount": 10000, "tx_type": "terceros", "third_party_name": "Ana"},
            ]
        },
    )
    assert split_resp.status_code == 200, split_resp.text

    # Proyecciones: cuota mensual debe ser 25.000 (15.000 + 10.000), no 50.000
    proj = client.get("/api/projections", params={"months": 4}).json()
    first_month = proj["months"][0]
    assert first_month["own_total"] == 15000
    assert first_month["third_party_total"] == 10000
    assert first_month["cmr_total"] == 25000

    # Summary: cupo usado por tarjeta = 20.000 (1C Jumbo) + 4 * 25.000 (cuotas) = 120.000 (no 220.000)
    summary = client.get("/api/analytics/summary", params={"month": "2026-11"}).json()
    kpis = summary["kpis"]
    assert kpis["cmr_credit_used"] == 120000
    assert kpis["ignored_count"] == 0
    assert kpis["ignored_credit_total"] == 0

    card_row = next(c for c in summary["credit_cards_breakdown"] if c["credit_card_id"] == card_id)
    assert card_row["used_limit"] == 120000
    assert card_row["own_installments_debt"] == 60000
    assert card_row["third_party_installments_debt"] == 40000

    # Net Worth: deuda en cuotas propia 60.000, terceros 40.000, por cobrar 40.000
    nw = client.get("/api/analytics/net-worth").json()
    assert nw["liabilities"]["own_installments_debt"] == 60000
    assert nw["liabilities"]["third_party_installments_debt"] == 40000
    assert nw["assets"]["third_party_receivable"] == 40000


def test_split_wallets_no_200pct_duplication_and_ignored_clean(client: TestClient):
    cat_id = _get_category_id(client)
    client.patch(
        "/api/settings",
        json={
            "initial_balance_mercado_pago": 100000,
            "initial_balance_cash": 50000,
            "investment_balance_fintual": 0,
        },
    )

    mp_resp = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "mercado_pago",
            "purchase_date": "2026-11-10",
            "description": "Compra MP",
            "monto": 20000,
            "tx_type": "gasto",
            "category_id": cat_id,
        },
    )
    assert mp_resp.status_code == 200, mp_resp.text
    mp_tx = mp_resp.json()
    cash_resp = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "cash",
            "purchase_date": "2026-11-11",
            "description": "Ingreso Efectivo",
            "monto": 10000,
            "tx_type": "ingreso",
            "category_id": cat_id,
        },
    )
    assert cash_resp.status_code == 200, cash_resp.text
    cash_tx = cash_resp.json()

    assert client.post(
        f"/api/transactions/{mp_tx['id']}/split",
        json={
            "parts": [
                {"description": "MP 1", "amount": 12000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "MP 2", "amount": 8000, "tx_type": "gasto", "category_id": cat_id},
            ]
        },
    ).status_code == 200

    assert client.post(
        f"/api/transactions/{cash_tx['id']}/split",
        json={
            "parts": [
                {"description": "Cash 1", "amount": 6000, "tx_type": "ingreso", "category_id": cat_id},
                {"description": "Cash 2", "amount": 4000, "tx_type": "ingreso", "category_id": cat_id},
            ]
        },
    ).status_code == 200

    kpis = client.get("/api/analytics/summary", params={"month": "2026-11"}).json()["kpis"]
    assert kpis["mercado_pago_balance"] == 80000  # 100.000 - 20.000 (no 60.000)
    assert kpis["cash_balance"] == 60000  # 50.000 + 10.000 (no 70.000)
    assert kpis["ignored_count"] == 0

    nw = client.get("/api/analytics/net-worth").json()
    assert nw["assets"]["mercado_pago_balance"] == 80000
    assert nw["assets"]["cash_balance"] == 60000


def test_split_future_debit_tx_does_not_duplicate_debit_balance_adjustment(client: TestClient):
    cat_id = _get_category_id(client)
    with get_conn(_db_path()) as conn:
        up_id = conn.execute(
            """
            INSERT INTO uploads (filename, account_type, billing_cycle, saldo_disponible)
            VALUES ('deb.pdf', 'debit_checking', '2026-12', 500000)
            """,
        ).lastrowid
        # Movimiento en el mes seleccionado (2026-11) con saldo
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, saldo, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by, upload_id
            ) VALUES ('deb-nov', 1, 'debit_checking', '2026-11-28', '2026-11', '2026-11',
                      'COMPRA NOV', 'Compra Nov', 'Titular', 10000, 480000, 0,
                      0, 10000, 'gasto', ?, 'manual', ?)
            """,
            (cat_id, up_id),
        )
        # Movimiento en billing_cycle futuro (2026-12) pero purchase_date <= 2026-11-28 y ya incluido en saldo
        fut_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, saldo, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by, upload_id
            ) VALUES ('deb-fut', 1, 'debit_checking', '2026-11-27', '2026-11', '2026-12',
                      'COMPRA FUT', 'Compra Fut', 'Titular', 20000, NULL, 0,
                      0, 20000, 'gasto', ?, 'manual', ?)
            """,
            (cat_id, up_id),
        ).lastrowid

    assert client.post(
        f"/api/transactions/{fut_id}/split",
        json={
            "parts": [
                {"description": "Fut 1", "amount": 12000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "Fut 2", "amount": 8000, "tx_type": "gasto", "category_id": cat_id},
            ]
        },
    ).status_code == 200

    kpis = client.get("/api/analytics/summary", params={"month": "2026-11"}).json()["kpis"]
    # debit_raw_balance = 480.000 (saldo de deb-nov); future_expense = 20.000 (no 40.000) => 500.000
    assert kpis["debit_balance"] == 500000


def test_same_day_newest_first_upload_does_not_reverse_later_tx(client: TestClient):
    """
    Regresión: cuando un upload de débito tiene todos sus movimientos nuevos en la
    misma fecha (ej. Falabella exporta más reciente → más antiguo), no debe asumir
    orden ascendente ni sumar como `debit_future_expense` un gasto posterior al saldo
    ancla movido al mes anterior.
    """
    cat_id = client.get("/api/categories").json()[0]["id"]
    with get_conn(_db_path()) as conn:
        up_id = conn.execute(
            """
            INSERT INTO uploads (filename, account_type, billing_cycle, saldo_disponible)
            VALUES ('deb_same_day.pdf', 'debit_checking', '2026-12', 1429477)
            """,
        ).lastrowid
        # Orden real en el tiempo: Constanza -> Sandra -> khipu (insertado newest-first)
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, saldo, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by, upload_id
            ) VALUES
                ('sd-1', 1, 'debit_checking', '2027-01-04', '2027-01', '2027-01',
                 'KHIPU', 'Transf. para khipu CLBS E', 'Titular', 697796, 1429477, 0,
                 0, 697796, 'gasto', ?, 'manual', ?),
                ('sd-2', 1, 'debit_checking', '2027-01-04', '2027-01', '2026-12',
                 'SANDRA', 'Transf. para Sandra Valdes', 'Titular', 20000, 2127273, 0,
                 0, 20000, 'gasto', ?, 'manual', ?),
                ('sd-3', 1, 'debit_checking', '2027-01-04', '2027-01', '2026-12',
                 'CONSTANZA', 'Transf. para Constanza Pav', 'Titular', 300000, 2147273, 0,
                 0, 300000, 'gasto', ?, 'manual', ?)
            """,
            (cat_id, up_id, cat_id, up_id, cat_id, up_id),
        )

    kpis = client.get("/api/analytics/summary", params={"month": "2026-12"}).json()["kpis"]
    assert kpis["debit_raw_balance"] == 2127273
    assert kpis["debit_future_expense"] == 0
    assert kpis["debit_balance"] == 2127273


# ---------------------------------------------------------------------------
# 2. Colisión #55 (Cartolas) <-> #56 (Splits)
# ---------------------------------------------------------------------------


def test_uploads_metrics_reassign_and_rollback_guard_with_splits(client: TestClient):
    card_a = client.post(
        "/api/credit-cards",
        json={"name": "Card A", "bank": "Falabella", "last4": "1111", "credit_limit": 1_000_000},
    ).json()["id"]
    card_b = client.post(
        "/api/credit-cards",
        json={"name": "Card B", "bank": "Falabella", "last4": "2222", "credit_limit": 1_000_000},
    ).json()["id"]

    upload_id = _upload_cmr(client, CMR_INST_LINES, credit_card_id=card_a)
    txs = client.get("/api/transactions", params={"month": "all", "limit": 50}).json()["items"]
    jumbo_tx = next(t for t in txs if "JUMBO" in t["description_clean"])
    cat_id = _get_category_id(client)

    assert client.post(
        f"/api/transactions/{jumbo_tx['id']}/split",
        json={
            "parts": [
                {"description": "Jumbo A", "amount": 12000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "Jumbo B", "amount": 8000, "tx_type": "gasto", "category_id": cat_id},
            ]
        },
    ).status_code == 200

    # List uploads y detail deben contar 3 transacciones (1 cuota + 2 hijos), no 4 (200%)
    uploads = client.get("/api/uploads").json()
    up_item = next(u for u in uploads if u["id"] == upload_id)
    assert up_item["current_tx_count"] == 3

    detail = client.get(f"/api/uploads/{upload_id}").json()
    assert detail["linked_transactions_count"] == 3
    assert detail["total_valor_cuota"] == 45000  # 25.000 + 12.000 + 8.000 (no 65.000)
    assert detail["total_monto"] == 120000  # 100.000 + 20.000 (no 140.000)

    # Reasignar tarjeta debe funcionar sin falsos 409 y preservar dedup_key split:...
    reassign_resp = client.patch(
        f"/api/uploads/{upload_id}/credit-card",
        json={"credit_card_id": card_b},
    )
    assert reassign_resp.status_code == 200, reassign_resp.text

    with get_conn(_db_path()) as conn:
        children = conn.execute(
            "SELECT dedup_key, credit_card_id FROM transactions WHERE parent_tx_id = ?",
            (jumbo_tx["id"],),
        ).fetchall()
        assert len(children) == 2
        for ch in children:
            assert ch["credit_card_id"] == card_b
            assert ch["dedup_key"].startswith(f"split:{jumbo_tx['id']}:")

    # Rollback sin force=true debe devolver 409 por contener movimientos divididos
    rb_resp = client.delete(f"/api/uploads/{upload_id}")
    assert rb_resp.status_code == 409


# ---------------------------------------------------------------------------
# 3. Colisión #55 / Delete <-> #57 (Conciliación)
# ---------------------------------------------------------------------------


def test_rollback_upload_and_delete_tx_restore_reconciled_counterpart(client: TestClient):
    cat_id = _get_category_id(client)
    with get_conn(_db_path()) as conn:
        up_deb = conn.execute(
            "INSERT INTO uploads (filename, account_type, billing_cycle) VALUES ('deb.pdf', 'debit_checking', '2026-11')",
        ).lastrowid
        deb_tx_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by, upload_id
            ) VALUES ('deb-pay', 1, 'debit_checking', '2026-11-15', '2026-11', '2026-11',
                      'TRASPASO A MP', 'Traspaso a MP', 'Titular', 50000, 0,
                      0, 50000, 'gasto', ?, 'uncategorized', ?)
            """,
            (cat_id, up_deb),
        ).lastrowid
        mp_tx_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by
            ) VALUES ('mp-in', 1, 'mercado_pago', '2026-11-15', '2026-11', '2026-11',
                      'ABONO DESDE BANCO', 'Abono desde banco', 'Titular', 50000, 1,
                      0, 50000, 'ingreso', NULL, 'uncategorized')
            """,
        ).lastrowid

    # Conciliar manualmente (confirmed)
    rec_resp = client.post(
        "/api/reconciliations/manual",
        json={"source_tx_id": deb_tx_id, "target_tx_id": mp_tx_id, "kind": "internal_transfer"},
    )
    assert rec_resp.status_code == 200, rec_resp.text
    rec_id = rec_resp.json()["id"]

    # Verificar que MP quedó como traspaso_propio
    with get_conn(_db_path()) as conn:
        mp_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (mp_tx_id,)).fetchone()
        assert mp_row["tx_type"] == "traspaso_propio"

    # Revertir cartola de débito con force=true
    rb = client.delete(f"/api/uploads/{up_deb}", params={"force": "true"})
    assert rb.status_code == 200, rb.text

    # La contraparte en MP debe haber recuperado su tx_type original ('ingreso') y la conciliación eliminada
    with get_conn(_db_path()) as conn:
        mp_row = conn.execute("SELECT tx_type, categorized_by FROM transactions WHERE id = ?", (mp_tx_id,)).fetchone()
        assert mp_row["tx_type"] == "ingreso"
        rec_row = conn.execute("SELECT id FROM transaction_reconciliations WHERE id = ?", (rec_id,)).fetchone()
        assert rec_row is None

    # Ahora probar DELETE /api/transactions/{id} sobre una pata conciliada
    with get_conn(_db_path()) as conn:
        deb2_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by
            ) VALUES ('deb-pay-2', 1, 'debit_checking', '2026-11-16', '2026-11', '2026-11',
                      'TRASPASO 2', 'Traspaso 2', 'Titular', 30000, 0,
                      0, 30000, 'gasto', NULL, 'uncategorized')
            """,
        ).lastrowid
    rec2 = client.post(
        "/api/reconciliations/manual",
        json={"source_tx_id": deb2_id, "target_tx_id": mp_tx_id, "kind": "internal_transfer"},
    )
    assert rec2.status_code == 200

    del_resp = client.delete(f"/api/transactions/{deb2_id}")
    assert del_resp.status_code == 200
    with get_conn(_db_path()) as conn:
        mp_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (mp_tx_id,)).fetchone()
        assert mp_row["tx_type"] == "ingreso"


# ---------------------------------------------------------------------------
# 4. Colisión #56 (Splits) <-> #57 (Conciliación)
# ---------------------------------------------------------------------------


def test_split_vs_reconciliation_guards_and_unsplit_cleanup(client: TestClient):
    cat_id = _get_category_id(client)
    with get_conn(_db_path()) as conn:
        deb_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by
            ) VALUES ('deb-s', 1, 'debit_checking', '2026-11-15', '2026-11', '2026-11',
                      'CARGO DEB', 'Cargo Deb', 'Titular', 40000, 0,
                      0, 40000, 'gasto', NULL, 'uncategorized')
            """,
        ).lastrowid
        mp_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, is_income,
                cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by
            ) VALUES ('mp-s', 1, 'mercado_pago', '2026-11-15', '2026-11', '2026-11',
                      'ABONO MP', 'Abono MP', 'Titular', 40000, 1,
                      0, 40000, 'ingreso', NULL, 'uncategorized')
            """,
        ).lastrowid
        sug_rec_id = conn.execute(
            """
            INSERT INTO transaction_reconciliations (
                source_tx_id, target_tx_id, kind, status, confidence, match_reason, created_by
            ) VALUES (?, ?, 'internal_transfer', 'suggested', 80, 'test_sug', 'auto')
            """,
            (deb_id, mp_id),
        ).lastrowid

    # Dividir deb_id cuando tiene sugerencia 'suggested' -> descarta/elimina la sugerencia
    split_resp = client.post(
        f"/api/transactions/{deb_id}/split",
        json={
            "parts": [
                {"description": "Parte 1", "amount": 25000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "Parte 2", "amount": 15000, "tx_type": "gasto", "category_id": cat_id},
            ]
        },
    )
    assert split_resp.status_code == 200, split_resp.text
    child_ids = [c["id"] for c in split_resp.json()["children"]]

    with get_conn(_db_path()) as conn:
        assert conn.execute(
            "SELECT id FROM transaction_reconciliations WHERE id = ?", (sug_rec_id,)
        ).fetchone() is None

    # No se debe permitir crear conciliación manual sobre un split_parent
    manual_on_parent = client.post(
        "/api/reconciliations/manual",
        json={"source_tx_id": deb_id, "target_tx_id": mp_id, "kind": "internal_transfer"},
    )
    assert manual_on_parent.status_code == 400

    # No se debe permitir borrar un hijo directamente sin el padre
    del_child = client.delete(f"/api/transactions/{child_ids[0]}")
    assert del_child.status_code == 400
    bulk_del_child = client.post("/api/transactions/bulk-delete", json={"ids": [child_ids[0]]})
    assert bulk_del_child.status_code == 400

    # Conciliar uno de los hijos con mp_id
    rec_child = client.post(
        "/api/reconciliations/manual",
        json={"source_tx_id": child_ids[0], "target_tx_id": mp_id, "kind": "internal_transfer"},
    )
    assert rec_child.status_code == 200

    # Deshacer división -> debe limpiar conciliación del hijo y restaurar mp_id a 'ingreso'
    unsplit_resp = client.delete(f"/api/transactions/{deb_id}/split")
    assert unsplit_resp.status_code == 200
    with get_conn(_db_path()) as conn:
        mp_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (mp_id,)).fetchone()
        assert mp_row["tx_type"] == "ingreso"

    # Ahora conciliar deb_id (confirmed) e intentar dividir -> 409
    rec_parent = client.post(
        "/api/reconciliations/manual",
        json={"source_tx_id": deb_id, "target_tx_id": mp_id, "kind": "internal_transfer"},
    )
    assert rec_parent.status_code == 200

    split_confirmed = client.post(
        f"/api/transactions/{deb_id}/split",
        json={
            "parts": [
                {"description": "P1", "amount": 20000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "P2", "amount": 20000, "tx_type": "gasto", "category_id": cat_id},
            ]
        },
    )
    assert split_confirmed.status_code == 409


def test_reupload_split_installment_propagates_cuotas_and_upload_id_to_children(
    client: TestClient,
):
    card_resp = client.post(
        "/api/credit-cards",
        json={"name": "CMR Principal", "bank": "Falabella", "last4": "1111", "credit_limit": 1_000_000},
    )
    assert card_resp.status_code in (200, 201)
    card_id = card_resp.json()["id"]

    _upload_cmr(client, CMR_INST_LINES, credit_card_id=card_id)

    txs = client.get("/api/transactions", params={"month": "all", "limit": 50}).json()["items"]
    inst_tx = next(t for t in txs if "FALABELLA" in t["description_clean"])
    cat_id = _get_category_id(client)

    split_resp = client.post(
        f"/api/transactions/{inst_tx['id']}/split",
        json={
            "parts": [
                {"description": "Parte propia", "amount": 15000, "tx_type": "gasto", "category_id": cat_id},
                {"description": "Parte terceros", "amount": 10000, "tx_type": "terceros", "third_party_name": "Ana"},
            ]
        },
    )
    assert split_resp.status_code == 200, split_resp.text
    child_ids = [c["id"] for c in split_resp.json()["children"]]
    assert len(child_ids) == 2

    # Re-subir cartola en el mismo billing_cycle donde cuotas_pendientes baja de 4 a 3
    updated_lines = [
        line.replace("$100.000 4 $25.000", "$100.000 3 $25.000")
        for line in CMR_INST_LINES
    ]
    second_upload_id = _upload_cmr(client, updated_lines, credit_card_id=card_id)

    with get_conn(_db_path()) as conn:
        parent_row = conn.execute(
            "SELECT cuotas_pendientes, upload_id, categorized_by FROM transactions WHERE id = ?",
            (inst_tx["id"],),
        ).fetchone()
        assert parent_row["categorized_by"] == "split_parent"
        assert parent_row["cuotas_pendientes"] == 3
        assert parent_row["upload_id"] == second_upload_id

        child_rows = conn.execute(
            "SELECT id, cuotas_pendientes, upload_id FROM transactions WHERE parent_tx_id = ? ORDER BY id",
            (inst_tx["id"],),
        ).fetchall()
        assert len(child_rows) == 2
        for child in child_rows:
            assert child["cuotas_pendientes"] == 3
            assert child["upload_id"] == second_upload_id

    summary = client.get("/api/analytics/summary", params={"month": "2026-11"}).json()
    card_row = next(c for c in summary["credit_cards_breakdown"] if c["credit_card_id"] == card_id)
    assert card_row["own_installments_debt"] == 45000
    assert card_row["third_party_installments_debt"] == 30000
    assert card_row["used_limit"] == 95000
