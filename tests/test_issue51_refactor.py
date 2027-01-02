from __future__ import annotations

from datetime import datetime
import sqlite3
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.categorizer import apply_rules_to_existing
from app.db import get_conn
from app.debit_parser import DebitStatement, DebitTransaction
from app.pdf_parser import parse_falabella_lines
from app.projections import add_months


def _attach_sql_tracer(monkeypatch):
    executed_sql: list[str] = []
    real_connect = sqlite3.connect

    def traced_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(executed_sql.append)
        return conn

    monkeypatch.setattr("app.db.sqlite3.connect", traced_connect)
    return executed_sql


def _is_write_sql(sql: str) -> bool:
    head = sql.lstrip().upper()
    return head.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"))


def test_get_endpoints_execute_no_writes(client: TestClient, monkeypatch):
    current_ym = datetime.now().strftime("%Y-%m")
    next_ym = add_months(current_ym, 1)

    # Crear gasto fijo y movimiento para que los endpoints tengan datos reales
    r_fx = client.post(
        "/api/fixed-expenses",
        json={"name": "Internet Hogar", "amount": 25000, "active": True},
    )
    assert r_fx.status_code == 200

    r_tx = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": f"{current_ym}-05",
            "description": "SUPERMERCADO LIDER",
            "monto": 18000,
            "account_type": "debit_checking",
            "tx_type": "gasto",
        },
    )
    assert r_tx.status_code == 200

    # Simular estado previo sin auto-seed en app_settings ni pending_items
    with get_conn() as conn:
        conn.execute("DELETE FROM pending_items WHERE month IN (?, ?)", (current_ym, next_ym))
        conn.execute(
            "DELETE FROM app_settings WHERE key IN (?, ?)",
            (f"pending_auto_seeded:{current_ym}", f"pending_auto_seeded:{next_ym}"),
        )

    executed_sql = _attach_sql_tracer(monkeypatch)

    endpoints = [
        "/api/analytics/summary",
        f"/api/pending-items?month={current_ym}",
        "/api/transactions",
        "/api/projections",
        "/api/analytics/category-matrix",
        "/api/analytics/net-worth",
    ]
    for url in endpoints:
        executed_sql.clear()
        resp = client.get(url)
        assert resp.status_code == 200, f"{url} returned {resp.status_code}: {resp.text}"
        writes = [s for s in executed_sql if _is_write_sql(s)]
        assert writes == [], f"GET {url} executed DB writes: {writes}"


def test_pending_items_needs_seed_and_post_seed_idempotent(client: TestClient):
    current_ym = datetime.now().strftime("%Y-%m")
    next_ym = add_months(current_ym, 1)

    assert client.post(
        "/api/fixed-expenses",
        json={"name": "Arriendo Depto", "amount": 450000, "active": True},
    ).status_code == 200

    assert client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": f"{current_ym}-03",
            "description": "CAFE",
            "monto": 3500,
            "account_type": "debit_checking",
            "tx_type": "gasto",
        },
    ).status_code == 200

    # Limpiar flags/items para probar flujo explícito desde estado sin seed
    with get_conn() as conn:
        conn.execute("DELETE FROM pending_items WHERE month IN (?, ?)", (current_ym, next_ym))
        conn.execute(
            "DELETE FROM app_settings WHERE key IN (?, ?)",
            (f"pending_auto_seeded:{current_ym}", f"pending_auto_seeded:{next_ym}"),
        )

    r_before = client.get(f"/api/pending-items?month={current_ym}")
    assert r_before.status_code == 200
    d_before = r_before.json()
    assert d_before["needs_seed"] is True
    assert d_before["items"] == []

    r_seed = client.post(f"/api/pending-items/seed?month={current_ym}")
    assert r_seed.status_code == 200
    d_seed = r_seed.json()
    assert current_ym in d_seed["seeded_months"]
    assert d_seed["months"] == [current_ym]

    r_after = client.get(f"/api/pending-items?month={current_ym}")
    assert r_after.status_code == 200
    d_after = r_after.json()
    assert d_after["needs_seed"] is False
    assert any(it["name"] == "Arriendo Depto" for it in d_after["items"])

    # Idempotente y respeta ítems borrados por el usuario
    item_id = next(it["id"] for it in d_after["items"] if it["name"] == "Arriendo Depto")
    assert client.delete(f"/api/pending-items/{item_id}").status_code == 200

    r_seed2 = client.post(f"/api/pending-items/seed?month={current_ym}")
    assert r_seed2.status_code == 200
    assert r_seed2.json()["seeded_months"] == []

    r_after2 = client.get(f"/api/pending-items?month={current_ym}")
    assert r_after2.status_code == 200
    assert r_after2.json()["needs_seed"] is False
    assert not any(it["name"] == "Arriendo Depto" for it in r_after2.json()["items"])

    # Seed sin parámetro month siembra [current_ym, next_ym]
    r_seed_all = client.post("/api/pending-items/seed")
    assert r_seed_all.status_code == 200
    assert r_seed_all.json()["months"] == [current_ym, next_ym]
    assert next_ym in r_seed_all.json()["seeded_months"]


def test_pending_item_move_to_next_month(client: TestClient):
    current_ym = datetime.now().strftime("%Y-%m")
    next_ym = add_months(current_ym, 1)

    created = client.post(
        "/api/pending-items",
        json={
            "month": current_ym,
            "name": "Reembolso Juan",
            "amount": 25000,
            "direction": "receivable",
        },
    )
    assert created.status_code == 200
    item_id = created.json()["id"]

    # Formato de mes inválido debe ser rechazado
    bad = client.patch(f"/api/pending-items/{item_id}", json={"month": "2026-13"})
    assert bad.status_code == 422

    # Mover manualmente al mes siguiente (incluso siendo mes futuro)
    moved = client.patch(f"/api/pending-items/{item_id}", json={"month": next_ym})
    assert moved.status_code == 200
    assert moved.json()["month"] == next_ym
    assert moved.json()["origin_month"] == current_ym

    cur_res = client.get(f"/api/pending-items?month={current_ym}").json()
    cur_item = next((it for it in cur_res["items"] if it["id"] == item_id), None)
    assert cur_item is not None
    assert cur_item["is_forwarded"] is True
    assert cur_item["forwarded_to_month"] == next_ym
    assert cur_item["is_open_in_view"] is True
    assert cur_res["receivable_total"] == 25000

    nxt_res = client.get(f"/api/pending-items?month={next_ym}").json()
    moved_item = next((it for it in nxt_res["items"] if it["id"] == item_id), None)
    assert moved_item is not None
    assert moved_item["is_carryover"] is True
    assert moved_item["origin_month"] == current_ym
    assert nxt_res["receivable_total"] == 25000
    assert nxt_res["carryover_receivable_total"] == 25000

    # Mover un mes más adelante debe preservar el mes de origen original
    next2_ym = add_months(current_ym, 2)
    moved2 = client.patch(f"/api/pending-items/{item_id}", json={"month": next2_ym})
    assert moved2.status_code == 200
    assert moved2.json()["origin_month"] == current_ym

    # Volver al mes de origen limpia origin_month
    reverted = client.patch(f"/api/pending-items/{item_id}", json={"month": current_ym})
    assert reverted.status_code == 200
    assert reverted.json()["origin_month"] is None


def test_no_n_plus_one_rules_query_on_categorize_and_upload(client: TestClient, monkeypatch):
    cats = client.get("/api/categories").json()
    trans_cat = next(c for c in cats if c["name"] == "Transporte")
    alim_cat = next(c for c in cats if c["name"] == "Alimentación")

    # Agregar 10 reglas variadas (contains, exact, regex, rango de monto, titular)
    for i in range(8):
        assert client.post(
            "/api/rules",
            json={
                "pattern": f"COMERCIO_{i}",
                "match_type": "contains",
                "titular_filter": "all",
                "tx_type": "gasto",
                "category_id": alim_cat["id"],
                "priority": 10 + i,
            },
        ).status_code == 200
    assert client.post(
        "/api/rules",
        json={
            "pattern": "^UBER\\b",
            "match_type": "regex",
            "titular_filter": "Titular",
            "tx_type": "gasto",
            "category_id": trans_cat["id"],
            "min_amount": 1000,
            "max_amount": 50000,
            "priority": 50,
        },
    ).status_code == 200

    # Insertar 50 transacciones sin categorizar directamente en BD
    with get_conn() as conn:
        for i in range(50):
            desc = "UBER TRIP" if i % 2 == 0 else f"COMERCIO_{i % 8} CENTRO"
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, occurrence_index, account_type, purchase_date, purchase_month,
                    billing_cycle, description_raw, description_clean, titular_adicional,
                    monto, cuotas_pendientes, valor_cuota, tx_type, categorized_by
                ) VALUES (?, 1, 'credit_cmr', '2026-11-10', '2026-11', '2026-11', ?, ?, 'Titular', 5000, 0, 5000, 'gasto', 'uncategorized')
                """,
                (f"nplus1_tx_{i}", desc, desc),
            )

    executed_sql = _attach_sql_tracer(monkeypatch)

    # 1) apply_rules_to_existing debe consultar FROM rules una sola vez
    executed_sql.clear()
    with get_conn() as conn:
        updated = apply_rules_to_existing(conn, only_uncategorized=True)
    assert updated == 50
    rules_queries = [s for s in executed_sql if "FROM RULES" in s.upper()]
    assert len(rules_queries) == 1, f"Expected 1 rules query, got {len(rules_queries)}"

    # 2) POST /api/uploads/pdf con 15 movimientos debe consultar FROM rules 1 vez
    lines = [
        "28 de noviembre de",
        "2026",
        "Detalle de Movimientos",
        "Tarjeta CMR",
        "Número de tarjeta ******0000",
        "Próxima Facturación 29/11/2026",
        "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    ]
    for i in range(15):
        lines.append(f"15/11/2026 COMPRA COMERCIO_{i % 8} SUC {i}* Titular $4500 0 $4500")
    stmt = parse_falabella_lines(lines)

    executed_sql.clear()
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        r_up = client.post("/api/uploads/pdf", files={"file": ("batch.pdf", b"%PDF-1.4", "application/pdf")})
    assert r_up.status_code == 200
    assert r_up.json()["inserted_rows"] == 15
    rules_queries_up = [s for s in executed_sql if "FROM RULES" in s.upper()]
    assert len(rules_queries_up) == 1, f"Expected 1 rules query in upload_pdf, got {len(rules_queries_up)}"

    # 3) POST /api/uploads/pdf/debit con 15 movimientos debe consultar FROM rules 1 vez
    debit_txs = [
        DebitTransaction(
            purchase_date=f"2026-11-{(i % 20) + 1:02d}",
            purchase_month="2026-11",
            billing_cycle="2026-11",
            description_raw=f"COMPRA COMERCIO_{i % 8} DEB {i}",
            description_clean=f"COMERCIO_{i % 8} DEB {i}",
            monto=3200 + i,
            saldo=100000 - i * 3200,
            is_income=False,
            tx_type="gasto",
            occurrence_index=1,
            dedup_key=f"deb_nplus1_{i}",
        )
        for i in range(15)
    ]
    debit_stmt = DebitStatement(
        statement_date="2026-11-28",
        billing_cycle="2026-11",
        account_number="123456",
        saldo_disponible=100000,
        transactions=debit_txs,
    )

    executed_sql.clear()
    with patch("app.routers.uploads.parse_falabella_debit_pdf", return_value=debit_stmt):
        r_deb = client.post("/api/uploads/pdf/debit", files={"file": ("deb.pdf", b"%PDF-1.4", "application/pdf")})
    assert r_deb.status_code == 200
    assert r_deb.json()["inserted_rows"] == 15
    rules_queries_deb = [s for s in executed_sql if "FROM RULES" in s.upper()]
    assert len(rules_queries_deb) == 1, f"Expected 1 rules query in upload_debit_pdf, got {len(rules_queries_deb)}"


def test_transactions_pagination_and_summary(client: TestClient):
    cats = client.get("/api/categories").json()
    salud_cat = next(c for c in cats if c["name"] == "Salud")
    alim_cat = next(c for c in cats if c["name"] == "Alimentación")

    # Asegurar presupuestos > 0 para Salud y 0 para Alimentación
    assert client.patch(f"/api/categories/{salud_cat['id']}", json={"monthly_budget": 100000}).status_code == 200
    assert client.patch(f"/api/categories/{alim_cat['id']}", json={"monthly_budget": 0}).status_code == 200

    # Insertar 18 movimientos (10 en presupuesto Salud, 8 fuera de presupuesto Alimentación, 1 ignorado)
    for i in range(18):
        in_budget = i < 10
        resp = client.post(
            "/api/transactions/manual",
            json={
                "purchase_date": f"2026-11-{(i % 28) + 1:02d}",
                "description": f"TX PAG {i:02d}",
                "monto": 1000 * (i + 1),
                "account_type": "debit_checking",
                "tx_type": "gasto",
                "category_id": salud_cat["id"] if in_budget else alim_cat["id"],
            },
        )
        assert resp.status_code == 200
        if i == 0:
            tx_id = resp.json()["id"]
            assert client.patch(f"/api/transactions/{tx_id}", json={"exclude_from_summary": True}).status_code == 200

    # Paginación básica
    p1 = client.get("/api/transactions?month=2026-11&limit=5&offset=0").json()
    p2 = client.get("/api/transactions?month=2026-11&limit=5&offset=5").json()
    p3 = client.get("/api/transactions?month=2026-11&limit=5&offset=15").json()

    assert p1["total"] == 18
    assert p1["limit"] == 5
    assert p1["offset"] == 0
    assert p1["has_more"] is True
    assert len(p1["items"]) == 5

    assert p2["total"] == 18
    assert p2["has_more"] is True
    assert len(p2["items"]) == 5

    assert p3["total"] == 18
    assert p3["has_more"] is False
    assert len(p3["items"]) == 3

    # Sin duplicados ni omisiones across pages
    p4 = client.get("/api/transactions?month=2026-11&limit=5&offset=10").json()
    all_items = p1["items"] + p2["items"] + p4["items"] + p3["items"]
    assert len(all_items) == 18
    assert len({it["id"] for it in all_items}) == 18

    # Summary refleja el total filtrado (no solo la página)
    expected_own = sum(1000 * (i + 1) for i in range(1, 18))  # excluye i=0 ignorado
    expected_in_budget = sum(1000 * (i + 1) for i in range(1, 10))
    assert p1["summary"]["own_spent"] == expected_own
    assert p1["summary"]["in_budget_total"] == expected_in_budget
    assert p1["summary"]["ignored_count"] == 1

    # Validación de límites
    assert client.get("/api/transactions?limit=0").status_code == 422
    assert client.get("/api/transactions?limit=501").status_code == 422
    assert client.get("/api/transactions?offset=-1").status_code == 422

    # Paginación con budget_scope=in_budget
    in_b = client.get("/api/transactions?month=2026-11&budget_scope=in_budget&limit=4&offset=0").json()
    assert in_b["total"] == 9
    assert in_b["has_more"] is True
    assert len(in_b["items"]) == 4
    assert all(it["in_budget"] is True for it in in_b["items"])
    assert in_b["summary"]["in_budget_total"] == expected_in_budget

    # Paginación con budget_scope=out_budget + search
    out_b = client.get("/api/transactions?month=2026-11&budget_scope=out_budget&search=TX%20PAG&limit=5&offset=5").json()
    assert out_b["total"] == 9
    assert out_b["has_more"] is False
    assert len(out_b["items"]) == 4
    assert all(it["in_budget"] is False for it in out_b["items"])
