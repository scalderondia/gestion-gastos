from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_category_matrix_and_transactions_eligible_months(tmp_path, monkeypatch):
    db_path = tmp_path / "test_eligible_months.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))

    with TestClient(app) as client:
        cats = client.get("/api/categories").json()
        food = next(c for c in cats if "Aliment" in c["name"])
        cat_id = food["id"]

        # Create transactions in 3 discontinuous/continuous closed months: 2025-08, 2025-09, 2025-10
        txs = [
            ("2025-08-10", "2025-08", "Compra Agosto", 100000),
            ("2025-09-10", "2025-09", "Compra Septiembre Atipica", 500000),
            ("2025-10-10", "2025-10", "Compra Octubre", 200000),
        ]
        for date_s, cycle, desc, amount in txs:
            resp = client.post(
                "/api/transactions/manual",
                json={
                    "purchase_date": date_s,
                    "billing_cycle": cycle,
                    "description": desc,
                    "monto": amount,
                    "account_type": "debit_checking",
                    "tx_type": "gasto",
                    "category_id": cat_id,
                },
            )
            assert resp.status_code == 200, resp.text

        # Default (all closed months): avg = (100k + 500k + 200k) / 3 = 266667
        r_all = client.get("/api/analytics/category-matrix")
        assert r_all.status_code == 200
        d_all = r_all.json()
        assert d_all["months"] == ["2025-08", "2025-09", "2025-10"]
        assert d_all["available_months"] == ["2025-08", "2025-09", "2025-10"]
        assert d_all["avg_total"] == 266667

        # Eligible discontinuous months: 2025-08 and 2025-10 -> avg = (100k + 200k) / 2 = 150000
        r_sub = client.get("/api/analytics/category-matrix?months=2025-08,2025-10")
        assert r_sub.status_code == 200
        d_sub = r_sub.json()
        assert d_sub["months"] == ["2025-08", "2025-10"]
        assert d_sub["closed_months"] == ["2025-08", "2025-10"]
        assert d_sub["available_months"] == ["2025-08", "2025-09", "2025-10"]
        assert d_sub["avg_total"] == 150000
        assert d_sub["median_total"] == 150000
        food_row = next(r for r in d_sub["rows"] if r["category_id"] == cat_id)
        assert food_row["avg"] == 150000
        assert food_row["min_month"] == 100000
        assert food_row["max_month"] == 200000

        # Empty months filter -> 0 averages, available_months preserved
        r_empty = client.get("/api/analytics/category-matrix?months=")
        assert r_empty.status_code == 200
        d_empty = r_empty.json()
        assert d_empty["months"] == []
        assert d_empty["available_months"] == ["2025-08", "2025-09", "2025-10"]
        assert d_empty["avg_total"] == 0

        # Drill-down /api/transactions?months=2025-08,2025-10 excludes 2025-09
        r_tx = client.get(f"/api/transactions?months=2025-08,2025-10&category_id={cat_id}")
        assert r_tx.status_code == 200
        items = r_tx.json()["items"]
        descs = {it["description_raw"] for it in items}
        assert "Compra Agosto" in descs
        assert "Compra Octubre" in descs
        assert "Compra Septiembre Atipica" not in descs
