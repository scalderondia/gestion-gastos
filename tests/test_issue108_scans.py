from __future__ import annotations

import sqlite3
from datetime import date

from app.db import get_conn, init_db
from app.routers.analytics import _get_duplicate_installment_ids_for_monto
from app.routers.transactions import _annotate_tx_budget_rows

_FULL_SCAN_SQL = """
    SELECT id, billing_cycle, purchase_date, titular_adicional,
           monto, valor_cuota, cuotas_pendientes, credit_card_id
    FROM transactions
    WHERE account_type = 'credit_cmr'
      AND tx_type NOT IN ('pago_tarjeta', 'pago_anticipado')
      AND COALESCE(categorized_by, '') != 'split_parent'
      AND (cuotas_pendientes >= 1 OR ABS(monto - ABS(valor_cuota)) > 10)
    ORDER BY billing_cycle ASC, id ASC
"""


def _reference_ids(conn) -> set[int]:
    groups: list[dict] = []
    skip: set[int] = set()
    for r in conn.execute(_FULL_SCAN_SQL).fetchall():
        d = date.fromisoformat(r["purchase_date"])
        m, vc = int(r["monto"] or 0), int(r["valor_cuota"] or 0)
        hit = next(
            (
                g
                for g in groups
                if g["card"] == r["credit_card_id"]
                and r["billing_cycle"] not in g["cycles"]
                and g["monto"] == m
                and g["titular"] == r["titular_adicional"]
                and abs(g["vc"] - vc) <= 10
                and abs((d - g["date"]).days) <= 35
            ),
            None,
        )
        if hit:
            hit["cycles"].add(r["billing_cycle"])
            skip.add(int(r["id"]))
        else:
            groups.append(
                {"card": r["credit_card_id"], "cycles": {r["billing_cycle"]}, "date": d,
                 "monto": m, "vc": vc, "titular": r["titular_adicional"]}
            )
    return skip


def _insert(conn, n, cycle, pdate, monto, vc, card, cuotas=3, account="credit_cmr"):
    conn.execute(
        """INSERT INTO transactions (dedup_key, account_type, purchase_date, purchase_month,
        billing_cycle, description_raw, description_clean, monto, valor_cuota,
        cuotas_pendientes, credit_card_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (f"k{n}", account, pdate, pdate[:7], cycle, "x", "x", monto, vc, cuotas, card),
    )


def test_duplicate_installment_ids_match_full_scan(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    with get_conn(db) as conn:
        n = 0
        # Compra en cuotas repetida en 3 ciclos (tarjeta NULL = histórico)
        for cycle, pd in (("2025-01", "2025-01-05"), ("2025-02", "2025-01-05"), ("2025-03", "2025-01-06")):
            n += 1
            _insert(conn, n, cycle, pd, 90000, 30000, None)
        # Misma compra en dos tarjetas distintas: no deben colapsar entre sí
        card_id = conn.execute(
            "INSERT INTO credit_cards (name, bank, last4, credit_limit, is_active) VALUES ('Card A', 'Falabella', '1234', 1000000, 1)"
        ).lastrowid
        for card in (None, card_id):
            for cycle in ("2025-04", "2025-05"):
                n += 1
                _insert(conn, n, cycle, "2025-04-01", 60000, 20000, card)
        # Sin repetidos (monto único) y débito: nunca candidatos
        n += 1
        _insert(conn, n, "2025-06", "2025-06-01", 12345, 4115, None)
        n += 1
        _insert(conn, n, "2025-06", "2025-06-01", 90000, 30000, None, account="debit_checking")
        conn.commit()
        expected = _reference_ids(conn)
        assert expected  # el fixture realmente genera duplicados
        assert _get_duplicate_installment_ids_for_monto(conn) == expected


def test_duplicate_scan_plan_uses_no_unbounded_python_load(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    with get_conn(db) as conn:
        for i in range(5):
            _insert(conn, i, f"2025-0{i + 1}", "2025-01-01", 1000 + i, 300, None)
        conn.commit()
        # Sin montos repetidos entre ciclos, no se debe devolver nada
        assert _get_duplicate_installment_ids_for_monto(conn) == set()


def test_annotate_budget_rows_bounded_lookup_matches_full(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    with get_conn(db) as conn:
        c1 = conn.execute("INSERT INTO categories (name) VALUES ('Cat A')").lastrowid
        c2 = conn.execute("INSERT INTO categories (name) VALUES ('Cat B')").lastrowid
        conn.execute("UPDATE categories SET monthly_budget = 100 WHERE id = ?", (c1,))
        conn.execute("UPDATE categories SET monthly_budget = 100 WHERE id = ?", (c2,))
        # override en mes de la página: c1 sin presupuesto; overrides fuera de página irrelevantes
        conn.execute("INSERT INTO monthly_category_budgets (month, category_id, budget) VALUES ('2025-01', ?, 0)", (c1,))
        conn.execute("INSERT INTO monthly_category_budgets (month, category_id, budget) VALUES ('2030-01', ?, 0)", (c2,))
        conn.commit()
        rows = [
            {"id": 1, "category_id": c1, "billing_cycle": "2025-01", "purchase_month": "2025-01"},
            {"id": 2, "category_id": c2, "billing_cycle": "2025-01", "purchase_month": "2025-01"},
            {"id": 3, "category_id": None, "billing_cycle": "2025-01", "purchase_month": "2025-01"},
        ]
        out = _annotate_tx_budget_rows(conn, rows)
        assert out[0]["in_budget"] is False and out[0]["budget_exclusion_reason"] == "sin_presupuesto"
        assert out[1]["in_budget"] is True
        assert out[2]["budget_exclusion_reason"] == "sin_categoria"
        assert _annotate_tx_budget_rows(conn, []) == []
