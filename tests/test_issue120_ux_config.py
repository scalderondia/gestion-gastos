from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "issue120.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app) as tc:
        yield tc


def _create_manual_tx(client: TestClient, **overrides) -> dict:
    payload = {
        "purchase_date": "2026-11-10",
        "description": "Test Movement",
        "account_type": "debit_checking",
        "titular_adicional": "Titular",
        "monto": 10000,
        "cuotas_pendientes": 0,
        "tx_type": "gasto",
        "billing_cycle": "2026-11",
    }
    payload.update(overrides)
    res = client.post("/api/transactions/manual", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def test_manual_reconciliation_and_rejected_flows(client: TestClient):
    # Create a card payment pair: debit outflow + credit_cmr payment
    debit_out = _create_manual_tx(
        client,
        description="PAGO TARJETA CMR",
        account_type="debit_checking",
        tx_type="pago_tarjeta",
        is_income=False,
        monto=50000,
        purchase_date="2026-11-12",
    )
    credit_pay = _create_manual_tx(
        client,
        description="PAGO RECIBIDO",
        account_type="credit_cmr",
        tx_type="pago_anticipado",
        is_income=True,
        monto=50000,
        purchase_date="2026-11-12",
    )

    rec_res = client.post(
        "/api/reconciliations/manual",
        json={
            "source_tx_id": debit_out["id"],
            "target_tx_id": credit_pay["id"],
            "kind": "card_payment",
        },
    )
    assert rec_res.status_code == 200, rec_res.text
    rec_id = rec_res.json()["id"]
    assert rec_res.json()["status"] == "confirmed"

    # Reject it and query rejected tab filtered by month
    rej_res = client.post(f"/api/reconciliations/{rec_id}/reject")
    assert rej_res.status_code == 200, rej_res.text
    assert rej_res.json()["status"] == "rejected"

    list_rej = client.get("/api/reconciliations?status=rejected&month=2026-11")
    assert list_rej.status_code == 200, list_rej.text
    ids = [it["id"] for it in list_rej.json()["items"]]
    assert rec_id in ids

    list_other_month = client.get("/api/reconciliations?status=rejected&month=2026-01")
    assert list_other_month.status_code == 200
    assert list_other_month.json()["items"] == []

    # Confirm a rejected pair
    conf_res = client.post(f"/api/reconciliations/{rec_id}/confirm")
    assert conf_res.status_code == 200, conf_res.text
    assert conf_res.json()["status"] == "confirmed"

    # Reject again then restore (DELETE ?suppress_auto=false)
    assert client.post(f"/api/reconciliations/{rec_id}/reject").status_code == 200
    restore_res = client.delete(f"/api/reconciliations/{rec_id}?suppress_auto=false")
    assert restore_res.status_code == 200, restore_res.text
    list_after = client.get("/api/reconciliations?status=rejected&month=2026-11")
    assert rec_id not in [it["id"] for it in list_after.json()["items"]]

    # Create an internal_transfer manual pair (debit_checking -> mercado_pago)
    tx_src = _create_manual_tx(
        client,
        description="TRASPASO A MP",
        account_type="debit_checking",
        tx_type="traspaso_propio",
        is_income=False,
        monto=25000,
    )
    tx_tgt = _create_manual_tx(
        client,
        description="ABONO DESDE BANCO",
        account_type="mercado_pago",
        tx_type="ingreso",
        is_income=True,
        monto=25000,
    )
    tr_res = client.post(
        "/api/reconciliations/manual",
        json={
            "source_tx_id": tx_src["id"],
            "target_tx_id": tx_tgt["id"],
            "kind": "internal_transfer",
        },
    )
    assert tr_res.status_code == 200, tr_res.text
    assert tr_res.json()["kind"] == "internal_transfer"
    assert tr_res.json()["status"] == "confirmed"


def test_category_rename_color_and_validation(client: TestClient):
    cats = client.get("/api/categories").json()
    assert len(cats) >= 2
    cat_a = cats[0]
    cat_b = cats[1]

    tx = _create_manual_tx(client, description="ALMUERZO", category_id=cat_a["id"])
    assert tx["category_id"] == cat_a["id"]

    # Empty / whitespace name rejected with 400
    empty_res = client.patch(f"/api/categories/{cat_a['id']}", json={"name": "   "})
    assert empty_res.status_code == 400

    # Duplicate name rejected with 400
    dup_res = client.patch(f"/api/categories/{cat_a['id']}", json={"name": cat_b["name"]})
    assert dup_res.status_code == 400

    # Valid rename + color preserves linked transaction category_id
    ok_res = client.patch(
        f"/api/categories/{cat_a['id']}",
        json={"name": "Categoria Renombrada", "color": "#123456"},
    )
    assert ok_res.status_code == 200, ok_res.text
    assert ok_res.json()["name"] == "Categoria Renombrada"
    assert ok_res.json()["color"] == "#123456"

    txs = client.get("/api/transactions?month=2026-11").json()["items"]
    found = [t for t in txs if t["id"] == tx["id"]]
    assert len(found) == 1
    assert found[0]["category_id"] == cat_a["id"]
    assert found[0]["category_name"] == "Categoria Renombrada"


def test_settings_credit_cards_and_fixed_expenses(client: TestClient):
    # Emergency fund target months validation
    assert client.patch("/api/settings", json={"emergency_fund_target_months": 0}).status_code == 422
    assert client.patch("/api/settings", json={"emergency_fund_target_months": 25}).status_code == 422
    ok_s = client.patch("/api/settings", json={"emergency_fund_target_months": 9})
    assert ok_s.status_code == 200
    assert ok_s.json()["emergency_fund_target_months"] == 9

    # Credit cards include tx_count and upload_count; unused card can be deleted
    cc_create = client.post(
        "/api/credit-cards",
        json={"name": "Tarjeta Sin Uso", "bank": "BCI", "credit_limit": 100000},
    )
    assert cc_create.status_code == 201, cc_create.text
    card_id = cc_create.json()["id"]

    cards = client.get("/api/credit-cards").json()
    card = next(c for c in cards if c["id"] == card_id)
    assert card["tx_count"] == 0
    assert card["upload_count"] == 0

    del_res = client.delete(f"/api/credit-cards/{card_id}")
    assert del_res.status_code == 200
    assert all(c["id"] != card_id for c in client.get("/api/credit-cards").json())

    # Fixed expense rename + notes
    fx_create = client.post(
        "/api/fixed-expenses",
        json={"name": "Internet", "amount": 25000, "entry_type": "expense", "notes": "Fibra"},
    )
    assert fx_create.status_code == 200, fx_create.text
    fx_id = fx_create.json()["id"]

    fx_patch = client.patch(
        f"/api/fixed-expenses/{fx_id}",
        json={"name": "Internet Hogar", "notes": "Plan 800 Mbps"},
    )
    assert fx_patch.status_code == 200, fx_patch.text
    assert fx_patch.json()["name"] == "Internet Hogar"
    assert fx_patch.json()["notes"] == "Plan 800 Mbps"


def test_rules_exclude_titular_and_reapply_preserves_manual(client: TestClient):
    cats = client.get("/api/categories").json()
    cat_a = cats[0]["id"]
    cat_b = cats[1]["id"]

    # Create rule with exclude_from_summary=True and titular_filter="Adicional"
    rule_res = client.post(
        "/api/rules",
        json={
            "pattern": "IGNORAR_COMERCIO",
            "match_type": "contains",
            "titular_filter": "Adicional",
            "tx_type": "gasto",
            "category_id": cat_a,
            "priority": 50,
            "exclude_from_summary": True,
            "apply_now": False,
        },
    )
    assert rule_res.status_code == 200, rule_res.text
    created_rule = rule_res.json()["rule"]
    assert bool(created_rule["exclude_from_summary"]) is True
    assert created_rule["titular_filter"] == "Adicional"

    # PATCH transaction with save_rule=True and exclude_from_summary=True persists flag on new rule
    tx = _create_manual_tx(client, description="COMERCIO_REGLA_MODAL", category_id=cat_a)
    patch_res = client.patch(
        f"/api/transactions/{tx['id']}",
        json={
            "tx_type": "gasto",
            "category_id": cat_a,
            "exclude_from_summary": True,
            "save_rule": True,
            "rule_pattern": "COMERCIO_REGLA_MODAL",
            "rule_match_type": "contains",
            "apply_rule_to_existing": False,
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    saved_rule_id = patch_res.json()["created_rule_id"]
    assert saved_rule_id is not None
    rules = client.get("/api/rules").json()
    saved_rule = next(r for r in rules if r["id"] == saved_rule_id)
    assert bool(saved_rule["exclude_from_summary"]) is True

    # Updating the same rule via transaction modal updates exclude_from_summary to False
    patch_res2 = client.patch(
        f"/api/transactions/{tx['id']}",
        json={
            "tx_type": "gasto",
            "category_id": cat_a,
            "exclude_from_summary": False,
            "save_rule": True,
            "rule_pattern": "COMERCIO_REGLA_MODAL",
            "rule_match_type": "contains",
            "apply_rule_to_existing": False,
        },
    )
    assert patch_res2.status_code == 200, patch_res2.text
    assert patch_res2.json()["created_rule_id"] == saved_rule_id
    saved_rule2 = next(r for r in client.get("/api/rules").json() if r["id"] == saved_rule_id)
    assert bool(saved_rule2["exclude_from_summary"]) is False

    # Re-apply rules (only_uncategorized=false) updates rule-categorized txs while preserving manual categorizations
    tx_auto = _create_manual_tx(client, description="CAFE_AUTO_123")
    assert tx_auto["categorized_by"] == "uncategorized"
    tx_manual = _create_manual_tx(client, description="CAFE_AUTO_123 MANUAL", category_id=cat_a)
    assert tx_manual["categorized_by"] == "manual"

    # Categorize tx_auto via an initial rule to cat_a so categorized_by becomes "rule"
    first_rule = client.post(
        "/api/rules",
        json={
            "pattern": "CAFE_AUTO",
            "match_type": "contains",
            "tx_type": "gasto",
            "category_id": cat_a,
            "priority": 50,
            "apply_now": True,
        },
    )
    assert first_rule.status_code == 200, first_rule.text
    txs_mid = {t["id"]: t for t in client.get("/api/transactions?month=2026-11").json()["items"]}
    assert txs_mid[tx_auto["id"]]["category_id"] == cat_a
    assert txs_mid[tx_auto["id"]]["categorized_by"] == "rule"

    # Add a higher-priority rule pointing to cat_b without applying yet
    second_rule = client.post(
        "/api/rules",
        json={
            "pattern": "CAFE_AUTO_123",
            "match_type": "contains",
            "tx_type": "gasto",
            "category_id": cat_b,
            "priority": 90,
            "apply_now": False,
        },
    )
    assert second_rule.status_code == 200, second_rule.text

    # Apply rules with only_uncategorized=false
    reapply = client.post("/api/rules/apply?only_uncategorized=false")
    assert reapply.status_code == 200, reapply.text
    txs_after = {t["id"]: t for t in client.get("/api/transactions?month=2026-11").json()["items"]}
    # tx_auto was categorized by rule, so it must be updated to cat_b
    assert txs_after[tx_auto["id"]]["category_id"] == cat_b
    assert txs_after[tx_auto["id"]]["categorized_by"] == "rule"
    # tx_manual was categorized manually, so it must retain cat_a
    assert txs_after[tx_manual["id"]]["category_id"] == cat_a
    assert txs_after[tx_manual["id"]]["categorized_by"] == "manual"


def test_multicurrency_usd_workspace_budget_and_limit(client: TestClient):
    ws_res = client.patch("/api/workspace", json={"default_currency": "USD"})
    assert ws_res.status_code == 200, ws_res.text
    assert ws_res.json()["default_currency"] == "USD"

    cats = client.get("/api/categories").json()
    cat_id = cats[0]["id"]
    b_res = client.patch(f"/api/categories/{cat_id}", json={"monthly_budget": 350})
    assert b_res.status_code == 200
    assert b_res.json()["monthly_budget"] == 350

    s_res = client.patch("/api/settings", json={"cmr_credit_limit": 1500})
    assert s_res.status_code == 200
    assert s_res.json()["cmr_credit_limit"] == 1500
