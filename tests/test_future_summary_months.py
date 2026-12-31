from __future__ import annotations

from datetime import datetime as _dt
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import get_conn
from app.main import app
from app.projections import FUTURE_SUMMARY_MONTHS, add_months


def _current_ym() -> str:
    return _dt.now().strftime("%Y-%m")


def _insert_tx(
    db_path: Path,
    *,
    dedupe_key: str,
    account_type: str = "credit_cmr",
    billing_cycle: str,
    purchase_date: str | None = None,
    description: str,
    monto: int,
    valor_cuota: int,
    cuotas_pendientes: int = 0,
    tx_type: str = "gasto",
    third_party_name: str | None = None,
) -> int:
    pdate = purchase_date or f"{billing_cycle}-10"
    pmonth = pdate[:7]
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, valor_cuota, cuotas_pendientes,
                tx_type, third_party_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dedupe_key,
                account_type,
                pdate,
                pmonth,
                billing_cycle,
                description,
                description,
                monto,
                valor_cuota,
                cuotas_pendientes,
                tx_type,
                third_party_name,
            ),
        )
        return int(cur.lastrowid)


def test_summary_empty_db_keeps_available_months_empty(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "empty.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    current_ym = _current_ym()

    with TestClient(app) as client:
        res = client.get("/api/analytics/summary")
        assert res.status_code == 200
        data = res.json()
        assert data["available_months"] == []
        assert data["selected_month"] is None
        assert data["current_month"] == current_ym


def test_summary_available_months_includes_future_horizon_and_keeps_default(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "horizon.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    current_ym = _current_ym()
    prev_ym = add_months(current_ym, -1)

    with TestClient(app) as client:
        _insert_tx(
            db_path,
            dedupe_key="tx-prev-1",
            billing_cycle=prev_ym,
            description="COMPRA PASADA",
            monto=12000,
            valor_cuota=12000,
        )

        res = client.get("/api/analytics/summary")
        assert res.status_code == 200
        data = res.json()
        assert data["current_month"] == current_ym
        # Default selection never picks a future month; falls back to latest <= current_ym
        assert data["selected_month"] == prev_ym

        expected_future = [add_months(current_ym, i) for i in range(1, FUTURE_SUMMARY_MONTHS + 1)]
        expected = sorted({prev_ym, current_ym, *expected_future}, reverse=True)
        assert data["available_months"] == expected


def test_summary_future_month_projects_installments_and_budget_overrides(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "future_proj.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    current_ym = _current_ym()
    m_plus_3 = add_months(current_ym, 3)
    m_plus_6 = add_months(current_ym, 6)

    with TestClient(app) as client:
        # Own installment: 4 cuotas pendientes -> active at +1..+4, gone at +6
        _insert_tx(
            db_path,
            dedupe_key="inst-own-4",
            billing_cycle=current_ym,
            description="NOTEBOOK PROPIA",
            monto=500000,
            valor_cuota=100000,
            cuotas_pendientes=4,
            tx_type="gasto",
        )
        # Third-party installment: 8 cuotas pendientes -> active at +3 and +6
        _insert_tx(
            db_path,
            dedupe_key="inst-tp-8",
            billing_cycle=current_ym,
            description="TELEVISOR JUAN",
            monto=400000,
            valor_cuota=50000,
            cuotas_pendientes=8,
            tx_type="terceros",
            third_party_name="Juan",
        )

        cats_res = client.get("/api/categories")
        assert cats_res.status_code == 200
        cat_id = cats_res.json()[0]["id"]

        put_res = client.put(f"/api/budgets/{m_plus_3}/{cat_id}", json={"budget": 123456})
        assert put_res.status_code == 200

        res3 = client.get(f"/api/analytics/summary?month={m_plus_3}")
        assert res3.status_code == 200
        d3 = res3.json()
        assert d3["selected_month"] == m_plus_3
        assert d3["current_month"] == current_ym
        assert d3["pacing"] is None
        assert d3["kpis"]["projected_cmr_own"] == 100000
        assert d3["kpis"]["projected_cmr_third_party"] == 50000
        assert d3["kpis"]["projected_cmr_total"] == 150000
        cat_row_3 = next(c for c in d3["by_category"] if c["category_id"] == cat_id)
        assert cat_row_3["budget"] == 123456
        assert cat_row_3["has_monthly_override"] is True

        res6 = client.get(f"/api/analytics/summary?month={m_plus_6}")
        assert res6.status_code == 200
        d6 = res6.json()
        assert d6["selected_month"] == m_plus_6
        assert d6["pacing"] is None
        assert d6["kpis"]["projected_cmr_own"] == 0
        assert d6["kpis"]["projected_cmr_third_party"] == 50000
        assert d6["kpis"]["projected_cmr_total"] == 50000


def test_pending_items_future_month_needs_seed_and_idempotent_seed(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "future_pending.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    current_ym = _current_ym()
    m_plus_3 = add_months(current_ym, 3)
    m_plus_13 = add_months(current_ym, FUTURE_SUMMARY_MONTHS + 1)
    cal_month_3 = str(int(m_plus_3.split("-")[1]))
    other_cal_month = str((int(cal_month_3) % 12) + 1)

    with TestClient(app) as client:
        # Third-party installment active at +3
        _insert_tx(
            db_path,
            dedupe_key="tp-seed-6",
            billing_cycle=current_ym,
            description="COMPRA TERCERO",
            monto=180000,
            valor_cuota=30000,
            cuotas_pendientes=6,
            tx_type="terceros",
            third_party_name="Maria",
        )

        # Fixed expenses: one applies to m_plus_3, one does not
        fe_match = client.post(
            "/api/fixed-expenses",
            json={
                "name": "Contribuciones Trimestral",
                "amount": 90000,
                "active_months": cal_month_3,
                "is_active": True,
            },
        )
        assert fe_match.status_code == 200

        fe_skip = client.post(
            "/api/fixed-expenses",
            json={
                "name": "Seguro Otro Mes",
                "amount": 40000,
                "active_months": other_cal_month,
                "is_active": True,
            },
        )
        assert fe_skip.status_code == 200

        # Beyond horizon -> needs_seed must be False
        beyond = client.get(f"/api/pending-items?month={m_plus_13}")
        assert beyond.status_code == 200
        assert beyond.json()["needs_seed"] is False

        # Within horizon -> needs_seed is True, without DB writes on GET
        before = client.get(f"/api/pending-items?month={m_plus_3}")
        assert before.status_code == 200
        before_data = before.json()
        assert before_data["needs_seed"] is True
        assert before_data["items"] == []

        with get_conn(db_path) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM pending_items WHERE month = ?", (m_plus_3,)).fetchone()[0]
            flag = conn.execute(
                "SELECT 1 FROM app_settings WHERE key = ?",
                (f"pending_auto_seeded:{m_plus_3}",),
            ).fetchone()
            assert cnt == 0
            assert flag is None

        # Seed explicitly -> idempotent
        seed1 = client.post(f"/api/pending-items/seed?month={m_plus_3}")
        assert seed1.status_code == 200
        assert seed1.json()["seeded_months"] == [m_plus_3]

        seed2 = client.post(f"/api/pending-items/seed?month={m_plus_3}")
        assert seed2.status_code == 200
        assert seed2.json()["seeded_months"] == []

        after = client.get(f"/api/pending-items?month={m_plus_3}")
        assert after.status_code == 200
        after_data = after.json()
        assert after_data["needs_seed"] is False

        names = [item["name"] for item in after_data["items"]]
        assert "Contribuciones Trimestral" in names
        assert "Seguro Otro Mes" not in names
        assert any("Maria" in n for n in names)


def test_month_forecast_flags_for_future_month(tmp_path: Path, monkeypatch):
    import calendar

    db_path = tmp_path / "forecast_future.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))

    current_ym = _current_ym()
    next_ym = add_months(current_ym, 1)
    ny, nm = map(int, next_ym.split("-"))
    next_days = calendar.monthrange(ny, nm)[1]

    with TestClient(app) as client:
        cur_data = client.get(f"/api/analytics/summary?month={current_ym}").json()
        cur_fc = cur_data["month_forecast"]
        assert cur_fc["is_current_month"] is True
        assert cur_fc["is_future_month"] is False

        fut_data = client.get(f"/api/analytics/summary?month={next_ym}").json()
        fut_fc = fut_data["month_forecast"]
        assert fut_fc["is_current_month"] is False
        assert fut_fc["is_future_month"] is True
        assert fut_fc["day_of_month"] == 0
        assert fut_fc["days_remaining"] == next_days
