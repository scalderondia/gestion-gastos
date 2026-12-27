from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.migrations import CURRENT_SCHEMA_VERSION, migrate
from app.projections import compute_variable_expenses_from_history
from app.seed_data import seed_initial_data


def test_clean_default_db_has_no_personal_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Una BD nueva parte limpia: sin fixed_expenses, sin presupuestos > 0, sin partner_income 300k y sin comercios personales."""
    db_file = tmp_path / "clean_issue50.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)

    from app.main import app

    with TestClient(app) as tc:
        fxs = tc.get("/api/fixed-expenses").json()
        assert fxs == []

        cats = tc.get("/api/categories").json()
        assert len(cats) > 0
        assert all(int(c["monthly_budget"]) == 0 for c in cats)

        settings = tc.get("/api/settings").json()
        assert settings["default_partner_income"] == 0

        proj = tc.get("/api/projections", params={"months_ahead": 3}).json()
        assert len(proj["months"]) == 3
        assert all(m["partner_income"] == 0 for m in proj["months"])

        # Configurar default_partner_income vía PATCH /api/settings debe reflejarse en proyecciones
        patch_res = tc.patch("/api/settings", json={"default_partner_income": 120000})
        assert patch_res.status_code == 200
        assert patch_res.json()["default_partner_income"] == 120000
        proj2 = tc.get("/api/projections", params={"months_ahead": 3}).json()
        assert all(m["partner_income"] == 120000 for m in proj2["months"])

        rules = tc.get("/api/rules").json()
        patterns = {r["pattern"].upper() for r in rules}
        personal_merchants = {
            "DON DUENDE",
            "AGUA POSEIDON",
            "SERVINVET",
            "THE KNIFE",
            "TANTA",
            "FUDO",
            "VAPIANO",
            "EUROPET",
            "PAGO SERVIPAG",
            "CRUNCHY",
            "JUAN MAESTRO",
            "NIU SUSHI",
            "FINTUAL AGF",
        }
        assert patterns.isdisjoint(personal_merchants)


def test_fixed_expense_subcategory_exclusion_is_generic(client: TestClient, tmp_path: Path):
    """Vincular cualquier gasto fijo vía subcategory_id excluye esa subcategoría de presupuesto, transacciones e histórico."""
    cats = {c["name"]: c for c in client.get("/api/categories").json()}
    entret = cats["Entretenimiento"]
    deporte_id = next(s["id"] for s in entret["subcategories"] if s["name"] == "Deporte")
    cine_id = next(s["id"] for s in entret["subcategories"] if s["name"] == "Cine")

    assert client.patch(f"/api/categories/{entret['id']}", json={"monthly_budget": 100000}).status_code == 200

    fx_res = client.post(
        "/api/fixed-expenses",
        json={
            "name": "Gimnasio",
            "amount": 45000,
            "entry_type": "expense",
            "subcategory_id": deporte_id,
        },
    )
    assert fx_res.status_code == 200
    fx = fx_res.json()
    assert fx["subcategory_id"] == deporte_id

    # Gasto en Deporte -> excluido por gasto_fijo
    r_dep = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "debit_checking",
            "purchase_date": "2026-10-05",
            "description": "MENSUALIDAD GIMNASIO",
            "monto": 45000,
            "tx_type": "gasto",
            "category_id": entret["id"],
            "subcategory_id": deporte_id,
        },
    )
    assert r_dep.status_code == 200

    # Gasto en Cine -> incluido en presupuesto
    r_cine = client.post(
        "/api/transactions/manual",
        json={
            "account_type": "credit_cmr",
            "purchase_date": "2026-10-06",
            "description": "CINEPOLIS",
            "monto": 15000,
            "tx_type": "gasto",
            "category_id": entret["id"],
            "subcategory_id": cine_id,
        },
    )
    assert r_cine.status_code == 200

    summary = client.get("/api/analytics/summary", params={"month": "2026-10"}).json()
    entret_cat = next(c for c in summary["by_category"] if c["category_id"] == entret["id"])
    assert entret_cat["spent_budget"] == 15000
    assert entret_cat["spent_fixed_excluded"] == 45000

    txs = client.get("/api/transactions", params={"month": "2026-10"}).json()
    by_desc = {t["description_clean"]: t for t in txs}
    assert by_desc["MENSUALIDAD GIMNASIO"]["in_budget"] is False
    assert by_desc["MENSUALIDAD GIMNASIO"]["budget_exclusion_reason"] == "gasto_fijo"
    assert by_desc["CINEPOLIS"]["in_budget"] is True

    # Histórico también excluye Deporte mientras el gasto fijo esté activo y vinculado
    with get_conn() as conn:
        hist = {it["name"]: it for it in compute_variable_expenses_from_history(conn, reference_cycle="2026-10")}
    assert hist["Entretenimiento"]["amount"] == 15000

    # Desactivar gasto fijo vuelve a incluir Deporte en el presupuesto
    assert client.patch(f"/api/fixed-expenses/{fx['id']}", json={"is_active": False}).status_code == 200
    summary2 = client.get("/api/analytics/summary", params={"month": "2026-10"}).json()
    entret_cat2 = next(c for c in summary2["by_category"] if c["category_id"] == entret["id"])
    assert entret_cat2["spent_budget"] == 60000
    assert entret_cat2["spent_fixed_excluded"] == 0

    # Reactivar y desvincular subcategory_id también vuelve a incluir
    assert client.patch(f"/api/fixed-expenses/{fx['id']}", json={"is_active": True, "clear_subcategory": True}).status_code == 200
    fx_after = next(f for f in client.get("/api/fixed-expenses").json() if f["id"] == fx["id"])
    assert fx_after["subcategory_id"] is None
    summary3 = client.get("/api/analytics/summary", params={"month": "2026-10"}).json()
    entret_cat3 = next(c for c in summary3["by_category"] if c["category_id"] == entret["id"])
    assert entret_cat3["spent_budget"] == 60000


def test_history_projection_has_no_snow_or_winter_branches(tmp_path: Path):
    """Auto en Jul-Sep no genera 'Auto (Extra Nieve)' ni 'Auto (Bencina, Tag, Estac.)', y Viajes no genera 'Vacaciones Invierno'."""
    db_file = tmp_path / "hist_generic.db"
    init_db(db_file)
    seed_initial_data(db_file)
    migrate(db_file)

    with get_conn(db_file) as conn:
        auto_id = conn.execute("SELECT id FROM categories WHERE name = 'Auto'").fetchone()["id"]
        conn.execute("UPDATE categories SET monthly_budget = 200000 WHERE id = ?", (auto_id,))
        conn.execute("INSERT INTO categories (name, color, monthly_budget) VALUES ('Viajes / Vacaciones', '#0ea5e9', 150000)")
        viajes_id = conn.execute("SELECT id FROM categories WHERE name = 'Viajes / Vacaciones'").fetchone()["id"]

        for i, (ym, amt) in enumerate(
            [("2026-05", 100000), ("2026-06", 100000), ("2026-07", 300000), ("2026-08", 300000)],
            start=1,
        ):
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                    tx_type, category_id, categorized_by
                ) VALUES (?, 'credit_cmr', ?, ?, ?, 'COPEC', 'COPEC', ?, 0, ?, 'gasto', ?, 'rule')
                """,
                (f"auto_{i}", f"{ym}-10", ym, ym, amt, amt, auto_id),
            )
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, cuotas_pendientes, valor_cuota,
                tx_type, category_id, categorized_by
            ) VALUES ('viaje_jul', 'credit_cmr', '2026-07-15', '2026-07', '2026-07', 'SKI', 'SKI', 200000, 0, 200000, 'gasto', ?, 'manual')
            """,
            (viajes_id,),
        )

        items = {it["name"]: it for it in compute_variable_expenses_from_history(conn, reference_cycle="2026-08")}

    assert "Auto" in items
    assert items["Auto"]["amount"] == 200000
    assert "Auto (Extra Nieve)" not in items
    assert "Auto (Bencina, Tag, Estac.)" not in items
    assert "Vacaciones Invierno" not in items
    assert "Viajes / Vacaciones" in items


def test_migration_v9_to_v10_backfills_fixed_expense_subcategory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Upgrade v9 -> v10 agrega fixed_expenses.subcategory_id, índice y backfill no destructivo por nombre normalizado."""
    db_file = tmp_path / "v9_upgrade.db"
    init_db(db_file)

    # Simular estado v9 sin columna subcategory_id en fixed_expenses
    with get_conn(db_file) as conn:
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
        salud_id = conn.execute("INSERT INTO categories (name, color, monthly_budget) VALUES ('Salud', '#ec4899', 100000)").lastrowid
        psico_sub_id = conn.execute("INSERT INTO subcategories (category_id, name) VALUES (?, 'Psicólogo')", (salud_id,)).lastrowid
        conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, notes) VALUES ('Psicologo', 46600, 'expense', 1, 'Terapia')"
        )
        conn.execute(
            "INSERT INTO fixed_expenses (name, amount, entry_type, is_active, notes) VALUES ('Arriendo', 550000, 'expense', 1, 'Depto')"
        )
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('migration_v2_accounting_integrity_done', '1')")
        conn.execute("PRAGMA user_version = 9")

    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app):
        with get_conn(db_file) as conn:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            assert ver == CURRENT_SCHEMA_VERSION == 11

            cols = {r[1] for r in conn.execute("PRAGMA table_info(fixed_expenses)").fetchall()}
            assert "subcategory_id" in cols

            idx = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_fixed_expenses_subcategory'"
            ).fetchone()
            assert idx is not None

            psico_fx = conn.execute("SELECT subcategory_id FROM fixed_expenses WHERE name='Psicologo'").fetchone()
            arr_fx = conn.execute("SELECT subcategory_id FROM fixed_expenses WHERE name='Arriendo'").fetchone()
            assert psico_fx["subcategory_id"] == psico_sub_id
            assert arr_fx["subcategory_id"] is None
