from __future__ import annotations

from pathlib import Path

import pytest

from app.analytics import compute_net_worth
from app.db import get_conn
from test_reconciliation import _insert_tx, _setup_client


def _set_billing(conn, tx_id: int, cycle: str) -> None:
    conn.execute("UPDATE transactions SET billing_cycle = ? WHERE id = ?", (cycle, tx_id))


def test_wallet_balance_matches_between_summary_and_net_worth(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('initial_balance_mercado_pago', '100000')")
            _insert_tx(conn, dedup_key="mp-in", account_type="mercado_pago", purchase_date="2026-11-02",
                       description="Abono", monto=50000, is_income=1, tx_type="ingreso")
            _insert_tx(conn, dedup_key="mp-pay", account_type="mercado_pago", purchase_date="2026-11-03",
                       description="Pago tarjeta", monto=30000, tx_type="pago_tarjeta")
            nw = compute_net_worth(conn)
        ana = client.get("/api/analytics/summary", params={"month": "2026-11"}).json()
        assert nw["assets"]["mercado_pago_balance"] == 120000
        assert ana["kpis"]["mercado_pago_balance"] == nw["assets"]["mercado_pago_balance"]


def test_inter_cycle_card_payment_counted_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            deb = _insert_tx(conn, dedup_key="d", account_type="debit_checking", purchase_date="2026-04-28",
                             description="Pago CMR", monto=80000, tx_type="pago_tarjeta")
            cmr = _insert_tx(conn, dedup_key="c", account_type="credit_cmr", purchase_date="2026-05-02",
                             description="Abono", monto=-80000, valor_cuota=-80000, tx_type="pago_tarjeta")
            _set_billing(conn, deb, "2026-04")
            _set_billing(conn, cmr, "2026-05")
            conn.execute(
                "INSERT INTO transaction_reconciliations (source_tx_id, target_tx_id, kind, status) "
                "VALUES (?, ?, 'card_payment', 'confirmed')", (deb, cmr),
            )
        total = 0
        for m in ("2026-04", "2026-05"):
            body = client.get("/api/analytics/summary", params={"month": m, "account_type": "all"}).json()
            total += body["kpis"]["payments_total"]
        assert total == 80000


def test_outgoing_debit_transfer_counts_as_spent_and_matrix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            _insert_tx(conn, dedup_key="inc", account_type="debit_checking", purchase_date="2026-11-01",
                       description="Sueldo", monto=1000000, is_income=1, tx_type="ingreso")
            _insert_tx(conn, dedup_key="tr", account_type="debit_checking", purchase_date="2026-11-05",
                       description="Transf a Juan", monto=200000, tx_type="transferencia",
                       categorized_by="uncategorized")
        ana = client.get("/api/analytics/summary", params={"month": "2026-11"}).json()
        assert ana["kpis"]["own_spent"] == 200000
        assert ana["kpis"]["savings_rate_pct"] == 80.0
        matrix = client.get("/api/analytics/category-matrix").json()
        assert matrix["month_totals"]["2026-11"] == 200000


def test_matrix_uses_monthly_budget_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            cid = conn.execute("SELECT id FROM categories ORDER BY id LIMIT 1").fetchone()["id"]
            conn.execute("UPDATE categories SET monthly_budget = 100000 WHERE id = ?", (cid,))
            conn.execute("INSERT INTO monthly_category_budgets (month, category_id, budget) VALUES ('2026-01', ?, 300000)", (cid,))
            for i, m in enumerate(("2026-01", "2026-02")):
                _insert_tx(conn, dedup_key=f"g{i}", account_type="debit_checking", purchase_date=f"{m}-10",
                           description="Gasto", monto=150000, category_id=cid)
        matrix = client.get("/api/analytics/category-matrix").json()
        row = next(r for r in matrix["rows"] if r["category_id"] == cid)
        assert row["budget_by_month"] == {"2026-01": 300000, "2026-02": 100000}
        assert row["months_over_budget"] == 1
        assert row["budget"] == 200000


def test_csv_export_supports_list_filters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, db_file = _setup_client(monkeypatch, tmp_path)
    with client:
        with get_conn(db_file) as conn:
            a = _insert_tx(conn, dedup_key="a", account_type="debit_checking", purchase_date="2026-01-10",
                           description="Uno", monto=1000)
            _insert_tx(conn, dedup_key="b", account_type="debit_checking", purchase_date="2026-02-10",
                       description="Dos", monto=2000)
            _insert_tx(conn, dedup_key="c", account_type="debit_checking", purchase_date="2026-03-10",
                       description="Tres", monto=3000)
            conn.execute("UPDATE transactions SET notes = 'nota especial' WHERE id = ?", (a,))
        res = client.get("/api/export/transactions.csv", params={"months": "2026-01,2026-02"})
        assert "Uno" in res.text and "Dos" in res.text and "Tres" not in res.text
        res = client.get("/api/export/transactions.csv", params={"search": "especial"})
        assert "Uno" in res.text and "Dos" not in res.text
        res = client.get("/api/export/transactions.csv", params={"budget_scope": "out_budget"})
        assert res.status_code == 200
