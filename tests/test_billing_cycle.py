from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.projections import clamp_day_to_month, resolve_billing_cycle


@pytest.fixture()
def client(tmp_path: Path):
    db_file = tmp_path / "test_billing_cycle.db"
    os.environ["GASTOS_DB_PATH"] = str(db_file)
    from app.main import app

    with TestClient(app) as tc:
        yield tc
    os.environ.pop("GASTOS_DB_PATH", None)


def _create_card(client: TestClient, *, name: str, last4: str, billing_day: int | None) -> int:
    resp = client.post(
        "/api/credit-cards",
        json={
            "name": name,
            "bank": "Falabella",
            "last4": last4,
            "credit_limit": 1_000_000,
            "billing_day": billing_day,
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


# ---------------------------------------------------------------------------
# 1. Unit — clamp_day_to_month
# ---------------------------------------------------------------------------


def test_clamp_day_to_month():
    assert clamp_day_to_month(2026, 2, 31) == 28  # Feb non-leap
    assert clamp_day_to_month(2028, 2, 31) == 29  # Feb leap
    assert clamp_day_to_month(2026, 4, 31) == 30  # Apr 30-day month
    assert clamp_day_to_month(2026, 1, 31) == 31  # Jan 31-day month
    assert clamp_day_to_month(2026, 2, 1) == 1    # Lower bound


# ---------------------------------------------------------------------------
# 2. Unit — resolve_billing_cycle clamping
# ---------------------------------------------------------------------------


def test_resolve_billing_cycle_clamping():
    assert resolve_billing_cycle("2026-02-28", billing_day=31) == "2026-02"
    assert resolve_billing_cycle("2028-02-29", billing_day=31) == "2028-02"
    assert resolve_billing_cycle("2026-04-30", billing_day=31) == "2026-04"
    assert resolve_billing_cycle("2026-01-31", billing_day=31) == "2026-01"

    assert resolve_billing_cycle("2026-01-30", billing_day=30) == "2026-01"
    assert resolve_billing_cycle("2026-01-31", billing_day=30) == "2026-02"


# ---------------------------------------------------------------------------
# 3. Unit — resolve_billing_cycle rollovers
# ---------------------------------------------------------------------------


def test_resolve_billing_cycle_rollovers():
    assert resolve_billing_cycle("2028-02-28", billing_day=28) == "2028-02"
    assert resolve_billing_cycle("2028-02-29", billing_day=28) == "2028-03"

    assert resolve_billing_cycle("2026-12-31", billing_day=25) == "2027-01"

    assert resolve_billing_cycle("2026-03-01", billing_day=1) == "2026-03"
    assert resolve_billing_cycle("2026-03-02", billing_day=1) == "2026-04"


# ---------------------------------------------------------------------------
# 4. Unit — billing_day=None & invalid inputs
# ---------------------------------------------------------------------------


def test_resolve_billing_cycle_none_and_invalid():
    assert resolve_billing_cycle("2026-01-31", billing_day=None) == "2026-01"
    assert resolve_billing_cycle(date(2026, 1, 31), billing_day=None) == "2026-01"

    with pytest.raises(ValueError):
        resolve_billing_cycle("2026-02-30", billing_day=28)

    with pytest.raises(ValueError):
        resolve_billing_cycle("not-a-date", billing_day=28)


# ---------------------------------------------------------------------------
# 5. Integration — Manual tx + projections
# ---------------------------------------------------------------------------


def test_manual_tx_billing_cycle_and_projections(client: TestClient):
    card_id = _create_card(client, name="CMR 28", last4="2828", billing_day=28)

    tx_resp = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-01-31",
            "description": "COMPRA CUOTAS TEST",
            "account_type": "credit_cmr",
            "credit_card_id": card_id,
            "monto": 30000,
            "cuotas_pendientes": 3,
            "valor_cuota": 10000,
        },
    )
    assert tx_resp.status_code == 200, tx_resp.text
    tx = tx_resp.json()
    assert tx["billing_cycle"] == "2026-02"

    proj_resp = client.get(
        "/api/projections",
        params={"reference_cycle": "2026-01", "months_ahead": 4, "credit_card_id": card_id},
    )
    assert proj_resp.status_code == 200, proj_resp.text
    months = {m["month"]: m for m in proj_resp.json()["months"]}

    for ym in ("2026-02", "2026-03", "2026-04"):
        assert months[ym]["cmr_total"] == 10000
        assert any(item["transaction_id"] == tx["id"] for item in months[ym]["items"])

    assert months["2026-05"]["cmr_total"] == 0
    assert not any(item["transaction_id"] == tx["id"] for item in months["2026-05"]["items"])


def test_manual_tx_billing_day_31_clamps_in_february(client: TestClient):
    card_id = _create_card(client, name="CMR 31", last4="3131", billing_day=31)

    tx_resp = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-02-28",
            "description": "COMPRA FIN DE FEB",
            "account_type": "credit_cmr",
            "credit_card_id": card_id,
            "monto": 15000,
        },
    )
    assert tx_resp.status_code == 200, tx_resp.text
    assert tx_resp.json()["billing_cycle"] == "2026-02"


def test_manual_tx_explicit_override_and_null_billing_day(client: TestClient):
    card_28 = _create_card(client, name="CMR Override", last4="4141", billing_day=28)
    override_resp = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-01-31",
            "description": "COMPRA OVERRIDE",
            "account_type": "credit_cmr",
            "credit_card_id": card_28,
            "monto": 12000,
            "billing_cycle": "2026-01",
        },
    )
    assert override_resp.status_code == 200, override_resp.text
    assert override_resp.json()["billing_cycle"] == "2026-01"

    card_null = _create_card(client, name="CMR Null", last4="5151", billing_day=None)
    null_resp = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-01-31",
            "description": "COMPRA LEGACY NULL",
            "account_type": "credit_cmr",
            "credit_card_id": card_null,
            "monto": 8000,
        },
    )
    assert null_resp.status_code == 200, null_resp.text
    assert null_resp.json()["billing_cycle"] == "2026-01"
