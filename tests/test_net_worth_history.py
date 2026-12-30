from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    db_path = tmp_path / "nw_history.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return db_path


def test_net_worth_snapshots_crud_and_deltas(isolated_env):
    from app.projections import add_months
    m2 = datetime.now().strftime("%Y-%m")
    m1 = add_months(m2, -1)

    with TestClient(app) as client:
        # Seed initial balances/settings
        res = client.patch("/api/settings", json={"investment_balance_fintual": 1000000})
        assert res.status_code == 200

        # Create snapshot for m1
        r1 = client.post(
            "/api/analytics/net-worth/snapshots",
            json={"month": m1, "notes": "Cierre mes 1"},
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["month"] == m1
        assert d1["source"] == "manual"
        assert d1["notes"] == "Cierre mes 1"
        assert d1["fintual_balance"] == 1000000
        nw1 = d1["net_worth"]

        # Update balance and create snapshot for m2
        client.patch("/api/settings", json={"investment_balance_fintual": 1500000})
        r2 = client.post(
            "/api/analytics/net-worth/snapshots",
            json={"month": m2, "notes": "Cierre mes 2"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["net_worth"] == nw1 + 500000

        # Overwrite same month (m2) is idempotent and updates notes
        client.patch("/api/settings", json={"investment_balance_fintual": 1600000})
        r2_upd = client.post(
            "/api/analytics/net-worth/snapshots",
            json={"month": m2, "notes": "Ajuste mes 2"},
        )
        assert r2_upd.status_code == 200
        assert r2_upd.json()["notes"] == "Ajuste mes 2"
        assert r2_upd.json()["net_worth"] == nw1 + 600000

        # History endpoint computes mom_delta, mom_pct, period_delta
        hist = client.get("/api/analytics/net-worth/history?limit=24")
        assert hist.status_code == 200, hist.text
        hdata = hist.json()
        assert hdata["count"] == 2
        assert hdata["latest_month"] == m2
        assert hdata["mom_delta"] == 600000
        assert hdata["period_delta"] == 600000
        assert isinstance(hdata["mom_pct"], (int, float))
        assert [item["month"] for item in hdata["items"]] == [m1, m2]

        # Delete snapshot
        del_bad = client.delete("/api/analytics/net-worth/snapshots/2026-99")
        assert del_bad.status_code == 400
        del_missing = client.delete("/api/analytics/net-worth/snapshots/2025-12")
        assert del_missing.status_code == 404
        del_ok = client.delete(f"/api/analytics/net-worth/snapshots/{m1}")
        assert del_ok.status_code == 200
        assert del_ok.json()["deleted"] is True

        hist2 = client.get("/api/analytics/net-worth/history")
        assert hist2.status_code == 200
        assert hist2.json()["count"] == 1


def test_net_worth_auto_capture_does_not_overwrite_manual(isolated_env):
    current_ym = datetime.now().strftime("%Y-%m")
    with TestClient(app) as client:
        # Seed a transaction so auto-capture triggers
        client.patch("/api/settings", json={"initial_balance_cash": 250000})
        hist = client.get("/api/analytics/net-worth/history")
        assert hist.status_code == 200
        items = hist.json()["items"]
        assert len(items) == 1
        assert items[0]["month"] == current_ym
        assert items[0]["source"] == "auto"

        # Now save manual snapshot for current month
        client.patch("/api/settings", json={"initial_balance_cash": 350000})
        r_man = client.post(
            "/api/analytics/net-worth/snapshots",
            json={"month": current_ym, "notes": "Manual lock"},
        )
        assert r_man.status_code == 200
        assert r_man.json()["source"] == "manual"
        assert r_man.json()["cash_balance"] == 350000

        # Subsequent GET /history must NOT overwrite manual snapshot even if cash changes
        client.patch("/api/settings", json={"initial_balance_cash": 450000})
        hist2 = client.get("/api/analytics/net-worth/history")
        assert hist2.status_code == 200
        cur_item = [x for x in hist2.json()["items"] if x["month"] == current_ym][0]
        assert cur_item["source"] == "manual"
        assert cur_item["notes"] == "Manual lock"
        assert cur_item["cash_balance"] == 350000


from app.migrations import CURRENT_SCHEMA_VERSION

def test_migration_v11_to_v12_non_destructive(isolated_env):
    db_path = isolated_env
    # Simulate an existing v11 DB without net_worth_snapshots table
    with TestClient(app):
        pass
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE IF EXISTS net_worth_snapshots")
    conn.execute("PRAGMA user_version = 11")
    conn.commit()
    conn.close()

    # Running lifespan should migrate v11 -> CURRENT_SCHEMA_VERSION cleanly
    with TestClient(app) as client:
        res = client.get("/api/analytics/net-worth/history")
        assert res.status_code == 200

    conn = sqlite3.connect(db_path)
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='net_worth_snapshots'"
    ).fetchone()
    conn.close()
    assert ver == CURRENT_SCHEMA_VERSION
    assert tbl is not None


def test_migration_v12_to_v13_non_destructive(isolated_env):
    db_path = isolated_env
    with TestClient(app):
        pass
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE IF EXISTS net_worth_snapshots")
    conn.execute("DROP TABLE IF EXISTS transaction_reconciliations")
    conn.execute("PRAGMA user_version = 12")
    conn.commit()
    conn.close()

    # Running lifespan should migrate v12 -> v13 (>= 13) cleanly
    with TestClient(app) as client:
        res = client.get("/api/analytics/net-worth/history")
        assert res.status_code == 200

    conn = sqlite3.connect(db_path)
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    nw_tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='net_worth_snapshots'"
    ).fetchone()
    rec_tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='transaction_reconciliations'"
    ).fetchone()
    conn.close()
    assert CURRENT_SCHEMA_VERSION >= 13
    assert ver == CURRENT_SCHEMA_VERSION
    assert nw_tbl is not None
    assert rec_tbl is not None
