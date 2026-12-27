from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from app import auth as auth_mod
from app.db import get_conn
from app.main import app


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(auth_mod.CSRF_COOKIE)
    return {"X-CSRF-Token": token} if token else {}


def test_fresh_db_workspace_needs_onboarding(client: TestClient):
    res = client.get("/api/workspace")
    assert res.status_code == 200
    data = res.json()
    assert data["workspace_name"] == "Mi Espacio"
    assert data["workspace_type"] == "personal"
    assert data["default_currency"] == "CLP"
    assert data["onboarding_completed"] is False
    assert data["onboarding_skipped"] is False
    assert data["has_existing_data"] is False
    assert data["needs_onboarding"] is True
    assert "CLP" in data["supported_currencies"]
    assert "USD" in data["supported_currencies"]


def test_existing_data_skips_onboarding_automatically(client: TestClient):
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO uploads (filename, account_type)
            VALUES ('legacy.pdf', 'credit_cmr')
            """
        )

    res = client.get("/api/workspace")
    assert res.status_code == 200
    data = res.json()
    assert data["has_existing_data"] is True
    assert data["needs_onboarding"] is False


def test_complete_onboarding_updates_untouched_default_credit_card(client: TestClient):
    payload = {
        "workspace_name": "  Hogar Silva  ",
        "workspace_type": "household",
        "default_currency": "USD",
        "initial_account": {
            "account_type": "credit_card",
            "name": "Visa Signature",
            "bank": "Banco de Chile",
            "last4": "4321",
            "credit_limit": 2500000,
            "billing_day": 25,
            "due_day": 10,
            "color": "#2563eb",
        },
    }
    res = client.post("/api/onboarding/complete", json=payload)
    assert res.status_code == 200, res.text
    body = res.json()

    ws = body["workspace"]
    assert ws["workspace_name"] == "Hogar Silva"
    assert ws["workspace_type"] == "household"
    assert ws["default_currency"] == "USD"
    assert ws["onboarding_completed"] is True
    assert ws["onboarding_skipped"] is False
    assert ws["onboarding_completed_at"]
    assert ws["needs_onboarding"] is False

    cards = client.get("/api/credit-cards").json()
    assert len(cards) == 1
    assert cards[0]["name"] == "Visa Signature"
    assert cards[0]["bank"] == "Banco de Chile"
    assert cards[0]["last4"] == "4321"
    assert cards[0]["credit_limit"] == 2500000
    assert cards[0]["billing_day"] == 25
    assert cards[0]["due_day"] == 10
    assert cards[0]["color"] == "#2563eb"

    settings = client.get("/api/settings").json()
    assert settings["cmr_credit_limit"] == 2500000

    ws_after = client.get("/api/workspace").json()
    assert ws_after["needs_onboarding"] is False


def test_complete_onboarding_adds_new_card_when_default_has_transactions(client: TestClient):
    cards_before = client.get("/api/credit-cards").json()
    assert len(cards_before) == 1
    default_card_id = cards_before[0]["id"]

    tx_res = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-11-01",
            "description": "COMPRA TEST",
            "account_type": "credit_cmr",
            "credit_card_id": default_card_id,
            "monto": 10000,
            "valor_cuota": 10000,
            "tx_type": "gasto",
        },
    )
    assert tx_res.status_code == 200, tx_res.text

    res = client.post(
        "/api/onboarding/complete",
        json={
            "workspace_name": "Empresa PyME",
            "workspace_type": "business",
            "default_currency": "CLP",
            "initial_account": {
                "account_type": "credit_card",
                "name": "Mastercard Black",
                "bank": "Santander",
                "last4": "9988",
                "credit_limit": 5000000,
                "color": "#0f172a",
            },
        },
    )
    assert res.status_code == 200, res.text
    cards = client.get("/api/credit-cards").json()
    assert len(cards) == 2
    assert cards[0]["name"] == "CMR Falabella"
    assert cards[1]["name"] == "Mastercard Black"


@pytest.mark.parametrize(
    ("account_type", "extra", "expected_setting_key", "expected_setting_val"),
    [
        ("debit_checking", {"bank": "Banco Estado", "initial_balance": 350000}, "initial_balance_debit", "350000"),
        ("mercado_pago", {"initial_balance": 120000}, "initial_balance_mercado_pago", "120000"),
        ("cash", {"initial_balance": 45000}, "initial_balance_cash", "45000"),
    ],
)
def test_complete_onboarding_non_card_accounts(
    client: TestClient,
    account_type: str,
    extra: dict,
    expected_setting_key: str,
    expected_setting_val: str,
):
    payload = {
        "workspace_name": "Mi Finanza",
        "workspace_type": "personal",
        "default_currency": "CLP",
        "initial_account": {
            "account_type": account_type,
            **extra,
        },
    }
    res = client.post("/api/onboarding/complete", json=payload)
    assert res.status_code == 200, res.text

    with get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (expected_setting_key,),
        ).fetchone()
        assert row is not None
        assert row["value"] == expected_setting_val
        if account_type == "debit_checking":
            bank_row = conn.execute("SELECT value FROM app_settings WHERE key = 'primary_bank'").fetchone()
            assert bank_row is not None
            assert bank_row["value"] == "Banco Estado"


def test_onboarding_validation_errors_are_atomic(client: TestClient):
    # Blank workspace name -> 422
    r1 = client.post(
        "/api/onboarding/complete",
        json={
            "workspace_name": "   ",
            "workspace_type": "personal",
            "default_currency": "CLP",
            "initial_account": {"account_type": "cash", "initial_balance": 0},
        },
    )
    assert r1.status_code == 422

    # Credit card without name -> 422
    r2 = client.post(
        "/api/onboarding/complete",
        json={
            "workspace_name": "Valido",
            "workspace_type": "personal",
            "default_currency": "CLP",
            "initial_account": {"account_type": "credit_card", "name": "   "},
        },
    )
    assert r2.status_code == 422

    # Invalid currency -> 422
    r3 = client.post(
        "/api/onboarding/complete",
        json={
            "workspace_name": "Valido",
            "workspace_type": "personal",
            "default_currency": "BTC",
            "initial_account": {"account_type": "cash", "initial_balance": 0},
        },
    )
    assert r3.status_code == 422

    ws = client.get("/api/workspace").json()
    assert ws["onboarding_completed"] is False
    assert ws["workspace_name"] == "Mi Espacio"


def test_skip_and_patch_workspace(client: TestClient):
    skip_res = client.post("/api/onboarding/skip")
    assert skip_res.status_code == 200
    skip_data = skip_res.json()
    assert skip_data["onboarding_skipped"] is True
    assert skip_data["needs_onboarding"] is False

    patch_res = client.patch(
        "/api/workspace",
        json={"workspace_name": "  Finanzas Casa  ", "workspace_type": "household", "default_currency": "EUR"},
    )
    assert patch_res.status_code == 200
    patched = patch_res.json()
    assert patched["workspace_name"] == "Finanzas Casa"
    assert patched["workspace_type"] == "household"
    assert patched["default_currency"] == "EUR"

    bad_patch = client.patch("/api/workspace", json={"workspace_name": "   "})
    assert bad_patch.status_code == 422


def test_workspace_and_onboarding_enforce_auth_and_csrf(tmp_path, monkeypatch):
    db_path = tmp_path / "auth_onboarding.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "super-secret-test-key-at-least-32-chars-long")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")
    auth_mod.reset_rate_limiter()

    try:
        with TestClient(app) as tc:
            assert tc.get("/api/workspace").status_code == 401
            assert tc.post("/api/onboarding/skip").status_code == 401

            reg = tc.post(
                "/api/auth/register",
                json={"email": "nuevo@example.com", "password": "StrongPassword123!", "display_name": "Nuevo"},
            )
            assert reg.status_code == 201

            ws = tc.get("/api/workspace")
            assert ws.status_code == 200
            assert ws.json()["needs_onboarding"] is True

            # Missing CSRF on mutating endpoint -> 403
            no_csrf = tc.post("/api/onboarding/skip")
            assert no_csrf.status_code == 403

            ok_complete = tc.post(
                "/api/onboarding/complete",
                headers=_csrf_headers(tc),
                json={
                    "workspace_name": "Espacio de Nuevo",
                    "workspace_type": "personal",
                    "default_currency": "CLP",
                    "initial_account": {"account_type": "cash", "initial_balance": 10000},
                },
            )
            assert ok_complete.status_code == 200
            assert ok_complete.json()["workspace"]["needs_onboarding"] is False
    finally:
        auth_mod.reset_rate_limiter()
