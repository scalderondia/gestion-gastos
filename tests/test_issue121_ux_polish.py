from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def _setup_client(monkeypatch, tmp_path):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "issue121.db"))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    return TestClient(app)


def test_transactions_sort_by_and_dir(monkeypatch, tmp_path):
    with _setup_client(monkeypatch, tmp_path) as client:
        cats = client.get("/api/categories").json()
        cat_id = cats[0]["id"] if cats else None

        txs = [
            {
                "purchase_date": "2026-08-01",
                "description": "Comercio Medio",
                "account_type": "credit_cmr",
                "monto": 20000,
                "valor_cuota": 20000,
                "tx_type": "gasto",
                "billing_cycle": "2026-08",
                "category_id": cat_id,
            },
            {
                "purchase_date": "2026-08-10",
                "description": "Comercio Grande",
                "account_type": "credit_cmr",
                "monto": 90000,
                "valor_cuota": 30000,
                "cuotas_pendientes": 3,
                "tx_type": "gasto",
                "billing_cycle": "2026-08",
                "category_id": cat_id,
            },
            {
                "purchase_date": "2026-08-05",
                "description": "Comercio Chico",
                "account_type": "credit_cmr",
                "monto": 5000,
                "valor_cuota": 5000,
                "tx_type": "gasto",
                "billing_cycle": "2026-08",
                "category_id": cat_id,
            },
        ]
        for tx in txs:
            assert client.post("/api/transactions/manual", json=tx).status_code == 200

        res_cuota_asc = client.get("/api/transactions?month=2026-08&sort_by=valor_cuota&sort_dir=asc")
        assert res_cuota_asc.status_code == 200
        assert [i["valor_cuota"] for i in res_cuota_asc.json()["items"]] == [5000, 20000, 30000]

        res_cuota_desc = client.get("/api/transactions?month=2026-08&sort_by=valor_cuota&sort_dir=desc")
        assert res_cuota_desc.status_code == 200
        assert [i["valor_cuota"] for i in res_cuota_desc.json()["items"]] == [30000, 20000, 5000]

        res_monto_desc = client.get("/api/transactions?month=2026-08&sort_by=monto&sort_dir=desc")
        assert res_monto_desc.status_code == 200
        assert [i["monto"] for i in res_monto_desc.json()["items"]] == [90000, 20000, 5000]

        res_date_asc = client.get("/api/transactions?month=2026-08&sort_by=purchase_date&sort_dir=asc")
        assert res_date_asc.status_code == 200
        assert [i["purchase_date"] for i in res_date_asc.json()["items"]] == [
            "2026-08-01",
            "2026-08-05",
            "2026-08-10",
        ]

        res_in_budget = client.get(
            "/api/transactions?month=2026-08&budget_scope=in_budget&sort_by=valor_cuota&sort_dir=asc"
        )
        assert res_in_budget.status_code == 200
        vals = [i["valor_cuota"] for i in res_in_budget.json()["items"]]
        assert vals == sorted(vals)


def test_analytics_summary_top_expenses_include_category_ids(monkeypatch, tmp_path):
    with _setup_client(monkeypatch, tmp_path) as client:
        cats = client.get("/api/categories").json()
        cat = next(c for c in cats if c.get("subcategories"))
        sub_id = cat["subcategories"][0]["id"]

        r = client.post(
            "/api/transactions/manual",
            json={
                "purchase_date": "2026-09-12",
                "description": "Compra Drilldown",
                "account_type": "credit_cmr",
                "monto": 45000,
                "valor_cuota": 45000,
                "tx_type": "gasto",
                "billing_cycle": "2026-09",
                "category_id": cat["id"],
                "subcategory_id": sub_id,
            },
        )
        assert r.status_code == 200

        summary = client.get("/api/analytics/summary?month=2026-09")
        assert summary.status_code == 200
        top = summary.json()["top_expenses"]
        assert len(top) >= 1
        item = next(x for x in top if x["description"] == "Compra Drilldown")
        assert item["category_id"] == cat["id"]
        assert item["subcategory_id"] == sub_id
