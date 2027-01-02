from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from app.ai_service import get_ai_cache
from app.db import get_conn, init_db
from app.main import app
from app.migrations import migrate
from app.seed_data import seed_initial_data


@pytest.fixture()
def suggest_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    db_file = tmp_path / "test_ai_suggest_categories.db"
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
        other_cats = [cid for cname, cid in cats.items() if cid != cat_super]
        cat_other = other_cats[0] if other_cats else cat_super

        sub_super_row = conn.execute(
            "SELECT id FROM subcategories WHERE category_id = ? LIMIT 1",
            (cat_super,),
        ).fetchone()
        if sub_super_row:
            sub_super = int(sub_super_row["id"])
        else:
            cur = conn.execute(
                "INSERT INTO subcategories (category_id, name) VALUES (?, 'Despensa')",
                (cat_super,),
            )
            sub_super = int(cur.lastrowid)

        sub_other_row = conn.execute(
            "SELECT id FROM subcategories WHERE category_id = ? LIMIT 1",
            (cat_other,),
        ).fetchone()
        if sub_other_row:
            sub_other = int(sub_other_row["id"])
        else:
            cur = conn.execute(
                "INSERT INTO subcategories (category_id, name) VALUES (?, 'Otro Sub')",
                (cat_other,),
            )
            sub_other = int(cur.lastrowid)

        cur = conn.execute(
            """
            INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active)
            VALUES ('CMR Visa', 'Falabella', '1234', 1500000, 1)
            """
        )
        card_id = int(cur.lastrowid)

        # Regla existente para probar detección de duplicados.
        conn.execute(
            """
            INSERT INTO rules (pattern, match_type, titular_filter, tx_type, category_id, priority)
            VALUES ('UBER', 'contains', 'all', 'gasto', ?, 30)
            """,
            (cat_other,),
        )
        initial_rules_count = int(conn.execute("SELECT COUNT(*) AS cnt FROM rules").fetchone()["cnt"])

        # Historial ya categorizado para probar fallback determinista.
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto,
                cuotas_pendientes, valor_cuota, tx_type, category_id, subcategory_id,
                credit_card_id, categorized_by, updated_at
            ) VALUES (
                'hist-jumbo', 'credit_cmr', '2026-10-10', '2026-10', '2026-10',
                'JUMBO COSTANERA', 'JUMBO COSTANERA', 'Titular', 42000,
                0, 42000, 'gasto', ?, ?, ?, 'manual', '2026-10-10 10:00:00'
            )
            """,
            (cat_super, sub_super, card_id),
        )

        tx_ids: dict[str, int] = {}
        uncat_rows = [
            ("uncat-1", "credit_cmr", "2026-11-05", "2026-11", "JUMBO COSTANERA", "Titular", 35000, card_id),
            ("uncat-2", "credit_cmr", "2026-11-06", "2026-11", "JUMBO COSTANERA SUC 2", "Titular", 18000, None),  # legacy NULL card
            ("uncat-3", "credit_cmr", "2026-11-07", "2026-11", "UBER EATS", "Adicional", 12000, card_id),
            ("uncat-4", "debit_checking", "2026-11-08", "2026-11", "COMPRA TERCERO X", "Titular", 25000, None),
            ("uncat-prev", "credit_cmr", "2026-10-20", "2026-10", "COMERCIO OCTUBRE", "Titular", 9000, card_id),
        ]
        for dk, acct, pdate, bcycle, desc, titular, amt, cc_id in uncat_rows:
            c = conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, titular_adicional, monto,
                    cuotas_pendientes, valor_cuota, tx_type, credit_card_id,
                    categorized_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'gasto', ?, 'uncategorized', '2026-11-08 10:00:00')
                """,
                (dk, acct, pdate, bcycle, bcycle, desc, desc, titular, amt, amt, cc_id),
            )
            tx_ids[dk] = int(c.lastrowid)

        conn.execute(
            """
            INSERT INTO uploads (filename, account_type, billing_cycle, total_rows, inserted_rows, uploaded_at)
            VALUES ('cmr_2026_11.pdf', 'credit_cmr', '2026-11', 5, 5, '2026-11-08 10:05:00')
            """
        )

    yield {
        "db_file": db_file,
        "cat_super": cat_super,
        "cat_other": cat_other,
        "sub_super": sub_super,
        "sub_other": sub_other,
        "card_id": card_id,
        "tx_ids": tx_ids,
        "initial_rules_count": initial_rules_count,
    }
    get_ai_cache().clear()


def test_suggest_categories_mocked_agy_no_mutation_and_cache(suggest_db: dict) -> None:
    tx_ids = suggest_db["tx_ids"]
    cat_super = suggest_db["cat_super"]
    sub_super = suggest_db["sub_super"]

    payload = {
        "suggestions": [
            {
                "transaction_id": tx_ids["uncat-1"],
                "tx_type": "gasto",
                "category_id": cat_super,
                "subcategory_id": sub_super,
                "third_party_name": None,
                "confidence": 0.92,
                "reason": "Compra recurrente en supermercado Jumbo.",
                "suggested_rule": {
                    "pattern": "SUPER_NUEVO_TEST",
                    "match_type": "contains",
                    "titular_filter": "all",
                    "priority": 35,
                    "already_exists": False,
                },
            },
            {
                "transaction_id": tx_ids["uncat-2"],
                "tx_type": "gasto",
                "category_id": cat_super,
                "subcategory_id": sub_super,
                "third_party_name": None,
                "confidence": 0.88,
                "reason": "Mismo comercio Jumbo.",
                "suggested_rule": {
                    "pattern": "SUPER_NUEVO_TEST",
                    "match_type": "contains",
                    "titular_filter": "all",
                    "priority": 35,
                    "already_exists": False,
                },
            },
        ]
    }
    fake_proc = SimpleNamespace(
        returncode=0,
        stdout=f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```",
        stderr="",
    )

    with TestClient(app) as client:
        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch("app.ai_service.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            r1 = client.post(
                "/api/ai/suggest-categories",
                json={"month": "2026-11", "account_type": "credit_cmr"},
            )
            assert r1.status_code == 200
            body1 = r1.json()
            assert body1["source"] == "agy"
            assert body1["cached"] is False
            assert body1["total_uncategorized"] == 3  # uncat-1, uncat-2 (legacy NULL), uncat-3
            assert len(body1["suggestions"]) == 2
            s1 = body1["suggestions"][0]
            assert s1["transaction_id"] == tx_ids["uncat-1"]
            assert s1["category_id"] == cat_super
            assert s1["subcategory_id"] == sub_super
            assert s1["category_name"] is not None
            assert s1["suggested_rule"]["pattern"] == "SUPER_NUEVO_TEST"
            assert s1["suggested_rule"]["already_exists"] is False
            assert mock_run.call_count == 1

            # Verificar no mutación en BD.
            with get_conn(suggest_db["db_file"]) as conn:
                uncat_cnt = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM transactions WHERE categorized_by = 'uncategorized'"
                ).fetchone()["cnt"]
                rules_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM rules").fetchone()["cnt"]
                assert uncat_cnt == 5
                assert rules_cnt == suggest_db["initial_rules_count"]

            # Segundo llamado: cache hit.
            r2 = client.post(
                "/api/ai/suggest-categories",
                json={"month": "2026-11", "account_type": "credit_cmr"},
            )
            assert r2.status_code == 200
            assert r2.json()["cached"] is True
            assert mock_run.call_count == 1

            # force_refresh salta caché.
            r3 = client.post(
                "/api/ai/suggest-categories",
                json={"month": "2026-11", "account_type": "credit_cmr", "force_refresh": True},
            )
            assert r3.status_code == 200
            assert r3.json()["cached"] is False
            assert mock_run.call_count == 2


def test_suggest_categories_sanitization(suggest_db: dict) -> None:
    tx_ids = suggest_db["tx_ids"]
    cat_super = suggest_db["cat_super"]
    sub_other = suggest_db["sub_other"]

    bad_payload = {
        "suggestions": [
            # Fuera del lote solicitado -> debe filtrarse.
            {
                "transaction_id": 999999,
                "tx_type": "gasto",
                "category_id": cat_super,
                "confidence": 0.9,
                "reason": "Inexistente",
            },
            # Categoría inexistente y subcategoría de otra categoría + regex ReDoS inseguro.
            {
                "transaction_id": tx_ids["uncat-1"],
                "tx_type": "gasto",
                "category_id": 888888,
                "subcategory_id": sub_other,
                "third_party_name": "No debería quedar",
                "confidence": 0.8,
                "reason": "Sanitizar",
                "suggested_rule": {
                    "pattern": "(a+)+$",
                    "match_type": "regex",
                    "titular_filter": "all",
                    "priority": 40,
                },
            },
            # Duplicado de transaction_id -> debe ignorarse.
            {
                "transaction_id": tx_ids["uncat-1"],
                "tx_type": "gasto",
                "category_id": cat_super,
                "confidence": 0.5,
                "reason": "Duplicado",
            },
            # Terceros con category_id -> debe limpiar categoría/subcategoría; regla duplicada -> already_exists=True.
            {
                "transaction_id": tx_ids["uncat-3"],
                "tx_type": "terceros",
                "category_id": cat_super,
                "subcategory_id": suggest_db["sub_super"],
                "third_party_name": "Hermano",
                "confidence": 0.75,
                "reason": "Compra para tercero",
                "suggested_rule": {
                    "pattern": "uber",
                    "match_type": "contains",
                    "titular_filter": "all",
                    "priority": 30,
                },
            },
        ]
    }
    fake_proc = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(bad_payload, ensure_ascii=False),
        stderr="",
    )

    with TestClient(app) as client:
        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch("app.ai_service.subprocess.run", return_value=fake_proc),
        ):
            r = client.post(
                "/api/ai/suggest-categories",
                json={"transaction_ids": [tx_ids["uncat-1"], tx_ids["uncat-3"]]},
            )
            assert r.status_code == 200
            data = r.json()
            assert len(data["suggestions"]) == 2

            by_id = {s["transaction_id"]: s for s in data["suggestions"]}
            s1 = by_id[tx_ids["uncat-1"]]
            assert s1["category_id"] is not None or s1["subcategory_id"] is None
            assert s1["category_id"] != 888888
            assert s1["third_party_name"] is None
            assert s1["suggested_rule"]["match_type"] == "contains"

            s3 = by_id[tx_ids["uncat-3"]]
            assert s3["tx_type"] == "terceros"
            assert s3["category_id"] is None
            assert s3["subcategory_id"] is None
            assert s3["third_party_name"] == "Hermano"
            assert s3["suggested_rule"]["already_exists"] is True


def test_suggest_categories_fallback_when_agy_unavailable_or_invalid_json(suggest_db: dict) -> None:
    tx_ids = suggest_db["tx_ids"]
    cat_super = suggest_db["cat_super"]

    with TestClient(app) as client:
        # 1) agy no disponible -> fallback determinista usando historial (JUMBO).
        with patch("app.ai_service.shutil.which", return_value=None):
            r1 = client.post(
                "/api/ai/suggest-categories",
                json={"month": "2026-11", "account_type": "credit_cmr"},
            )
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["source"] == "fallback"
            assert b1["cached"] is False
            by_id = {s["transaction_id"]: s for s in b1["suggestions"]}
            assert by_id[tx_ids["uncat-1"]]["category_id"] == cat_super
            assert by_id[tx_ids["uncat-2"]]["category_id"] == cat_super  # legacy NULL card included

        # 2) agy retorna salida inválida -> degradar a fallback sin cachear.
        bad_proc = SimpleNamespace(returncode=0, stdout="no soy json", stderr="")
        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch("app.ai_service.subprocess.run", return_value=bad_proc),
        ):
            r2 = client.post(
                "/api/ai/suggest-categories",
                json={"month": "2026-11", "account_type": "credit_cmr"},
            )
            assert r2.status_code == 200
            assert r2.json()["source"] == "fallback"
            assert r2.json()["cached"] is False


def test_approve_suggestion_persists_creates_rule_and_invalidates_cache(suggest_db: dict) -> None:
    tx_ids = suggest_db["tx_ids"]
    cat_super = suggest_db["cat_super"]
    sub_super = suggest_db["sub_super"]

    fake_proc = SimpleNamespace(
        returncode=0,
        stdout=json.dumps(
            {
                "suggestions": [
                    {
                        "transaction_id": tx_ids["uncat-1"],
                        "tx_type": "gasto",
                        "category_id": cat_super,
                        "subcategory_id": sub_super,
                        "confidence": 0.9,
                        "reason": "Supermercado",
                        "suggested_rule": {
                            "pattern": "JUMBO",
                            "match_type": "contains",
                            "titular_filter": "all",
                            "priority": 35,
                        },
                    }
                ]
            }
        ),
        stderr="",
    )

    with TestClient(app) as client:
        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch("app.ai_service.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            s_before = client.get("/api/analytics/summary?month=2026-11").json()
            uncat_before = s_before["kpis"]["total_uncategorized_count"]

            r1 = client.post("/api/ai/suggest-categories", json={"month": "2026-11"})
            assert r1.status_code == 200
            fp1 = r1.json()["fingerprint"]
            assert mock_run.call_count == 1

            # Aprobar vía PATCH /api/transactions/{tx_id} con save_rule=True.
            patch_res = client.patch(
                f"/api/transactions/{tx_ids['uncat-1']}",
                json={
                    "tx_type": "gasto",
                    "category_id": cat_super,
                    "subcategory_id": sub_super,
                    "save_rule": True,
                    "rule_pattern": "JUMBO",
                    "rule_match_type": "contains",
                    "rule_titular_filter": "all",
                    "rule_priority": 35,
                    "apply_rule_to_existing": True,
                },
            )
            assert patch_res.status_code == 200
            pbody = patch_res.json()
            assert pbody["transaction"]["categorized_by"] == "manual"
            assert pbody["created_rule_id"] is not None
            assert pbody["retro_updated"] >= 1  # uncat-2 ("JUMBO COSTANERA SUC 2")

            s_after = client.get("/api/analytics/summary?month=2026-11").json()
            assert s_after["kpis"]["total_uncategorized_count"] < uncat_before

            # Nueva llamada a suggest-categories debe ver fingerprint distinto y no usar caché vieja.
            r2 = client.post("/api/ai/suggest-categories", json={"month": "2026-11"})
            assert r2.status_code == 200
            assert r2.json()["cached"] is False
            assert r2.json()["fingerprint"] != fp1
            assert mock_run.call_count == 2
