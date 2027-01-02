from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from app.ai_service import (
    build_dashboard_brief_context,
    detect_month_anomalies,
    get_ai_cache,
)
from app.db import get_conn, init_db
from app.main import app
from app.migrations import migrate
from app.seed_data import seed_initial_data


@pytest.fixture()
def brief_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "test_ai_brief.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    monkeypatch.setenv("GASTOS_FAST_TEST", "1")
    get_ai_cache().clear()

    init_db(db_file)
    seed_initial_data()
    migrate()

    with get_conn(db_file) as conn:
        cats = {
            str(r["name"]): int(r["id"])
            for r in conn.execute("SELECT id, name FROM categories").fetchall()
        }
        cat_super = cats.get("Supermercado") or next(iter(cats.values()))
        cat_ocio = cats.get("Ocio") or cat_super
        conn.execute(
            "UPDATE categories SET monthly_budget = 200000 WHERE id = ?",
            (cat_super,),
        )

        # Creamos una tarjeta explícita para probar filtros por credit_card_id y compatibilidad con NULL.
        cur = conn.execute(
            """
            INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active)
            VALUES ('CMR Visa', 'Falabella', '1234', 1500000, 1)
            """
        )
        card_id = int(cur.lastrowid)

        rows = [
            # Meses previos (baseline 3M) en Supermercado ~50.000/mes
            (
                "prev-1", "credit_cmr", "2026-08-10", "2026-08", "2026-08",
                "JUMBO MAIPU", "Titular", 50000, 50000, "gasto", cat_super, None,
            ),
            (
                "prev-2", "credit_cmr", "2026-09-12", "2026-09", "2026-09",
                "JUMBO MAIPU", "Titular", 52000, 52000, "gasto", cat_super, None,
            ),
            (
                "prev-3", "credit_cmr", "2026-10-14", "2026-10", "2026-10",
                "JUMBO MAIPU", "Titular", 48000, 48000, "gasto", cat_super, None,
            ),
            # Mes objetivo 2026-11:
            # 1) Pico en Supermercado (suma 140.000 vs promedio ~50.000 -> +180%)
            (
                "cur-1", "credit_cmr", "2026-11-05", "2026-11", "2026-11",
                "JUMBO MAIPU", "Titular", 90000, 90000, "gasto", cat_super, card_id,
            ),
            # 2) Fila legada (credit_card_id IS NULL)
            (
                "cur-legacy", "credit_cmr", "2026-11-06", "2026-11", "2026-11",
                "JUMBO MAIPU", "Titular", 50000, 50000, "gasto", cat_super, None,
            ),
            # 3) Posibles duplicados (misma fecha, mismo monto, descripción similar, distinto dedup_key)
            (
                "cur-dup-1", "credit_cmr", "2026-11-09", "2026-11", "2026-11",
                "CAFE HABITS PROVIDENCIA", "Titular", 12500, 12500, "gasto", cat_ocio, card_id,
            ),
            (
                "cur-dup-2", "credit_cmr", "2026-11-09", "2026-11", "2026-11",
                "CAFE HABITS PROVIDENCI", "Titular", 12500, 12500, "gasto", cat_ocio, card_id,
            ),
            # 4) Comercio nuevo grande (>= 40.000, no visto en meses previos)
            (
                "cur-new-big", "credit_cmr", "2026-11-11", "2026-11", "2026-11",
                "APPLE STORE PARQUE ARAUCO", "Titular", 85000, 85000, "gasto", cat_ocio, card_id,
            ),
            # 5) Gasto de tarjeta Adicional (cuenta como propio pero se separa en real_vs_noise)
            (
                "cur-adic", "credit_cmr", "2026-11-12", "2026-11", "2026-11",
                "UBER TRIP", "Adicional", 15000, 15000, "gasto", cat_ocio, card_id,
            ),
            # 6) Gasto de terceros (no suma a own_spent)
            (
                "cur-terc", "credit_cmr", "2026-11-13", "2026-11", "2026-11",
                "FARMACIA TERCERO", "Titular", 30000, 30000, "terceros", cat_super, card_id,
            ),
            # 7) Pago tarjeta (no suma a own_spent)
            (
                "cur-pay", "debit_checking", "2026-11-15", "2026-11", "2026-11",
                "PAGO TARJETA CMR", "Titular", 200000, -200000, "pago_tarjeta", None, None,
            ),
            # 8) Gasto en débito para verificar filtro account_type
            (
                "cur-deb", "debit_checking", "2026-11-16", "2026-11", "2026-11",
                "PANADERIA LOCAL", "Titular", 8000, 8000, "gasto", cat_super, None,
            ),
        ]

        for (
            dk, acct, pdate, pmonth, bcycle, desc, titular, monto, vcuota, tx_type, cat_id, cc_id
        ) in rows:
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, titular_adicional, monto,
                    cuotas_pendientes, valor_cuota, tx_type, category_id,
                    credit_card_id, categorized_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 'manual', '2026-11-16 10:00:00')
                """,
                (dk, acct, pdate, pmonth, bcycle, desc, desc, titular, monto, vcuota, tx_type, cat_id, cc_id),
            )
        conn.execute(
            """
            INSERT INTO uploads (filename, account_type, billing_cycle, total_rows, inserted_rows, uploaded_at)
            VALUES ('cmr_2026_11.pdf', 'credit_cmr', '2026-11', 12, 12, '2026-11-16 10:05:00')
            """
        )

    yield db_file
    get_ai_cache().clear()


def test_detect_anomalies_and_real_vs_noise(brief_db: Path) -> None:
    with get_conn(brief_db) as conn:
        anomalies = detect_month_anomalies(conn, "2026-11")
        reasons = {a["reason"] for a in anomalies}
        assert "posible_duplicado" in reasons
        assert "monto_inusual_categoria" in reasons
        assert "comercio_nuevo_grande" in reasons

        for a in anomalies:
            assert a["description"]
            assert a["date"]
            assert a["amount"] > 0
            assert a["explanation"]

        ctx = build_dashboard_brief_context(conn, month="2026-11")
        s = ctx["summary"]
        # own_spent = 90000 + 50000(legacy) + 12500 + 12500 + 85000 + 15000(adic) + 8000(debit) = 273000
        assert s["own_spent"] == 273000
        assert s["third_party_total"] == 30000
        assert s["adicional_spent"] == 15000
        assert s["payments_total"] == 200000
        assert ctx["comparison"]["baseline_months"] == ["2026-10", "2026-09", "2026-08"]
        assert ctx["comparison"]["avg_3m_own_spent"] == 50000
        assert ctx["comparison"]["delta_vs_avg_3m"] == 223000


def test_dashboard_brief_with_mocked_agy_and_cache(brief_db: Path) -> None:
    fake_payload = {
        "headline": "Noviembre tuvo un gasto propio alto impulsado por Supermercado.",
        "findings": [
            "Gasto propio muy sobre el promedio de 3 meses.",
            "Supermercado lideró la variación mensual.",
            "Se detectaron posibles cargos duplicados en café.",
        ],
        "real_vs_noise": {
            "own_spent": 999999,  # Debe sobrescribirse por el valor autoritativo de Python
            "third_party_total": 0,
            "adicional_spent": 0,
            "payments_total": 0,
            "summary_note": "Separación limpia entre gasto real y ruido.",
        },
        "anomalies": [
            {
                "description": "CAFE HABITS PROVIDENCI",
                "amount": 12500,
                "date": "2026-11-09",
                "reason": "posible_duplicado",
                "explanation": "Dos cargos muy similares el mismo día por igual monto.",
            }
        ],
    }
    fake_proc = SimpleNamespace(
        returncode=0,
        stdout=f"```json\n{json.dumps(fake_payload, ensure_ascii=False)}\n```",
        stderr="",
    )

    with TestClient(app) as client:
        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch("app.ai_service.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            r1 = client.post("/api/ai/dashboard-brief", json={"month": "2026-11"})
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["source"] == "agy"
            assert b1["cached"] is False
            assert b1["headline"] == fake_payload["headline"]
            assert len(b1["findings"]) == 3
            assert b1["real_vs_noise"]["own_spent"] == 273000
            assert b1["real_vs_noise"]["third_party_total"] == 30000
            assert b1["real_vs_noise"]["adicional_spent"] == 15000
            assert b1["real_vs_noise"]["payments_total"] == 200000
            assert b1["real_vs_noise"]["summary_note"] == "Separación limpia entre gasto real y ruido."
            assert mock_run.call_count == 1

            # Segundo llamado: cache hit
            r2 = client.post("/api/ai/dashboard-brief", json={"month": "2026-11"})
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["cached"] is True
            assert b2["fingerprint"] == b1["fingerprint"]
            assert mock_run.call_count == 1

            # force_refresh salta la caché
            r3 = client.post(
                "/api/ai/dashboard-brief",
                json={"month": "2026-11", "force_refresh": True},
            )
            assert r3.status_code == 200
            assert r3.json()["cached"] is False
            assert mock_run.call_count == 2

            # Cambiar datos en la BD invalida la caché automáticamente
            with get_conn(brief_db) as conn:
                conn.execute(
                    """
                    INSERT INTO transactions (
                        dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                        description_raw, description_clean, titular_adicional, monto,
                        cuotas_pendientes, valor_cuota, tx_type, categorized_by, updated_at
                    ) VALUES ('cur-extra-cache', 'credit_cmr', '2026-11-18', '2026-11', '2026-11',
                              'LIBRERIA', 'LIBRERIA', 'Titular', 10000, 0, 10000, 'gasto', 'manual', '2026-11-18 10:00:00')
                    """
                )
            r4 = client.post("/api/ai/dashboard-brief", json={"month": "2026-11"})
            assert r4.status_code == 200
            b4 = r4.json()
            assert b4["cached"] is False
            assert b4["fingerprint"] != b1["fingerprint"]
            assert b4["real_vs_noise"]["own_spent"] == 283000
            assert mock_run.call_count == 3


def test_dashboard_brief_respects_filters(brief_db: Path) -> None:
    with get_conn(brief_db) as conn:
        card_id = int(
            conn.execute("SELECT id FROM credit_cards WHERE name = 'CMR Visa'").fetchone()["id"]
        )

    with TestClient(app) as client:
        with patch("app.ai_service.shutil.which", return_value=None):
            # Filtro débito
            r_deb = client.post(
                "/api/ai/dashboard-brief",
                json={"month": "2026-11", "account_type": "debit_checking"},
            )
            assert r_deb.status_code == 200
            deb_rvn = r_deb.json()["real_vs_noise"]
            assert deb_rvn["own_spent"] == 8000
            assert deb_rvn["third_party_total"] == 0
            assert deb_rvn["payments_total"] == 200000

            # Filtro por credit_card_id (excluye fila legada NULL y débito)
            r_card = client.post(
                "/api/ai/dashboard-brief",
                json={"month": "2026-11", "credit_card_id": card_id},
            )
            assert r_card.status_code == 200
            card_rvn = r_card.json()["real_vs_noise"]
            # 90000 + 12500 + 12500 + 85000 + 15000 = 215000
            assert card_rvn["own_spent"] == 215000
            assert card_rvn["third_party_total"] == 30000
            assert card_rvn["adicional_spent"] == 15000
            assert card_rvn["payments_total"] == 0


def test_dashboard_brief_fallback_does_not_poison_cache(brief_db: Path) -> None:
    with TestClient(app) as client:
        with patch("app.ai_service.shutil.which", return_value=None):
            r_fb = client.post("/api/ai/dashboard-brief", json={"month": "2026-11"})
        assert r_fb.status_code == 200
        fb = r_fb.json()
        assert fb["source"] == "fallback"
        assert fb["cached"] is False
        assert fb["headline"]
        assert 3 <= len(fb["findings"]) <= 4
        assert fb["real_vs_noise"]["own_spent"] == 273000
        assert len(fb["anomalies"]) >= 1

        # Al volver a estar disponible `agy`, no debe responder el fallback cacheado.
        agy_out = json.dumps(
            {
                "headline": "Brief generado por agy tras recuperación",
                "findings": ["F1", "F2", "F3"],
                "real_vs_noise": {
                    "own_spent": 273000,
                    "third_party_total": 30000,
                    "adicional_spent": 15000,
                    "payments_total": 200000,
                    "summary_note": "OK",
                },
                "anomalies": [],
            },
            ensure_ascii=False,
        )
        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch(
                "app.ai_service.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout=agy_out, stderr=""),
            ),
        ):
            r_ok = client.post("/api/ai/dashboard-brief", json={"month": "2026-11"})
        assert r_ok.status_code == 200
        assert r_ok.json()["source"] == "agy"
        assert r_ok.json()["cached"] is False
        assert r_ok.json()["headline"] == "Brief generado por agy tras recuperación"


def test_dashboard_brief_budget_excludes_unbudgeted_and_tracks_cycle_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #186: budget_used_pct debe medir solo categorías con presupuesto > 0, cp > 0 y cycle_date_range."""
    from app.ai_service import _build_dashboard_brief_prompt, _build_fallback_dashboard_brief

    db_file = tmp_path / "test_ai_brief_186.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    monkeypatch.setenv("GASTOS_FAST_TEST", "1")
    get_ai_cache().clear()

    init_db(db_file)
    seed_initial_data()
    migrate()

    with get_conn(db_file) as conn:
        conn.execute("UPDATE categories SET monthly_budget = 0")
        cats = [dict(r) for r in conn.execute("SELECT id, name FROM categories ORDER BY id ASC").fetchall()]
        cat_budgeted_id = int(cats[0]["id"])
        cat_unbudgeted_id = int(cats[1]["id"])
        cat_override_to_zero_id = int(cats[2]["id"])
        cat_override_to_pos_id = int(cats[3]["id"])
        conn.execute("UPDATE categories SET monthly_budget = 150000 WHERE id = ?", (cat_budgeted_id,))
        conn.execute("UPDATE categories SET monthly_budget = 90000 WHERE id = ?", (cat_override_to_zero_id,))
        # Overrides mensuales para 2027-01
        conn.execute(
            "INSERT INTO monthly_category_budgets (month, category_id, budget) VALUES ('2027-01', ?, 0)",
            (cat_override_to_zero_id,),
        )
        conn.execute(
            "INSERT INTO monthly_category_budgets (month, category_id, budget) VALUES ('2027-01', ?, 50000)",
            (cat_override_to_pos_id,),
        )
        # total_budget efectivo = 150000 + 0 + 50000 = 200000

        txs = [
            # En presupuesto (150k + 50k = 200k): 60k + 20k = 80k (40.0%)
            ("b186-1", "2027-01-02", "2027-01", "SUPER", 60000, 0, cat_budgeted_id),
            ("b186-2", "2026-12-28", "2026-12", "OVERRIDE POS CUOTA 1 PEND", 20000, 1, cat_override_to_pos_id),
            # Sin presupuesto: 300k (ppto 0) + 100k (cuotas_pendientes=3) + 50k (override a 0) + 10k (sin categoría) = 460k
            ("b186-3", "2026-12-30", "2026-12", "ARRIENDO", 300000, 0, cat_unbudgeted_id),
            ("b186-4", "2026-10-15", "2026-10", "CUOTA VIAJE", 100000, 3, cat_unbudgeted_id),
            ("b186-5", "2026-12-20", "2026-12", "OVERRIDE ZERO", 50000, 0, cat_override_to_zero_id),
            ("b186-6", "2026-12-21", "2026-12", "SIN CATEGORIA", 10000, 0, None),
        ]
        for dk, pdate, pmonth, desc, amount, cp, cat_id in txs:
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, titular_adicional, monto, valor_cuota,
                    cuotas_pendientes, tx_type, category_id
                ) VALUES (?, 'credit_cmr', ?, ?, '2027-01', ?, ?, 'Titular', ?, ?, ?, 'gasto', ?)
                """,
                (dk, pdate, pmonth, desc, desc, amount, amount, cp, cat_id),
            )

        ctx = build_dashboard_brief_context(conn, month="2027-01")
        summary = ctx["summary"]

        assert summary["total_budget"] == 200000
        assert summary["own_spent"] == 540000
        assert summary["budgeted_spent"] == 80000
        assert summary["unbudgeted_spent"] == 460000
        # cuotas_pendientes == 1 (20k) + cuotas_pendientes == 3 (100k) = 120k
        assert summary["installments_spent"] == 120000
        assert summary["one_cuota_spent"] == 420000
        assert summary["budget_used_pct"] == 40.0
        assert "own_spent_vs_budget_pct" not in summary
        assert ctx["cycle_date_range"] == {
            "min_purchase_date": "2026-10-15",
            "max_purchase_date": "2027-01-02",
        }

        fb = _build_fallback_dashboard_brief(ctx)
        joined_findings = " ".join(fb.findings)
        assert "40.0%" in fb.headline
        assert "categorías presupuestadas" in fb.headline.lower()
        assert "40.0%" in joined_findings
        assert "excedido" not in joined_findings.lower()
        assert "sin presupuesto" in joined_findings.lower()

        prompt = _build_dashboard_brief_prompt(ctx)
        assert "summary.budgeted_spent" in prompt
        assert "cycle_date_range" in prompt

        # Mes vacío sin gastos -> cycle_date_range debe ser None
        empty_ctx = build_dashboard_brief_context(conn, month="2027-05")
        assert empty_ctx["cycle_date_range"] is None
