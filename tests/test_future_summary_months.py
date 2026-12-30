from __future__ import annotations

import os
from datetime import datetime as _dt
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import get_conn
from app.projections import FUTURE_SUMMARY_MONTHS, add_months


def _seed_manual_cmr_tx(
    client: TestClient,
    *,
    purchase_date: str,
    billing_cycle: str,
    description: str,
    monto: int,
    valor_cuota: int,
    cuotas_pendientes: int,
    tx_type: str = "gasto",
    third_party_name: str | None = None,
) -> int:
    db_file = Path(os.environ["GASTOS_DB_PATH"])
    with get_conn(db_file) as conn:
        card = conn.execute("SELECT id FROM credit_cards ORDER BY id ASC LIMIT 1").fetchone()
        card_id = int(card["id"]) if card else None
        purchase_month = purchase_date[:7]
        tx_hash = f"test-future-{billing_cycle}-{description}-{monto}-{cuotas_pendientes}-{tx_type}"
        cur = conn.execute(
            """
            INSERT INTO transactions (
                tx_hash, account_type, credit_card_id, billing_cycle, purchase_month,
                purchase_date, description_raw, description_clean, titular_adicional,
                monto, cuotas_pendientes, valor_cuota, tx_type, third_party_name,
                categorized_by, exclude_from_summary
            ) VALUES (?, 'credit_cmr', ?, ?, ?, ?, ?, ?, 'Titular', ?, ?, ?, ?, ?, 'manual', 0)
            """,
            (
                tx_hash,
                card_id,
                billing_cycle,
                purchase_month,
                purchase_date,
                description,
                description,
                monto,
                cuotas_pendientes,
                valor_cuota,
                tx_type,
                third_party_name,
            ),
        )
        return int(cur.lastrowid)


def test_empty_db_keeps_available_months_empty_and_exposes_current_month(client: TestClient):
    current_ym = _dt.now().strftime("%Y-%m")
    resp = client.get("/api/analytics/summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available_months"] == []
    assert data["selected_month"] is None
    assert data["current_month"] == current_ym


def test_summary_includes_12_future_months_and_defaults_to_current_or_past(client: TestClient):
    current_ym = _dt.now().strftime("%Y-%m")
    past_ym = add_months(current_ym, -1)
    _seed_manual_cmr_tx(
        client,
        purchase_date=f"{past_ym}-10",
        billing_cycle=past_ym,
        description="Compra Mes Pasado",
        monto=20000,
        valor_cuota=20000,
        cuotas_pendientes=0,
    )

    resp = client.get("/api/analytics/summary")
    assert resp.status_code == 200
    data = resp.json()

    expected_future = [add_months(current_ym, i) for i in range(1, FUTURE_SUMMARY_MONTHS + 1)]
    expected_months = sorted({past_ym, current_ym, *expected_future}, reverse=True)

    assert FUTURE_SUMMARY_MONTHS == 12
    assert data["current_month"] == current_ym
    assert data["available_months"] == expected_months
    assert data["selected_month"] == past_ym


def test_future_month_projects_installments_and_respects_budget_override(client: TestClient):
    current_ym = _dt.now().strftime("%Y-%m")
    m_plus_3 = add_months(current_ym, 3)
    m_plus_6 = add_months(current_ym, 6)

    # Own installment active through +4 (excluded at +6)
    _seed_manual_cmr_tx(
        client,
        purchase_date=f"{current_ym}-05",
        billing_cycle=current_ym,
        description="Notebook 4 cuotas",
        monto=400000,
        valor_cuota=100000,
        cuotas_pendientes=4,
        tx_type="gasto",
    )
    # Own installment active through +8 (included at +3 and +6)
    _seed_manual_cmr_tx(
        client,
        purchase_date=f"{current_ym}-06",
        billing_cycle=current_ym,
        description="Mueble 8 cuotas",
        monto=400000,
        valor_cuota=50000,
        cuotas_pendientes=8,
        tx_type="gasto",
    )
    # Third-party installment active through +3 (included at +3, excluded at +6)
    _seed_manual_cmr_tx(
        client,
        purchase_date=f"{current_ym}-07",
        billing_cycle=current_ym,
        description="Pasaje Juan",
        monto=90000,
        valor_cuota=30000,
        cuotas_pendientes=3,
        tx_type="terceros",
        third_party_name="Juan",
    )

    cats = client.get("/api/categories").json()
    assert cats
    target_cat = cats[0]
    override_amount = 321000
    put_resp = client.put(
        f"/api/budgets/{m_plus_3}/{target_cat['id']}",
        json={"budget": override_amount},
    )
    assert put_resp.status_code == 200

    resp_3 = client.get(f"/api/analytics/summary?month={m_plus_3}")
    assert resp_3.status_code == 200
    d3 = resp_3.json()
    assert d3["selected_month"] == m_plus_3
    assert d3["pacing"] is None
    assert d3["kpis"]["projected_cmr_own"] == 150000
    assert d3["kpis"]["projected_cmr_third_party"] == 30000
    assert d3["kpis"]["projected_cmr_total"] == 180000

    cat_entry = next(c for c in d3["by_category"] if c["category_id"] == target_cat["id"])
    assert cat_entry["budget"] == override_amount
    assert cat_entry["has_monthly_override"] is True

    resp_6 = client.get(f"/api/analytics/summary?month={m_plus_6}")
    assert resp_6.status_code == 200
    d6 = resp_6.json()
    assert d6["selected_month"] == m_plus_6
    assert d6["pacing"] is None
    assert d6["kpis"]["projected_cmr_own"] == 50000
    assert d6["kpis"]["projected_cmr_third_party"] == 0
    assert d6["kpis"]["projected_cmr_total"] == 50000


def test_pending_items_lazy_seed_for_future_months_and_horizon_bound(client: TestClient):
    current_ym = _dt.now().strftime("%Y-%m")
    m_plus_3 = add_months(current_ym, 3)
    m_plus_13 = add_months(current_ym, FUTURE_SUMMARY_MONTHS + 1)
    cal_month_plus_3 = str(int(m_plus_3.split("-")[1]))
    other_cal_month = str((int(cal_month_plus_3) % 12) + 1)

    _seed_manual_cmr_tx(
        client,
        purchase_date=f"{current_ym}-04",
        billing_cycle=current_ym,
        description="Cuota Tercero Ana",
        monto=120000,
        valor_cuota=30000,
        cuotas_pendientes=4,
        tx_type="terceros",
        third_party_name="Ana",
    )

    db_file = Path(os.environ["GASTOS_DB_PATH"])
    with get_conn(db_file) as conn:
        conn.execute(
            """
            INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months)
            VALUES (?, ?, 'expense', 1, ?)
            """,
            ("Seguro Activo", 45000, cal_month_plus_3),
        )
        conn.execute(
            """
            INSERT INTO fixed_expenses (name, amount, entry_type, is_active, active_months)
            VALUES (?, ?, 'expense', 1, ?)
            """,
            ("Seguro Otro Mes", 25000, other_cal_month),
        )

    # Beyond horizon returns needs_seed=False
    beyond = client.get(f"/api/pending-items?month={m_plus_13}").json()
    assert beyond["needs_seed"] is False

    # GET on +3 signals needs_seed=True without writing to DB
    before = client.get(f"/api/pending-items?month={m_plus_3}").json()
    assert before["needs_seed"] is True
    assert before["items"] == []

    with get_conn(db_file) as conn:
        flag = conn.execute(
            "SELECT 1 FROM app_settings WHERE key = ?",
            (f"pending_auto_seeded:{m_plus_3}",),
        ).fetchone()
        assert flag is None

    # POST seed for +3 is idempotent and seeds active fixed expense + active third-party installment
    seed_1 = client.post(f"/api/pending-items/seed?month={m_plus_3}").json()
    assert seed_1["seeded_months"] == [m_plus_3]

    seed_2 = client.post(f"/api/pending-items/seed?month={m_plus_3}").json()
    assert seed_2["seeded_months"] == []

    after = client.get(f"/api/pending-items?month={m_plus_3}").json()
    assert after["needs_seed"] is False
    names = {it["name"] for it in after["items"]}
    assert "Seguro Activo" in names
    assert "Seguro Otro Mes" not in names
    assert "Ana" in names
