from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import auth as auth_mod
from app.main import app


@pytest.fixture()
def router_client(tmp_path, monkeypatch):
    db_path = tmp_path / "routers_cov.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    auth_mod.reset_rate_limiter()
    with TestClient(app) as client:
        yield client
    auth_mod.reset_rate_limiter()


@pytest.fixture()
def auth_router_client(tmp_path, monkeypatch):
    db_path = tmp_path / "routers_auth_cov.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    monkeypatch.setenv("JWT_SECRET", "super-secret-test-key-at-least-32-chars-long")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    auth_mod.reset_rate_limiter()
    with TestClient(app) as client:
        yield client
    auth_mod.reset_rate_limiter()


def test_categories_subcategories_rules_and_budgets_coverage(router_client):
    # Create, duplicate, update 404, delete 200 & 404
    r_cat = router_client.post("/api/categories", json={"name": "Categoría Única Test", "color": "#112233", "monthly_budget": 50000})
    assert r_cat.status_code == 200
    cat_id = r_cat.json()["id"]

    assert router_client.post("/api/categories", json={"name": "Categoría Única Test", "color": "#112233", "monthly_budget": 50000}).status_code == 400
    assert router_client.patch("/api/categories/999999", json={"name": "X"}).status_code == 404

    # Subcategory: 404 parent, 201 create, 400 duplicate, 200 delete, 404 delete
    assert router_client.post("/api/categories/999999/subcategories", json={"name": "Vet"}).status_code == 404
    r_sub = router_client.post(f"/api/categories/{cat_id}/subcategories", json={"name": "Veterinario"})
    assert r_sub.status_code == 200
    sub_id = r_sub.json()["id"]
    assert router_client.post(f"/api/categories/{cat_id}/subcategories", json={"name": "Veterinario"}).status_code == 400
    assert router_client.delete(f"/api/subcategories/{sub_id}").status_code == 200
    assert router_client.delete(f"/api/subcategories/{sub_id}").status_code == 404

    # Monthly budget override: 404, set custom, reset to default -> has_monthly_override=False, negative -> 422
    assert router_client.put("/api/budgets/2026-03/999999", json={"budget": 10000}).status_code == 404
    assert router_client.put(f"/api/budgets/2026-03/{cat_id}", json={"budget": -1}).status_code == 422
    r_ov = router_client.put(f"/api/budgets/2026-03/{cat_id}", json={"budget": 75000})
    assert r_ov.status_code == 200
    assert r_ov.json()["has_monthly_override"] is True
    r_reset = router_client.put(f"/api/budgets/2026-03/{cat_id}", json={"budget": 50000})
    assert r_reset.status_code == 200
    assert r_reset.json()["has_monthly_override"] is False

    # Delete category 200 & 404
    assert router_client.delete(f"/api/categories/{cat_id}").status_code == 200
    assert router_client.delete(f"/api/categories/{cat_id}").status_code == 404

    # Rules: whitespace 400, create with apply_now=False, update 404, empty pattern 400, clear flags, delete 200 & 404
    assert router_client.post("/api/rules", json={"pattern": "   ", "tx_type": "gasto"}).status_code == 400
    r_rule = router_client.post(
        "/api/rules",
        json={"pattern": "PETSHOP", "tx_type": "terceros", "third_party_name": "Juan", "apply_now": False},
    )
    assert r_rule.status_code == 200
    rule_json = r_rule.json()
    rule_id = rule_json["id"] if "id" in rule_json else rule_json["rule"]["id"]

    assert router_client.patch("/api/rules/999999", json={"pattern": "X"}).status_code == 404
    assert router_client.patch(f"/api/rules/{rule_id}", json={"pattern": "  "}).status_code == 400
    r_upd = router_client.patch(
        f"/api/rules/{rule_id}",
        json={
            "tx_type": "gasto",
            "clear_category": True,
            "clear_subcategory": True,
            "clear_amount_range": True,
            "exclude_from_summary": True,
        },
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["third_party_name"] is None
    assert r_upd.json()["exclude_from_summary"] == 1

    assert router_client.delete(f"/api/rules/{rule_id}").status_code == 200
    assert router_client.delete(f"/api/rules/{rule_id}").status_code == 404

    # Rule suggestions endpoint + validation
    assert router_client.get("/api/rules/suggestions").status_code == 200
    assert router_client.get("/api/rules/suggestions?min_count=1").status_code == 422


def test_settings_credit_cards_and_fixed_expenses_coverage(router_client):
    # Settings validation & persistence
    assert router_client.patch("/api/settings", json={"cmr_credit_limit": -100}).status_code == 422
    assert router_client.patch("/api/settings", json={"investment_balance_fintual": -1}).status_code == 422
    assert router_client.patch("/api/settings", json={"emergency_fund_target_months": 0}).status_code == 422
    assert router_client.patch("/api/settings", json={"emergency_fund_target_months": 25}).status_code == 422

    r_set = router_client.patch(
        "/api/settings",
        json={"investment_balance_fintual": 1500000, "emergency_fund_target_months": 6},
    )
    assert r_set.status_code == 200
    assert r_set.json()["investment_balance_fintual"] == 1500000
    assert r_set.json()["emergency_fund_target_months"] == 6

    # Credit cards: create, duplicate 400, PUT alias, empty body, active_only filter
    c1 = router_client.post("/api/credit-cards", json={"name": "Visa Test", "credit_limit": 1000000})
    assert c1.status_code == 201
    c1_id = c1.json()["id"]
    c2 = router_client.post("/api/credit-cards", json={"name": "Master Test", "credit_limit": 500000})
    assert c2.status_code == 201
    c2_id = c2.json()["id"]

    assert router_client.post("/api/credit-cards", json={"name": "Visa Test"}).status_code == 400
    assert router_client.put(f"/api/credit-cards/{c1_id}", json={"credit_limit": 1200000}).status_code == 200
    assert router_client.patch(f"/api/credit-cards/{c1_id}", json={}).status_code == 200
    assert router_client.patch(f"/api/credit-cards/{c2_id}", json={"name": "Visa Test"}).status_code == 400

    # Deactivate c2 and check active_only=true
    assert router_client.patch(f"/api/credit-cards/{c2_id}", json={"is_active": False}).status_code == 200
    active_cards = router_client.get("/api/credit-cards?active_only=true").json()
    assert all(c["is_active"] == 1 for c in active_cards)

    # Fixed expenses: create with messy active_months, update, 404s
    fx = router_client.post(
        "/api/fixed-expenses",
        json={"name": "Contribuciones", "amount": 120000, "active_months": "0,13,abc,6,3,3"},
    )
    assert fx.status_code == 200
    fx_id = fx.json()["id"]
    assert fx.json()["active_months"] == "3,6"

    fx_upd = router_client.patch(f"/api/fixed-expenses/{fx_id}", json={"amount": 130000, "active_months": None})
    assert fx_upd.status_code == 200
    assert fx_upd.json()["amount"] == 130000
    assert fx_upd.json()["active_months"] is None

    assert router_client.patch("/api/fixed-expenses/999999", json={"amount": 1}).status_code == 404
    assert router_client.delete(f"/api/fixed-expenses/{fx_id}").status_code == 200
    assert router_client.delete("/api/fixed-expenses/999999").status_code == 404


def test_transactions_filters_manual_bulk_split_and_csv_coverage(router_client):
    # Analytics empty DB check before creating transactions
    empty_sum = router_client.get("/api/analytics/summary").json()
    assert empty_sum["kpis"]["own_spent"] == 0

    # Manual tx errors: invalid date 400, missing card 404
    assert router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "bad-date", "description": "X", "monto": 1000, "account_type": "credit_cmr"},
    ).status_code == 400
    assert router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-03-10", "description": "X", "monto": 1000, "account_type": "credit_cmr", "credit_card_id": 999999},
    ).status_code == 404

    # pago_anticipado on credit_cmr forces negative monto/valor_cuota
    pa = router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-03-10", "description": "Abono anticipado", "monto": 25000, "account_type": "credit_cmr", "tx_type": "pago_anticipado"},
    )
    assert pa.status_code == 200
    pa_json = pa.json()
    assert (pa_json.get("monto") if "monto" in pa_json else pa_json["transaction"]["monto"]) == -25000

    # Duplicate manual tx increments occurrence_index
    d1 = router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-03-11", "description": "Cafe", "monto": 3500, "account_type": "debit_checking", "notes": "especial_nota"},
    )
    d2 = router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-03-11", "description": "Cafe", "monto": 3500, "account_type": "debit_checking"},
    )
    assert d1.status_code == 200 and d2.status_code == 200
    d1_json = d1.json()
    d2_json = d2.json()
    assert (d2_json.get("occurrence_index") if "occurrence_index" in d2_json else d2_json["transaction"]["occurrence_index"]) == 2
    tx1_id = d1_json["id"] if "id" in d1_json else d1_json["transaction"]["id"]
    tx2_id = d2_json["id"] if "id" in d2_json else d2_json["transaction"]["id"]

    # Filters on GET /api/transactions
    assert len(router_client.get("/api/transactions?month_mode=purchase_month&month=2026-03").json()["items"]) >= 3
    assert len(router_client.get("/api/transactions?titular=Titular&category_id=none&subcategory_id=none&only_uncategorized=true").json()["items"]) >= 1
    assert len(router_client.get("/api/transactions?search=especial_nota").json()["items"]) == 1
    assert router_client.get("/api/transactions?budget_scope=in_budget").status_code == 200
    assert router_client.get("/api/transactions?budget_scope=out_budget").status_code == 200

    # Single PATCH edge cases: 404, invalid regex rule -> 400, negative cuotas -> 422
    assert router_client.patch("/api/transactions/999999", json={"notes": "x"}).status_code == 404
    assert router_client.patch(
        f"/api/transactions/{tx1_id}",
        json={"save_rule": True, "rule_pattern": "[unclosed", "rule_match_type": "regex"},
    ).status_code == 400
    assert router_client.patch(f"/api/transactions/{tx1_id}", json={"cuotas_pendientes": -1}).status_code == 422

    # Bulk update & bulk delete validation
    assert router_client.patch("/api/transactions/bulk", json={"ids": list(range(1, 502))}).status_code == 422
    assert router_client.patch("/api/transactions/bulk", json={"ids": [tx1_id], "clear_category": True, "clear_subcategory": True}).status_code == 200
    assert router_client.post("/api/transactions/bulk-delete", json={"ids": []}).status_code == 422
    assert router_client.post("/api/transactions/bulk-delete", json={"ids": [999999]}).json()["deleted_count"] == 0

    # Split 404 & 400 when not split
    assert router_client.get("/api/transactions/999999/split").status_code == 404
    assert router_client.delete("/api/transactions/999999/split").status_code == 404
    assert router_client.delete(f"/api/transactions/{tx1_id}/split").status_code == 400

    # CSV export filters & Content-Disposition sanitization
    csv_resp = router_client.get("/api/export/transactions.csv?month=2026-03/../etc&month_mode=purchase_month&only_uncategorized=true&search=Cafe")
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")
    assert ".." not in csv_resp.headers.get("content-disposition", "")

    # Delete transaction 200 & 404
    assert router_client.delete(f"/api/transactions/{tx2_id}").status_code == 200
    assert router_client.delete(f"/api/transactions/{tx2_id}").status_code == 404

    # Analytics summary & matrix filters
    assert router_client.get("/api/analytics/summary?month=2099-01&month_mode=purchase_month&titular=Titular").status_code == 200
    assert router_client.get("/api/analytics/category-matrix?month_mode=purchase_month&titular=Titular&account_type=debit_checking").status_code == 200


def test_projections_reconciliations_and_uploads_coverage(router_client):
    # Projections
    assert router_client.get("/api/projections?titular=Titular&scenario=history").status_code == 200
    assert router_client.get("/api/projections?months_ahead=0").status_code == 422
    assert router_client.put("/api/projections/partner-income/2026-03", json={"amount": -10}).status_code == 422
    assert router_client.put("/api/projections/partner-income/2026-03", json={"amount": 400000}).status_code == 200
    assert router_client.post("/api/projections/sync-variable-history").status_code == 200
    assert router_client.post("/api/pending-items/import-third-party?month=2026-03").status_code == 200

    assert router_client.get("/api/pending-items").status_code == 422
    assert router_client.get("/api/pending-items?month=2099-12").status_code == 200
    assert router_client.patch("/api/pending-items/999999", json={"is_done": True}).status_code == 404
    assert router_client.delete("/api/pending-items/999999").status_code == 404

    pi = router_client.post("/api/pending-items", json={"month": "2026-03", "name": "Luz", "amount": 30000})
    assert pi.status_code == 200
    pi_id = pi.json()["id"]
    pi_done = router_client.patch(f"/api/pending-items/{pi_id}", json={"is_done": True})
    assert pi_done.status_code == 200
    assert pi_done.json()["settled_month"] == "2026-03"

    # Reconciliations
    assert router_client.get("/api/reconciliations?status=all").status_code == 200
    assert router_client.get("/api/reconciliations?status=invalid").status_code == 422
    assert router_client.post("/api/reconciliations/run", json={}).status_code == 200
    assert router_client.post("/api/reconciliations/run", json={"month": "bad"}).status_code == 422
    assert router_client.post("/api/reconciliations/999999/confirm").status_code == 404
    assert router_client.post("/api/reconciliations/999999/reject").status_code == 404
    assert router_client.delete("/api/reconciliations/999999").status_code == 404

    t1_j = router_client.post("/api/transactions/manual", json={"purchase_date": "2026-03-10", "description": "Traspaso", "monto": 10000, "account_type": "debit_checking"}).json()
    t2_j = router_client.post("/api/transactions/manual", json={"purchase_date": "2026-03-10", "description": "Pago", "monto": -10000, "account_type": "credit_cmr"}).json()
    t1 = t1_j["id"] if "id" in t1_j else t1_j["transaction"]["id"]
    t2 = t2_j["id"] if "id" in t2_j else t2_j["transaction"]["id"]
    assert router_client.post("/api/reconciliations/manual", json={"source_tx_id": t1, "target_tx_id": t1, "kind": "card_payment"}).status_code == 400
    assert router_client.post("/api/reconciliations/manual", json={"source_tx_id": 999999, "target_tx_id": t2, "kind": "card_payment"}).status_code == 404
    rec = router_client.post("/api/reconciliations/manual", json={"source_tx_id": t1, "target_tx_id": t2, "kind": "card_payment"})
    assert rec.status_code == 200
    rec_id = rec.json()["id"]
    assert router_client.post(f"/api/reconciliations/{rec_id}/reject").status_code == 200

    # Uploads & receipts error paths
    assert router_client.post("/api/uploads/pdf", files={"file": ("empty.csv", b"", "text/csv")}).status_code == 400
    assert router_client.post("/api/uploads/pdf", data={"parser_id": "unknown_parser"}, files={"file": ("a.csv", b"a;b\n1;2", "text/csv")}).status_code == 400
    assert router_client.post("/api/uploads/pdf", data={"credit_card_id": "999999"}, files={"file": ("a.pdf", b"%PDF-1.4...", "application/pdf")}).status_code == 400
    assert router_client.post("/api/uploads/pdf/debit", files={"file": ("not_pdf.txt", b"hello", "text/plain")}).status_code == 400
    assert router_client.get("/api/uploads?limit=0").status_code == 422
    assert router_client.patch("/api/uploads/999999/credit-card", json={"credit_card_id": 1}).status_code == 404
    assert router_client.delete("/api/uploads/999999").status_code == 404
    assert router_client.get("/api/uploads/999999/download-url").status_code == 404
    assert router_client.get("/api/receipts?limit=0").status_code == 422
    assert router_client.delete("/api/receipts/999999").status_code == 404


def test_auth_and_billing_routers_coverage(auth_router_client):
    # Refresh without cookie -> 401
    assert auth_router_client.post("/api/auth/refresh").status_code == 401

    # Register & login
    reg = auth_router_client.post(
        "/api/auth/register",
        json={"email": "router_auth@example.com", "password": "Password123!", "display_name": "   "},
    )
    assert reg.status_code == 201
    assert reg.json()["user"]["display_name"] is None
    csrf = auth_router_client.cookies.get("gg_csrf_token")

    # Refresh with cookie but missing CSRF -> 403
    assert auth_router_client.post("/api/auth/refresh").status_code == 403

    # Change password: wrong current -> 401, short new -> 422
    assert auth_router_client.post(
        "/api/auth/change-password",
        json={"current_password": "WrongPassword1!", "new_password": "NewPassword123!"},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 401
    assert auth_router_client.post(
        "/api/auth/change-password",
        json={"current_password": "Password123!", "new_password": "short"},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 422

    # Billing disabled endpoints
    st = auth_router_client.get("/api/billing/status")
    assert st.status_code == 200
    assert st.json()["billing_enabled"] is False
    assert auth_router_client.post("/api/billing/checkout-session", json={"plan_code": "pro_monthly"}, headers={"X-CSRF-Token": csrf}).status_code == 503
    assert auth_router_client.post("/api/billing/portal-session", headers={"X-CSRF-Token": csrf}).status_code == 503

    # Logout authenticated & unauthenticated
    assert auth_router_client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert auth_router_client.post("/api/auth/logout").status_code == 200


def test_manual_transaction_cuotas_valor_cuota_and_fields(router_client):
    # 1. credit_cmr with cuotas_pendientes=6 and no valor_cuota -> auto-computes 20000 and projects 6 cuotas
    res_auto = router_client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-04-10",
            "description": "Notebook cuotas",
            "account_type": "credit_cmr",
            "monto": 120000,
            "cuotas_pendientes": 6,
            "tx_type": "gasto",
        },
    )
    assert res_auto.status_code == 200
    tx_auto = res_auto.json()
    assert tx_auto["valor_cuota"] == 20000
    assert tx_auto["cuotas_pendientes"] == 6

    proj = router_client.get("/api/projections?reference_cycle=2026-04").json()
    # Active quota item should project 20000 per month (not 120000)
    matching = [q for q in proj["active_plans"] if "NOTEBOOK" in q["description"].upper()]
    assert len(matching) == 1
    assert matching[0]["valor_cuota"] == 20000
    assert matching[0]["cuotas_pendientes"] == 6
    assert matching[0]["monto"] == 120000

    # 2. credit_cmr with explicit valor_cuota (e.g. interest) -> respects explicit value
    res_explicit = router_client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-04-11",
            "description": "TV con interes",
            "account_type": "credit_cmr",
            "monto": 120000,
            "cuotas_pendientes": 6,
            "valor_cuota": 22000,
            "tx_type": "gasto",
        },
    )
    assert res_explicit.status_code == 200
    assert res_explicit.json()["valor_cuota"] == 22000

    # 3. credit_cmr with cuotas_pendientes=0 or 1 -> valor_cuota == monto
    for cuotas in (0, 1):
        res_single = router_client.post(
            "/api/transactions/manual",
            json={
                "purchase_date": "2026-04-12",
                "description": f"Pago {cuotas}",
                "account_type": "credit_cmr",
                "monto": 50000,
                "cuotas_pendientes": cuotas,
            },
        )
        assert res_single.status_code == 200
        assert res_single.json()["valor_cuota"] == 50000

    # 4. Non-credit account with cuotas_pendientes=3 -> forces cuotas_pendientes=0 and valor_cuota=abs(monto)
    res_debit = router_client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-04-13",
            "description": "Debito con cuotas",
            "account_type": "debit_checking",
            "monto": -45000,
            "cuotas_pendientes": 3,
        },
    )
    assert res_debit.status_code == 200
    assert res_debit.json()["cuotas_pendientes"] == 0
    assert res_debit.json()["monto"] == 45000
    assert res_debit.json()["valor_cuota"] == 45000

    # 5. terceros with third_party_name, billing_cycle, notes, and category_id -> clears category, trims strings
    cats = router_client.get("/api/categories").json()
    cat_id = cats[0]["id"]
    res_ter = router_client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-04-14",
            "description": "Compra amigo",
            "account_type": "credit_cmr",
            "monto": 30000,
            "cuotas_pendientes": 3,
            "tx_type": "terceros",
            "category_id": cat_id,
            "third_party_name": "  Amigo A  ",
            "billing_cycle": "2026-05",
            "notes": "  cuota compartida  ",
        },
    )
    assert res_ter.status_code == 200
    ter_json = res_ter.json()
    assert ter_json["valor_cuota"] == 10000
    assert ter_json["category_id"] is None
    assert ter_json["subcategory_id"] is None
    assert ter_json["third_party_name"] == "Amigo A"
    assert ter_json["billing_cycle"] == "2026-05"
    assert ter_json["notes"] == "cuota compartida"

    # 6. Validation 422 for negative cuotas_pendientes and invalid billing_cycle
    assert router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-04-15", "description": "Neg cuotas", "monto": 1000, "cuotas_pendientes": -1},
    ).status_code == 422
    assert router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-04-15", "description": "Bad cycle", "monto": 1000, "billing_cycle": "2026-13"},
    ).status_code == 422
    assert router_client.post(
        "/api/transactions/manual",
        json={"purchase_date": "2026-04-15", "description": "Bad cycle 2", "monto": 1000, "billing_cycle": "not-a-month"},
    ).status_code == 422
