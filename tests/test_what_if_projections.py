from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    db_path = tmp_path / "what_if.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return db_path


def _sample_baseline() -> dict:
    months = []
    for i, ym in enumerate(["2026-06", "2026-07", "2026-08", "2026-09"]):
        own = 100000 if i < 3 else 0
        fixed = 400000
        var = 200000
        inc = 1000000
        bal_no_vars = inc - fixed - own
        bal = bal_no_vars - var
        items = []
        if i < 3:
            items.append({
                "transaction_id": 101,
                "purchase_date": "2026-05-10",
                "description": "Notebook",
                "notes": None,
                "titular_adicional": "Titular",
                "tx_type": "gasto",
                "third_party_name": None,
                "category_name": "Tecnología",
                "subcategory_name": None,
                "cuota_actual_en_mes": i + 1,
                "cuotas_pendientes_base": 3,
                "valor_cuota": 100000,
                "credit_card_id": 1,
                "credit_card_name": "CMR Principal",
                "credit_card_last4": "1234",
                "credit_card_color": "#ef4444",
            })
        months.append({
            "month": ym,
            "days_in_month": 30,
            "is_current_cycle": False,
            "own_total": own,
            "fixed_total": fixed,
            "variable_total": var,
            "fixed_income_total": 700000,
            "partner_income": 300000,
            "third_party_total": 0,
            "total_income": inc,
            "cmr_total": own,
            "projected_total": fixed + var + own,
            "projected_balance_no_vars": bal_no_vars,
            "daily_balance_no_vars": round(bal_no_vars / 30),
            "projected_balance": bal,
            "items": items,
            "by_card": [{"credit_card_id": 1, "name": "CMR Principal", "last4": "1234", "color": "#ef4444", "own_total": own, "third_party_total": 0, "total": own}] if own else [],
        })
    return {
        "reference_cycle": "2026-05",
        "credit_card_id": None,
        "scenario": "plan",
        "months": months,
        "by_card": [
            {
                "credit_card_id": 1,
                "name": "CMR Principal",
                "bank": "Falabella",
                "last4": "1234",
                "color": "#ef4444",
                "is_active": 1,
                "credit_limit": 1000000,
                "current_cycle_1c": 50000,
                "current_cycle_own_installments": 0,
                "current_cycle_due": 50000,
                "own_installments_debt": 300000,
                "third_party_installments_debt": 0,
                "installments_remaining": 300000,
                "used_limit": 350000,
                "available_limit": 650000,
                "utilization_pct": 35.0,
                "next_cycle_installments": 100000,
                "active_plans_count": 1,
                "period_spent": 0,
            }
        ],
        "active_plans": [
            {
                "id": 101,
                "purchase_date": "2026-05-10",
                "billing_cycle": "2026-06",
                "description": "Notebook",
                "notes": None,
                "titular_adicional": "Titular",
                "monto": 270000,
                "valor_cuota": 100000,
                "cuotas_pendientes": 3,
                "tx_type": "gasto",
                "third_party_name": None,
                "category_name": "Tecnología",
                "subcategory_name": None,
                "end_month": "2026-08",
                "total_installments": 3,
                "interest_total": 30000,
                "estimated_cae_pct": 12.0,
                "has_interest": True,
                "credit_card_id": 1,
                "credit_card_name": "CMR Principal",
                "credit_card_last4": "1234",
                "credit_card_color": "#ef4444",
            }
        ],
    }


def test_simulate_new_purchase_zero_interest_and_over_limit():
    from app.projections import simulate_what_if_projections

    baseline = _sample_baseline()
    res = simulate_what_if_projections(
        baseline,
        new_purchases=[
            {
                "label": "Refrigerador",
                "total_amount": 800000,
                "installments": 4,
                "start_month": "2026-06",
                "monthly_interest_rate_pct": 0.0,
                "credit_card_id": 1,
            }
        ],
        prepayments=[],
    )
    assert res["delta"]["total_new_debt"] == 800000
    assert res["delta"]["interest_added"] == 0
    assert res["delta"]["total_savings"] == -800000

    # Check month 2026-06
    m0 = res["months"][0]
    assert m0["month"] == "2026-06"
    assert m0["own_total"] == 300000  # 100k + 200k
    assert m0["delta_balance"] == -200000
    sim_items = [it for it in m0["items"] if it.get("is_simulated")]
    assert len(sim_items) == 1
    assert sim_items[0]["description"] == "Refrigerador"
    assert sim_items[0]["valor_cuota"] == 200000

    # Card 1 had 350k used + 800k new = 1,150k > 1,000k limit -> over_limit
    c1 = res["by_card"][0]
    assert c1["used_limit"] == 1150000
    assert c1["available_limit"] == -150000
    assert c1["over_limit"] is True


def test_simulate_new_purchase_with_interest_french_formula():
    from app.projections import simulate_what_if_projections

    baseline = _sample_baseline()
    res = simulate_what_if_projections(
        baseline,
        new_purchases=[
            {
                "label": "Viaje",
                "total_amount": 600000,
                "installments": 3,
                "start_month": "2026-06",
                "monthly_interest_rate_pct": 2.0,
                "credit_card_id": 1,
            }
        ],
        prepayments=[],
    )
    # French formula: P=600000, r=0.02, n=3 -> quota = round(600000 * 0.02 / (1 - 1.02^-3)) = 208053
    assert res["delta"]["interest_added"] > 0
    assert res["delta"]["total_new_debt"] == 600000 + res["delta"]["interest_added"]
    assert res["months"][0]["delta_balance"] < -200000


def test_simulate_prepayment_full_and_partial():
    from app.projections import simulate_what_if_projections

    baseline = _sample_baseline()
    # Full prepayment in 2026-06: 3 cuotas of 100k = 300k outflow in 2026-06, frees 2026-06, 2026-07, 2026-08
    res_full = simulate_what_if_projections(
        baseline,
        new_purchases=[],
        prepayments=[
            {"transaction_id": 101, "prepay_month": "2026-06", "mode": "full"}
        ],
    )
    assert res_full["delta"]["total_prepaid"] == 300000
    assert res_full["delta"]["interest_saved"] == 30000
    assert res_full["months"][0]["prepayment_outflow"] == 300000
    # In 2026-06: saved 100k cuota, paid 300k prepay -> delta_balance = -200k
    assert res_full["months"][0]["delta_balance"] == -200000
    # In 2026-07: saved 100k cuota -> delta_balance = +100k
    assert res_full["months"][1]["delta_balance"] == 100000
    assert res_full["months"][1]["own_total"] == 0
    # Card 1 debt reduced by 300k
    assert res_full["by_card"][0]["used_limit"] == 50000
    assert res_full["prepayment_effects"][0]["freed_monthly_cashflow"] == 100000

    # Partial prepayment of 150k in 2026-06 -> cuts 1 full last cuota (2026-08) + 50k of 2026-07
    res_part = simulate_what_if_projections(
        baseline,
        new_purchases=[],
        prepayments=[
            {"transaction_id": 101, "prepay_month": "2026-06", "mode": "partial", "extra_amount": 150000}
        ],
    )
    assert res_part["delta"]["total_prepaid"] == 150000
    assert res_part["months"][2]["own_total"] == 0  # 2026-08 fully eliminated
    assert res_part["months"][1]["own_total"] == 50000  # 2026-07 reduced by 50k
    assert res_part["prepayment_effects"][0]["months_saved"] == 1


def test_simulate_endpoint_and_validation(isolated_env):
    with TestClient(app) as client:
        # Seed a credit card
        c_res = client.post(
            "/api/credit-cards",
            json={"name": "CMR Test", "bank": "Falabella", "last4": "5678", "credit_limit": 500000},
        )
        assert c_res.status_code == 201
        card_id = c_res.json()["id"]

        # Valid simulation
        sim = client.post(
            "/api/projections/simulate",
            json={
                "months_ahead": 6,
                "scenario": "plan",
                "credit_card_id": card_id,
                "new_purchases": [
                    {
                        "label": "TV",
                        "total_amount": 300000,
                        "installments": 3,
                        "monthly_interest_rate_pct": 0.0,
                        "credit_card_id": card_id,
                    }
                ],
                "prepayments": [],
            },
        )
        assert sim.status_code == 200, sim.text
        data = sim.json()
        assert data["delta"]["total_new_debt"] == 300000
        assert len(data["months"]) == 6
        assert len(data["baseline_months"]) == 6

        # Invalid: partial prepayment without extra_amount -> 422
        bad = client.post(
            "/api/projections/simulate",
            json={
                "prepayments": [
                    {"transaction_id": 1, "prepay_month": "2026-06", "mode": "partial"}
                ]
            },
        )
        assert bad.status_code == 422
