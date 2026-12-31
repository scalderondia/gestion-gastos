from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.analytics import compute_net_worth
from app.db import get_conn, init_db
from app.main import app
from app.migrations import CURRENT_SCHEMA_VERSION, migrate
from app.seed_data import seed_initial_data


def _setup_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[TestClient, Path]:
    db_file = tmp_path / "reconcile_test.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)
    return TestClient(app), db_file


def _insert_tx(
    conn: sqlite3.Connection,
    *,
    dedup_key: str,
    account_type: str,
    purchase_date: str,
    description: str,
    monto: int,
    valor_cuota: int | None = None,
    is_income: int = 0,
    tx_type: str = "gasto",
    categorized_by: str = "auto_rule",
    category_id: int | None = None,
    credit_card_id: int | None = None,
) -> int:
    ym = purchase_date[:7]
    vc = valor_cuota if valor_cuota is not None else monto
    cur = conn.execute(
        """
        INSERT INTO transactions (
            dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
            description_raw, description_clean, titular_adicional, monto, is_income,
            cuotas_pendientes, valor_cuota, tx_type, category_id, categorized_by, credit_card_id
        ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, 'Titular', ?, ?, 0, ?, ?, ?, ?, ?)
        """,
        (
            dedup_key,
            account_type,
            purchase_date,
            ym,
            ym,
            description,
            description,
            monto,
            is_income,
            vc,
            tx_type,
            category_id,
            categorized_by,
            credit_card_id,
        ),
    )
    return int(cur.lastrowid)


def test_auto_reconcile_card_payment_and_analytics_dedup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            debit_id = _insert_tx(
                conn,
                dedup_key="deb-pay-1",
                account_type="debit_checking",
                purchase_date="2026-11-10",
                description="TRANSF PARA PAGO TARJETA CMR",
                monto=120000,
                is_income=0,
                tx_type="transferencia",
                categorized_by="uncategorized",
            )
            cmr_id = _insert_tx(
                conn,
                dedup_key="cmr-pay-1",
                account_type="credit_cmr",
                purchase_date="2026-11-10",
                description="PAGO EN LINEA CMR",
                monto=-120000,
                valor_cuota=-120000,
                is_income=0,
                tx_type="pago_tarjeta",
                categorized_by="auto_rule",
            )

        res = client.post("/api/reconciliations/run", json={"month": "2026-11"})
        assert res.status_code == 200
        body = res.json()
        assert body["auto_confirmed"] == 1
        assert body["suggested"] == 0

        # Idempotent on second run
        res2 = client.post("/api/reconciliations/run", json={"month": "2026-11"})
        assert res2.status_code == 200
        assert res2.json()["auto_confirmed"] == 0
        assert res2.json()["suggested"] == 0

        with get_conn(db_file) as conn:
            deb_row = conn.execute("SELECT tx_type, categorized_by FROM transactions WHERE id = ?", (debit_id,)).fetchone()
            assert deb_row["tx_type"] == "pago_tarjeta"
            assert deb_row["categorized_by"] == "auto_reconciled"
            rec = conn.execute(
                "SELECT * FROM transaction_reconciliations WHERE source_tx_id = ? AND target_tx_id = ?",
                (debit_id, cmr_id),
            ).fetchone()
            assert rec is not None
            assert rec["kind"] == "card_payment"
            assert rec["status"] == "confirmed"

        # Analytics in 'all' view should count payment once (120000, not 240000)
        ana = client.get("/api/analytics/summary", params={"month": "2026-11", "account_type": "all"}).json()
        assert ana["kpis"]["payments_total"] == 120000
        assert ana["kpis"]["own_spent"] == 0

        # Single account view keeps its own total
        ana_deb = client.get("/api/analytics/summary", params={"month": "2026-11", "account_type": "debit_checking"}).json()
        assert ana_deb["kpis"]["payments_total"] == 120000


def test_refund_not_matched_as_card_payment_and_pago_anticipado(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            conn.execute(
                "INSERT INTO credit_cards (name, bank, last4, credit_limit) VALUES ('CMR Visa', 'Falabella', '1111', 1000000)"
            )
            card_id = int(conn.execute("SELECT id FROM credit_cards WHERE last4='1111'").fetchone()["id"])
            # Refund in CMR should NOT match a debit expense of the same amount
            _insert_tx(
                conn,
                dedup_key="deb-exp-ref",
                account_type="debit_checking",
                purchase_date="2026-11-12",
                description="COMPRA FARMACIA",
                monto=15000,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            _insert_tx(
                conn,
                dedup_key="cmr-refund-1",
                account_type="credit_cmr",
                purchase_date="2026-11-12",
                description="DEVOLUCION COMPRA",
                monto=-15000,
                valor_cuota=-15000,
                is_income=0,
                tx_type="gasto",
                categorized_by="auto_rule",
                credit_card_id=card_id,
            )
            # Pago anticipado with card last4
            deb_ep = _insert_tx(
                conn,
                dedup_key="deb-ep-1",
                account_type="debit_checking",
                purchase_date="2026-11-14",
                description="PAGO ANTICIPADO TARJETA 1111",
                monto=50000,
                is_income=0,
                tx_type="transferencia",
                categorized_by="uncategorized",
            )
            _insert_tx(
                conn,
                dedup_key="cmr-ep-1",
                account_type="credit_cmr",
                purchase_date="2026-11-14",
                description="PAGO ANTICIPADO",
                monto=-50000,
                valor_cuota=-50000,
                is_income=0,
                tx_type="pago_anticipado",
                categorized_by="auto_rule",
                credit_card_id=card_id,
            )

        res = client.post("/api/reconciliations/run", json={"month": "2026-11"}).json()
        assert res["auto_confirmed"] == 1
        assert res["suggested"] == 0
        with get_conn(db_file) as conn:
            row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (deb_ep,)).fetchone()
            assert row["tx_type"] == "pago_anticipado"


def test_auto_reconcile_internal_transfer_preserves_wallet_balance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            _insert_tx(
                conn,
                dedup_key="deb-mp-out",
                account_type="debit_checking",
                purchase_date="2026-11-05",
                description="TRASPASO A MERCADO PAGO",
                monto=80000,
                is_income=0,
                tx_type="transferencia",
                categorized_by="uncategorized",
            )
            mp_in = _insert_tx(
                conn,
                dedup_key="mp-in-1",
                account_type="mercado_pago",
                purchase_date="2026-11-05",
                description="INGRESO TRANSFERENCIA BANCO",
                monto=80000,
                is_income=1,
                tx_type="ingreso",
                categorized_by="uncategorized",
            )

        res = client.post("/api/reconciliations/run", json={"month": "2026-11"}).json()
        assert res["auto_confirmed"] == 1

        with get_conn(db_file) as conn:
            mp_row = conn.execute("SELECT tx_type, is_income FROM transactions WHERE id = ?", (mp_in,)).fetchone()
            assert mp_row["tx_type"] == "traspaso_propio"
            assert mp_row["is_income"] == 1
            nw = compute_net_worth(conn)
            assert nw["assets"]["mercado_pago_balance"] == 80000

        ana = client.get("/api/analytics/summary", params={"month": "2026-11", "account_type": "all"}).json()
        assert ana["kpis"]["own_spent"] == 0
        assert ana["kpis"]["income_total"] == 0
        assert ana["kpis"]["self_transfers_total"] == 80000
        assert ana["kpis"]["mercado_pago_balance"] == 80000


def test_suggestions_for_ambiguous_or_manual_or_no_keyword(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            cat_id = int(conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"])
            # 1. No keyword + 3 days apart -> suggested
            _insert_tx(
                conn,
                dedup_key="deb-nokw",
                account_type="debit_checking",
                purchase_date="2026-11-01",
                description="CARGO VARIOS",
                monto=33000,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            _insert_tx(
                conn,
                dedup_key="mp-nokw",
                account_type="mercado_pago",
                purchase_date="2026-11-03",
                description="ABONO RECIBIDO",
                monto=33000,
                is_income=1,
                tx_type="ingreso",
                categorized_by="uncategorized",
            )
            # 2. Ambiguous tie (two identical debit charges on same day for same amount) -> suggested
            _insert_tx(
                conn,
                dedup_key="deb-tie-1",
                account_type="debit_checking",
                purchase_date="2026-11-06",
                description="TRASPASO A MERCADO PAGO",
                monto=44000,
                is_income=0,
                tx_type="transferencia",
                categorized_by="uncategorized",
            )
            _insert_tx(
                conn,
                dedup_key="deb-tie-2",
                account_type="debit_checking",
                purchase_date="2026-11-06",
                description="TRASPASO A MERCADO PAGO",
                monto=44000,
                is_income=0,
                tx_type="transferencia",
                categorized_by="uncategorized",
            )
            _insert_tx(
                conn,
                dedup_key="mp-tie",
                account_type="mercado_pago",
                purchase_date="2026-11-06",
                description="ABONO MERCADO PAGO",
                monto=44000,
                is_income=1,
                tx_type="ingreso",
                categorized_by="uncategorized",
            )
            # 3. Manual categorized expense -> must NOT overwrite automatically
            _insert_tx(
                conn,
                dedup_key="deb-man",
                account_type="debit_checking",
                purchase_date="2026-11-08",
                description="TRASPASO MERCADO PAGO",
                monto=55000,
                is_income=0,
                tx_type="gasto",
                categorized_by="manual",
                category_id=cat_id,
            )
            _insert_tx(
                conn,
                dedup_key="mp-man",
                account_type="mercado_pago",
                purchase_date="2026-11-08",
                description="ABONO MERCADO PAGO",
                monto=55000,
                is_income=1,
                tx_type="ingreso",
                categorized_by="uncategorized",
            )

        res = client.post("/api/reconciliations/run", json={"month": "2026-11"}).json()
        assert res["auto_confirmed"] == 0
        assert res["suggested"] == 3

        ana = client.get("/api/analytics/summary", params={"month": "2026-11", "account_type": "all"}).json()
        assert ana["kpis"]["pending_reconciliations_count"] == 3


def test_reconciliation_api_confirm_reject_manual_unlink_cascade(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            s1 = _insert_tx(
                conn,
                dedup_key="deb-s1",
                account_type="debit_checking",
                purchase_date="2026-11-02",
                description="CARGO DESCONOCIDO",
                monto=21000,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            t1 = _insert_tx(
                conn,
                dedup_key="cash-t1",
                account_type="cash",
                purchase_date="2026-11-04",
                description="EFECTIVO CAJA",
                monto=21000,
                is_income=1,
                tx_type="ingreso",
                categorized_by="uncategorized",
            )

        client.post("/api/reconciliations/run", json={"month": "2026-11"})
        items = client.get("/api/reconciliations", params={"status": "suggested"}).json()["items"]
        assert len(items) == 1
        rec_id = items[0]["id"]

        # Confirm
        c_res = client.post(f"/api/reconciliations/{rec_id}/confirm")
        assert c_res.status_code == 200
        assert c_res.json()["status"] == "confirmed"

        # Transaction list includes reconciliation annotation
        txs = client.get("/api/transactions", params={"month": "2026-11"}).json()["items"]
        by_id = {tx["id"]: tx for tx in txs}
        assert by_id[s1]["reconciliation_status"] == "confirmed"
        assert by_id[s1]["reconciliation_counterpart_id"] == t1

        # Unlink restores prev_source_tx_type & suppresses auto re-match
        d_res = client.delete(f"/api/reconciliations/{rec_id}", params={"suppress_auto": "true"})
        assert d_res.status_code == 200
        with get_conn(db_file) as conn:
            s1_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (s1,)).fetchone()
            assert s1_row["tx_type"] == "gasto"
        re_run = client.post("/api/reconciliations/run", json={"month": "2026-11"}).json()
        assert re_run["auto_confirmed"] == 0
        assert re_run["suggested"] == 0

        # Manual link + ON DELETE CASCADE
        m_res = client.post(
            "/api/reconciliations/manual",
            json={"source_tx_id": s1, "target_tx_id": t1, "kind": "internal_transfer"},
        )
        assert m_res.status_code == 200
        assert m_res.json()["status"] == "confirmed"

        with get_conn(db_file) as conn:
            conn.execute("DELETE FROM transactions WHERE id = ?", (s1,))
            cnt = conn.execute("SELECT COUNT(*) FROM transaction_reconciliations").fetchone()[0]
            assert cnt == 0


def test_migration_v10_to_v11_lifespan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_file = tmp_path / "v10.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)
    with get_conn(db_file) as conn:
        conn.execute("DROP TABLE IF EXISTS transaction_reconciliations")
        conn.execute("PRAGMA user_version = 10")

    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200

    with get_conn(db_file) as conn:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver == CURRENT_SCHEMA_VERSION
        assert CURRENT_SCHEMA_VERSION >= 11
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='transaction_reconciliations'"
        ).fetchone()
        assert tbl is not None


def test_card_payment_normalizes_target_tx_type_and_dismisses_stale_suggestions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = tmp_path / "card_target_norm.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)

    with TestClient(app) as client:
        with get_conn(db_file) as conn:
            src_id = _insert_tx(
                conn,
                dedup_key="deb-pay-norm",
                account_type="debit_checking",
                purchase_date="2026-12-05",
                description="TRANSF PAGO TARJETA CMR",
                monto=55000,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            tgt_id = _insert_tx(
                conn,
                dedup_key="cmr-pay-norm",
                account_type="credit_cmr",
                purchase_date="2026-12-05",
                description="ABONO CUENTA",
                monto=55000,
                valor_cuota=-55000,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            other_src = _insert_tx(
                conn,
                dedup_key="deb-other-sugg",
                account_type="debit_checking",
                purchase_date="2026-11-30",
                description="MOVIMIENTO GENERICO",
                monto=55000,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            # Insert a stale suggestion referencing tgt_id
            conn.execute(
                """
                INSERT INTO transaction_reconciliations (
                    source_tx_id, target_tx_id, kind, status, confidence, match_reason,
                    prev_source_tx_type, prev_target_tx_type, created_by
                ) VALUES (?, ?, 'card_payment', 'suggested', 75, 'test_stale', 'gasto', 'gasto', 'auto')
                """,
                (other_src, tgt_id),
            )

        # Empty month summary still reports pending_reconciliations_count
        empty_summary = client.get("/api/analytics/summary", params={"month": "2026-01"}).json()
        assert empty_summary["kpis"]["pending_reconciliations_count"] == 1

        # Manual link normalizes both src and tgt tx_type to pago_tarjeta and dismisses stale suggestion
        m_res = client.post(
            "/api/reconciliations/manual",
            json={"source_tx_id": src_id, "target_tx_id": tgt_id, "kind": "card_payment"},
        )
        assert m_res.status_code == 200
        rec_id = m_res.json()["id"]

        with get_conn(db_file) as conn:
            src_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (src_id,)).fetchone()
            tgt_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (tgt_id,)).fetchone()
            assert src_row["tx_type"] == "pago_tarjeta"
            assert tgt_row["tx_type"] == "pago_tarjeta"
            pending = conn.execute(
                "SELECT COUNT(*) FROM transaction_reconciliations WHERE status = 'suggested'"
            ).fetchone()[0]
            assert pending == 0

        summary = client.get("/api/analytics/summary", params={"month": "2026-12"}).json()
        assert summary["kpis"]["own_spent"] == 0
        assert summary["kpis"]["payments_total"] == 55000
        assert summary["kpis"]["pending_reconciliations_count"] == 0

        # Unlink restores both prev_source_tx_type and prev_target_tx_type
        d_res = client.delete(f"/api/reconciliations/{rec_id}")
        assert d_res.status_code == 200
        with get_conn(db_file) as conn:
            tgt_row = conn.execute("SELECT tx_type FROM transactions WHERE id = ?", (tgt_id,)).fetchone()
            assert tgt_row["tx_type"] == "gasto"


def test_card_payment_holiday_window_suggests_with_keyword_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = tmp_path / "holiday_window.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)

    with TestClient(app) as client:
        with get_conn(db_file) as conn:
            # 5 days apart (e.g., 30/12 in CMR vs 04/01 in CC over New Year's weekend) with payment keyword
            src_kw = _insert_tx(
                conn,
                dedup_key="deb-holiday-kw",
                account_type="debit_checking",
                purchase_date="2027-01-04",
                description="Transf para Pago Tarjeta CMR",
                monto=3708780,
                is_income=0,
                tx_type="pago_tarjeta",
                categorized_by="rule",
            )
            tgt_kw = _insert_tx(
                conn,
                dedup_key="cmr-holiday-kw",
                account_type="credit_cmr",
                purchase_date="2026-12-30",
                description="PAGO TARJETA CMR",
                monto=3708780,
                valor_cuota=-3708780,
                is_income=0,
                tx_type="pago_tarjeta",
                categorized_by="rule",
            )
            # 5 days apart WITHOUT payment keyword should NOT be suggested
            _insert_tx(
                conn,
                dedup_key="deb-holiday-nokw",
                account_type="debit_checking",
                purchase_date="2027-01-04",
                description="MOVIMIENTO GENERICO",
                monto=123456,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )
            _insert_tx(
                conn,
                dedup_key="cmr-holiday-nokw",
                account_type="credit_cmr",
                purchase_date="2026-12-30",
                description="ABONO GENERICO",
                monto=123456,
                valor_cuota=-123456,
                is_income=0,
                tx_type="gasto",
                categorized_by="uncategorized",
            )

        res = client.post("/api/reconciliations/run", json={"month": "2027-01"})
        assert res.status_code == 200
        data = res.json()
        assert data["auto_confirmed"] == 0
        assert data["suggested"] == 1

        with get_conn(db_file) as conn:
            rows = conn.execute(
                "SELECT source_tx_id, target_tx_id, kind, status, confidence, match_reason FROM transaction_reconciliations"
            ).fetchall()
            assert len(rows) == 1
            r = dict(rows[0])
            assert r == {
                "source_tx_id": src_kw,
                "target_tx_id": tgt_kw,
                "kind": "card_payment",
                "status": "suggested",
                "confidence": 82,
                "match_reason": "exact_amount+5d+payment_kw",
            }
