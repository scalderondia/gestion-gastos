from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.projections import resolve_salary_billing_cycle
from app.seed_data import INITIAL_RULES


def test_issue_50_settings_defaults_and_updates(client: TestClient) -> None:
    res = client.get("/api/settings")
    assert res.status_code == 200
    data = res.json()
    assert data["default_partner_income"] == 0
    assert data["salary_rollover_day"] == 24
    assert data["investment_account_label"] == "Inversiones"

    patch_res = client.patch(
        "/api/settings",
        json={
            "default_partner_income": 250000,
            "salary_rollover_day": 20,
            "investment_account_label": "Broker Global",
        },
    )
    assert patch_res.status_code == 200
    updated = patch_res.json()
    assert updated["default_partner_income"] == 250000
    assert updated["salary_rollover_day"] == 20
    assert updated["investment_account_label"] == "Broker Global"

    nw_res = client.get("/api/analytics/net-worth")
    assert nw_res.status_code == 200
    assert nw_res.json()["assets"]["investment_account_label"] == "Broker Global"


def test_issue_50_partner_income_defaults_to_zero_in_projections(client: TestClient) -> None:
    res = client.get("/api/projections")
    assert res.status_code == 200
    months = res.json()["months"]
    assert months
    assert all(m["partner_income"] == 0 for m in months)

    client.patch("/api/settings", json={"default_partner_income": 150000})
    res2 = client.get("/api/projections")
    assert res2.status_code == 200
    months2 = res2.json()["months"]
    assert all(m["partner_income"] == 150000 for m in months2)


def test_issue_50_fixed_expense_category_link_excludes_from_budget(client: TestClient) -> None:
    cats = client.get("/api/categories").json()
    salud = next(c for c in cats if c["name"] == "Salud")
    sub_id = salud["subcategories"][0]["id"]

    tx_res = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": "2026-03-10",
            "description": "Consulta vinculada",
            "monto": 45000,
            "tx_type": "gasto",
            "category_id": salud["id"],
            "subcategory_id": sub_id,
        },
    )
    assert tx_res.status_code == 200

    fx_res = client.post(
        "/api/fixed-expenses",
        json={
            "name": "Suscripción Salud Mensual",
            "amount": 45000,
            "entry_type": "expense",
            "category_id": salud["id"],
            "subcategory_id": sub_id,
        },
    )
    assert fx_res.status_code == 200
    fx_data = fx_res.json()
    assert fx_data["category_id"] == salud["id"]
    assert fx_data["subcategory_id"] == sub_id

    tx_list = client.get("/api/transactions?month=2026-03").json()["items"]
    linked_tx = next(t for t in tx_list if t["description_raw"] == "Consulta vinculada")
    assert linked_tx["in_budget"] is False
    assert linked_tx["budget_exclusion_reason"] == "gasto_fijo"


def test_issue_50_salary_rollover_day_configurable() -> None:
    assert resolve_salary_billing_cycle("2026-03-22", "SUELDO MARZO", "ingreso", 1, "2026-03", rollover_day=24) == "2026-03"
    assert resolve_salary_billing_cycle("2026-03-22", "SUELDO MARZO", "ingreso", 1, "2026-03", rollover_day=20) == "2026-04"


def test_issue_50_seed_rules_exclude_personal_merchants() -> None:
    patterns = {r[0] for r in INITIAL_RULES}
    for forbidden in ("DON DUENDE", "AGUA POSEIDON", "SERVINVET", "PAGO SERVIPAG"):
        assert forbidden not in patterns


def test_issue_50_migration_v16_to_v17_non_destructive(tmp_path: Path, monkeypatch) -> None:
    from app.db import SCHEMA_SQL

    db_file = tmp_path / "legacy_v16.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    with sqlite3.connect(db_file) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.execute("DROP TABLE fixed_expenses")
        conn.execute(
            """
            CREATE TABLE fixed_expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                entry_type TEXT NOT NULL DEFAULT 'expense',
                is_active INTEGER NOT NULL DEFAULT 1,
                active_months TEXT,
                notes TEXT
            )
            """
        )
        conn.execute("INSERT INTO fixed_expenses (name, amount) VALUES ('Arriendo', 500000)")
        conn.execute("PRAGMA user_version = 16")
        conn.commit()

    with TestClient(app):
        pass

    with sqlite3.connect(db_file) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(fixed_expenses)").fetchall()}
        assert "category_id" in cols
        assert "subcategory_id" in cols
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 17
        row = conn.execute("SELECT name, amount FROM fixed_expenses WHERE name = 'Arriendo'").fetchone()
        assert row == ("Arriendo", 500000)
