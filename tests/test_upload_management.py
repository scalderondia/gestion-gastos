from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.pdf_parser import parse_falabella_lines


CARD_A_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******1111",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "27/11/2026 COMPRA UBER Titular $5.000 0 $5.000",
    "26/11/2026 COMPRA JUMBO Titular $15.000 0 $15.000",
    "25/11/2026 COMPRA FALABELLA CUOTA Titular $30.000 3 $10.000",
]

CARD_B_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******2222",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "24/11/2026 COMPRA STARBUCKS Titular $4.500 0 $4.500",
]

FAKE_PDF = b"%PDF-1.4\n%fake\n"


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_uploads.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app) as c:
        yield c


def _create_card(client: TestClient, name: str, last4: str) -> int:
    resp = client.post(
        "/api/credit-cards",
        json={"name": name, "bank": "Falabella", "last4": last4, "credit_limit": 1000000},
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def _upload_cmr(client: TestClient, filename: str, lines: list[str], card_id: int | None = None) -> dict:
    stmt = parse_falabella_lines(lines)
    data = {}
    if card_id is not None:
        data["credit_card_id"] = str(card_id)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        resp = client.post(
            "/api/uploads/pdf",
            files={"file": (filename, FAKE_PDF, "application/pdf")},
            data=data,
        )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_list_uploads_and_detail_metrics(client: TestClient):
    card_a = _create_card(client, "CMR Principal", "1111")
    _upload_cmr(client, "nov_a.pdf", CARD_A_LINES, card_id=card_a)

    uploads_resp = client.get("/api/uploads")
    assert uploads_resp.status_code == 200
    uploads = uploads_resp.json()
    assert len(uploads) == 1
    up = uploads[0]
    assert up["credit_card_name"] == "CMR Principal"
    assert up["credit_card_last4"] == "1111"
    assert up["current_tx_count"] == 3
    assert up["manual_edited_count"] == 0
    assert up["stored_in_r2"] is False

    # Filter by account_type / credit_card_id
    assert len(client.get(f"/api/uploads?credit_card_id={card_a}").json()) == 1
    assert len(client.get("/api/uploads?account_type=debit_checking").json()) == 0

    # Detail endpoint
    detail_resp = client.get(f"/api/uploads/{up['id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["id"] == up["id"]
    assert detail["linked_transactions_count"] == 3
    assert detail["manual_edited_count"] == 0
    assert detail["receipts_count"] == 0
    assert detail["total_monto"] == 50000
    assert detail["total_valor_cuota"] == 30000
    assert detail["min_date"] == "2026-11-25"
    assert detail["max_date"] == "2026-11-27"
    assert detail["can_reassign_card"] is True
    assert len(detail["transactions"]) == 3

    # Transactions filter by upload_id
    txs_resp = client.get(f"/api/transactions?upload_id={up['id']}")
    assert txs_resp.status_code == 200
    assert len(txs_resp.json()["items"]) == 3

    # 404 for nonexistent upload
    assert client.get("/api/uploads/99999").status_code == 404


def test_reassign_credit_card_updates_dedup_and_prevents_reupload_duplication(client: TestClient):
    card_a = _create_card(client, "CMR A", "1111")
    card_b = _create_card(client, "CMR B", "2222")
    _upload_cmr(client, "nov_a.pdf", CARD_A_LINES, card_id=card_a)
    up_id = client.get("/api/uploads").json()[0]["id"]

    # Same card is a no-op
    noop = client.patch(f"/api/uploads/{up_id}/credit-card", json={"credit_card_id": card_a})
    assert noop.status_code == 200
    assert noop.json()["updated_transactions"] == 0

    # Nonexistent target card -> 404
    assert client.patch(f"/api/uploads/{up_id}/credit-card", json={"credit_card_id": 99999}).status_code == 404

    # Reassign A -> B
    res = client.patch(f"/api/uploads/{up_id}/credit-card", json={"credit_card_id": card_b})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["previous_credit_card_id"] == card_a
    assert body["credit_card_id"] == card_b
    assert body["credit_card_name"] == "CMR B"
    assert body["updated_transactions"] == 3

    # Verify transactions, summary and projections reflect card B
    assert len(client.get(f"/api/transactions?credit_card_id={card_a}").json()["items"]) == 0
    assert len(client.get(f"/api/transactions?credit_card_id={card_b}").json()["items"]) == 3

    summary_b = client.get(f"/api/analytics/summary?month=2026-11&credit_card_id={card_b}").json()
    assert summary_b["kpis"]["credit_spent"] == 30000

    proj_b = client.get(f"/api/projections?credit_card_id={card_b}").json()
    assert len(proj_b["months"]) > 0

    # Re-uploading same PDF to card B must deduplicate (0 inserted)
    reup = _upload_cmr(client, "nov_a_reup.pdf", CARD_A_LINES, card_id=card_b)
    assert reup["inserted_rows"] == 0


def test_reassign_credit_card_conflict_aborts_atomically(client: TestClient):
    card_a = _create_card(client, "CMR A", "1111")
    card_b = _create_card(client, "CMR B", "2222")
    _upload_cmr(client, "a.pdf", CARD_A_LINES, card_id=card_a)
    _upload_cmr(client, "b.pdf", CARD_A_LINES, card_id=card_b)

    uploads = client.get("/api/uploads").json()
    up_a = next(u for u in uploads if u["filename"] == "a.pdf")

    res = client.patch(f"/api/uploads/{up_a['id']}/credit-card", json={"credit_card_id": card_b})
    assert res.status_code == 409

    # Verify upload A still points to card A and still has 3 transactions
    detail_a = client.get(f"/api/uploads/{up_a['id']}").json()
    assert detail_a["credit_card_id"] == card_a
    assert detail_a["linked_transactions_count"] == 3


def test_reassign_debit_upload_rejected(client: TestClient, tmp_path: Path):
    card_a = _create_card(client, "CMR A", "1111")
    # Insert a debit_checking upload directly
    import os
    with get_conn(Path(os.environ["GASTOS_DB_PATH"])) as conn:
        cur = conn.execute(
            "INSERT INTO uploads (filename, account_type, billing_cycle, total_rows, inserted_rows) "
            "VALUES ('debito.pdf', 'debit_checking', '2026-11', 1, 1)"
        )
        debit_up_id = cur.lastrowid

    res = client.patch(f"/api/uploads/{debit_up_id}/credit-card", json={"credit_card_id": card_a})
    assert res.status_code == 400


def test_rollback_safe_manual_guard_receipts_and_r2(client: TestClient, tmp_path: Path):
    card_a = _create_card(client, "CMR A", "1111")
    _upload_cmr(client, "a.pdf", CARD_A_LINES, card_id=card_a)
    _upload_cmr(client, "b.pdf", CARD_B_LINES, card_id=card_a)

    # Add a manual transaction too
    manual_res = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-11-28",
            "description": "Café manual",
            "monto": 3000,
            "account_type": "cash",
            "tx_type": "gasto",
        },
    )
    assert manual_res.status_code == 200

    uploads = client.get("/api/uploads").json()
    up_a = next(u for u in uploads if u["filename"] == "a.pdf")
    up_b = next(u for u in uploads if u["filename"] == "b.pdf")

    # Edit one transaction in up_a manually & attach a receipt
    txs_a = client.get(f"/api/transactions?upload_id={up_a['id']}").json()["items"]
    tx_id = txs_a[0]["id"]
    client.patch(f"/api/transactions/{tx_id}", json={"notes": "Editado manualmente"})

    import os
    db_file = Path(os.environ["GASTOS_DB_PATH"])
    with get_conn(db_file) as conn:
        conn.execute(
            "INSERT INTO receipts (transaction_id, filename, content_type, file_size_bytes, file_sha256, storage_key, storage_bucket) "
            "VALUES (?, 'boleta.jpg', 'image/jpeg', 123, 'abc', 'receipts/boleta.jpg', 'test-bucket')",
            (tx_id,),
        )
        conn.execute("UPDATE uploads SET storage_key = 'uploads/a.pdf' WHERE id = ?", (up_a["id"],))

    # Detail should report 1 manual edited & 1 receipt
    detail = client.get(f"/api/uploads/{up_a['id']}").json()
    assert detail["manual_edited_count"] == 1
    assert detail["receipts_count"] == 1
    assert detail["stored_in_r2"] is True

    # Rollback without force -> 409 Conflict
    blocked = client.delete(f"/api/uploads/{up_a['id']}")
    assert blocked.status_code == 409

    # Rollback with force=true & mocked R2 (even if R2 delete_object raises)
    mock_storage = MagicMock()
    mock_storage.delete_object.side_effect = RuntimeError("R2 timeout")
    with patch("app.routers.uploads.is_r2_enabled", return_value=True), patch(
        "app.routers.uploads.get_storage_client", return_value=mock_storage
    ):
        ok = client.delete(f"/api/uploads/{up_a['id']}?force=true")
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["deleted"] is True
    assert body["upload_id"] == up_a["id"]
    assert body["deleted_transactions"] == 3
    assert body["detached_receipts"] == 1
    assert body["r2_deleted"] is False
    mock_storage.delete_object.assert_called_once_with("uploads/a.pdf")

    # Verify up_b and manual tx are intact, receipt preserved with transaction_id IS NULL
    assert client.get(f"/api/uploads/{up_a['id']}").status_code == 404
    assert len(client.get(f"/api/transactions?upload_id={up_b['id']}").json()["items"]) == 1
    with get_conn(db_file) as conn:
        rec = conn.execute("SELECT transaction_id FROM receipts WHERE filename = 'boleta.jpg'").fetchone()
        assert rec is not None and rec["transaction_id"] is None
        manual_cnt = conn.execute("SELECT COUNT(*) FROM transactions WHERE upload_id IS NULL").fetchone()[0]
        assert manual_cnt == 1


def test_legacy_null_credit_card_upload_management(client: TestClient):
    card_a = _create_card(client, "CMR A", "1111")
    import os
    db_file = Path(os.environ["GASTOS_DB_PATH"])
    with get_conn(db_file) as conn:
        cur = conn.execute(
            "INSERT INTO uploads (filename, account_type, billing_cycle, credit_card_id, total_rows, inserted_rows) "
            "VALUES ('legacy.pdf', 'credit_cmr', '2026-10', NULL, 1, 1)"
        )
        up_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                titular_adicional, description_raw, description_clean, monto, valor_cuota, cuotas_pendientes,
                tx_type, categorized_by, upload_id, credit_card_id
            ) VALUES (
                'legacykey123', 0, 'credit_cmr', '2026-10-10', '2026-10', '2026-10',
                'Titular', 'COMPRA LEGACY', 'COMPRA LEGACY', 12000, 12000, 0,
                'gasto', 'uncategorized', ?, NULL
            )
            """,
            (up_id,),
        )

    detail = client.get(f"/api/uploads/{up_id}")
    assert detail.status_code == 200
    assert detail.json()["can_reassign_card"] is True

    reassign = client.patch(f"/api/uploads/{up_id}/credit-card", json={"credit_card_id": card_a})
    assert reassign.status_code == 200
    assert reassign.json()["updated_transactions"] == 1

    rb = client.delete(f"/api/uploads/{up_id}")
    assert rb.status_code == 200
    assert rb.json()["deleted_transactions"] == 1


def test_migration_v10_to_v11_creates_upload_id_index(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "v10.db"
    init_db(db_file)
    with get_conn(db_file) as conn:
        conn.execute("DROP INDEX IF EXISTS idx_tx_upload_id")
        conn.execute("PRAGMA user_version = 10")

    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app):
        pass

    with get_conn(db_file) as conn:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 11
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_tx_upload_id'"
        ).fetchone()
        assert idx is not None
