from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn
from app.pdf_parser import parse_falabella_lines


SAMPLE_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******0000",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "27/11/2026 COMPRA UBER* Titular $10.000 0 $10.000",
    "26/11/2026 COMPRA JUMBO COSTANERA* Titular $30.000 0 $30.000",
    "25/11/2026 COMPRA FALABELLA.COM Titular $100.000 4 $25.000",
]


def _create_v10_db(db_file: Path) -> None:
    """Create a v10 SQLite database without parent_tx_id column."""
    with get_conn(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                color TEXT NOT NULL DEFAULT '#64748b',
                monthly_budget INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE subcategories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                UNIQUE(category_id, name)
            );
            CREATE TABLE rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern TEXT NOT NULL,
                match_type TEXT NOT NULL DEFAULT 'contains',
                titular_filter TEXT NOT NULL DEFAULT 'all',
                tx_type TEXT NOT NULL DEFAULT 'gasto',
                category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
                subcategory_id INTEGER REFERENCES subcategories(id) ON DELETE SET NULL,
                third_party_name TEXT,
                min_amount INTEGER,
                max_amount INTEGER,
                priority INTEGER NOT NULL DEFAULT 10,
                exclude_from_summary INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE credit_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                bank TEXT NOT NULL DEFAULT 'Falabella',
                last4 TEXT,
                credit_limit INTEGER NOT NULL DEFAULT 0,
                billing_day INTEGER,
                due_day INTEGER,
                color TEXT NOT NULL DEFAULT '#ef4444',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                account_type TEXT NOT NULL DEFAULT 'credit_cmr',
                credit_card_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL,
                statement_date TEXT,
                next_billing_date TEXT,
                billing_cycle TEXT,
                card_last4 TEXT,
                account_number TEXT,
                saldo_disponible INTEGER,
                total_rows INTEGER NOT NULL DEFAULT 0,
                inserted_rows INTEGER NOT NULL DEFAULT 0,
                updated_rows INTEGER NOT NULL DEFAULT 0,
                skipped_rows INTEGER NOT NULL DEFAULT 0,
                storage_key TEXT,
                storage_bucket TEXT,
                file_size_bytes INTEGER,
                file_sha256 TEXT,
                content_type TEXT,
                uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dedup_key TEXT NOT NULL UNIQUE,
                occurrence_index INTEGER NOT NULL DEFAULT 1,
                account_type TEXT NOT NULL DEFAULT 'credit_cmr',
                purchase_date TEXT NOT NULL,
                purchase_month TEXT NOT NULL,
                billing_cycle TEXT NOT NULL,
                description_raw TEXT NOT NULL,
                description_clean TEXT NOT NULL,
                titular_adicional TEXT NOT NULL DEFAULT 'Titular',
                monto INTEGER NOT NULL,
                saldo INTEGER,
                is_income INTEGER NOT NULL DEFAULT 0,
                cuotas_pendientes INTEGER NOT NULL DEFAULT 0,
                valor_cuota INTEGER NOT NULL,
                tx_type TEXT NOT NULL DEFAULT 'gasto',
                category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
                subcategory_id INTEGER REFERENCES subcategories(id) ON DELETE SET NULL,
                third_party_name TEXT,
                notes TEXT,
                exclude_from_summary INTEGER NOT NULL DEFAULT 0,
                categorized_by TEXT NOT NULL DEFAULT 'uncategorized',
                rule_id INTEGER REFERENCES rules(id) ON DELETE SET NULL,
                upload_id INTEGER REFERENCES uploads(id) ON DELETE SET NULL,
                credit_card_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE fixed_expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                entry_type TEXT NOT NULL DEFAULT 'expense',
                is_active INTEGER NOT NULL DEFAULT 1,
                active_months TEXT,
                notes TEXT
            );
            CREATE TABLE pending_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                direction TEXT NOT NULL DEFAULT 'payable',
                is_done INTEGER NOT NULL DEFAULT 0,
                settled_month TEXT,
                notes TEXT
            );
            CREATE TABLE projection_partner_incomes (month TEXT PRIMARY KEY, amount INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE monthly_category_budgets (
                month TEXT NOT NULL,
                category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
                budget INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (month, category_id)
            );
            INSERT INTO transactions (
                dedup_key, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, valor_cuota
            ) VALUES (
                'legacy-v10-1', '2026-11-10', '2026-11', '2026-11',
                'COMPRA LEGACY', 'Compra Legacy', 12000, 12000
            );
            PRAGMA user_version = 10;
            """
        )


@pytest.fixture()
def client_and_db(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_bulk_split.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app) as client:
        yield client, db_file


def _seed_manual_tx(client: TestClient, desc: str, monto: int, date: str = "2026-11-15", **kwargs) -> dict:
    payload = {
        "purchase_date": date,
        "description": desc,
        "account_type": kwargs.get("account_type", "credit_cmr"),
        "monto": monto,
        "cuotas_pendientes": kwargs.get("cuotas_pendientes", 0),
        "valor_cuota": kwargs.get("valor_cuota", monto),
        "tx_type": kwargs.get("tx_type", "gasto"),
        "billing_cycle": kwargs.get("billing_cycle", "2026-11"),
    }
    if "category_id" in kwargs:
        payload["category_id"] = kwargs["category_id"]
    if "subcategory_id" in kwargs:
        payload["subcategory_id"] = kwargs["subcategory_id"]
    res = client.post("/api/transactions/manual", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def test_migration_v10_to_v11_adds_parent_tx_id_and_preserves_legacy(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "v10.db"
    _create_v10_db(db_file)
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))

    from app.main import app

    with TestClient(app) as client:
        with get_conn(db_file) as conn:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            assert ver >= 11
            cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
            assert "parent_tx_id" in cols
            idxs = {r[1] for r in conn.execute("PRAGMA index_list(transactions)").fetchall()}
            assert "idx_tx_parent" in idxs

        txs = client.get("/api/transactions").json()["items"]
        assert len(txs) == 1
        assert txs[0]["description_clean"] == "Compra Legacy"
        assert txs[0]["parent_tx_id"] is None


def test_bulk_edit_updates_category_type_cycle_and_exclude(client_and_db):
    client, _ = client_and_db
    cats = client.get("/api/categories").json()
    cat_a = cats[0]
    cat_b = cats[1]
    sub_a = client.post(f"/api/categories/{cat_a['id']}/subcategories", json={"name": "SubBulkA"}).json()

    tx1 = _seed_manual_tx(client, "COMPRA 1", 5000)
    tx2 = _seed_manual_tx(client, "COMPRA 2", 7000)
    tx3 = _seed_manual_tx(client, "COMPRA 3", 9000)

    # 1. Bulk category + subcategory
    r1 = client.patch(
        "/api/transactions/bulk",
        json={"ids": [tx1["id"], tx2["id"]], "category_id": cat_a["id"], "subcategory_id": sub_a["id"]},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["updated_count"] == 2

    rows = {r["id"]: r for r in client.get("/api/transactions").json()["items"]}
    for tid in (tx1["id"], tx2["id"]):
        assert rows[tid]["category_id"] == cat_a["id"]
        assert rows[tid]["subcategory_id"] == sub_a["id"]
        assert rows[tid]["categorized_by"] == "manual"
    assert rows[tx3["id"]]["category_id"] is None

    # 2. Changing category without subcategory clears inconsistent subcategory
    r2 = client.patch(
        "/api/transactions/bulk",
        json={"ids": [tx1["id"]], "category_id": cat_b["id"]},
    )
    assert r2.status_code == 200
    rows = {r["id"]: r for r in client.get("/api/transactions").json()["items"]}
    assert rows[tx1["id"]]["category_id"] == cat_b["id"]
    assert rows[tx1["id"]]["subcategory_id"] is None

    # 3. Bulk tx_type = terceros clears category/subcategory and sets third_party_name
    r3 = client.patch(
        "/api/transactions/bulk",
        json={"ids": [tx1["id"], tx2["id"]], "tx_type": "terceros", "third_party_name": "Mamá"},
    )
    assert r3.status_code == 200
    rows = {r["id"]: r for r in client.get("/api/transactions").json()["items"]}
    for tid in (tx1["id"], tx2["id"]):
        assert rows[tid]["tx_type"] == "terceros"
        assert rows[tid]["category_id"] is None
        assert rows[tid]["subcategory_id"] is None
        assert rows[tid]["third_party_name"] == "Mamá"

    # 4. Bulk billing_cycle and exclude_from_summary
    r4 = client.patch(
        "/api/transactions/bulk",
        json={"ids": [tx2["id"], tx3["id"]], "billing_cycle": "2026-12", "exclude_from_summary": True},
    )
    assert r4.status_code == 200
    rows = {r["id"]: r for r in client.get("/api/transactions").json()["items"]}
    assert rows[tx2["id"]]["billing_cycle"] == "2026-12"
    assert rows[tx3["id"]]["billing_cycle"] == "2026-12"
    assert bool(rows[tx2["id"]]["exclude_from_summary"]) is True
    assert bool(rows[tx3["id"]]["exclude_from_summary"]) is True

    # 5. Empty ids -> 422
    r_empty = client.patch("/api/transactions/bulk", json={"ids": [], "exclude_from_summary": True})
    assert r_empty.status_code == 422


def test_bulk_delete_removes_transactions_and_updates_summary(client_and_db):
    client, _ = client_and_db
    tx1 = _seed_manual_tx(client, "COMPRA DEL 1", 10000)
    tx2 = _seed_manual_tx(client, "COMPRA DEL 2", 20000)
    tx3 = _seed_manual_tx(client, "COMPRA KEEP", 5000)

    res = client.post("/api/transactions/bulk-delete", json={"ids": [tx1["id"], tx2["id"]]})
    assert res.status_code == 200, res.text
    assert res.json()["deleted_count"] == 2

    remaining = client.get("/api/transactions").json()["items"]
    assert [r["id"] for r in remaining] == [tx3["id"]]

    summary = client.get("/api/analytics/summary?month=2026-11").json()
    assert summary["kpis"]["own_spent"] == 5000


def test_split_transaction_debit_and_credit_with_cuotas_no_double_counting(client_and_db):
    client, db_file = client_and_db
    cats = client.get("/api/categories").json()
    cat1, cat2 = cats[0], cats[1]

    # Debit transaction with saldo
    with get_conn(db_file) as conn:
        parent_id = conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, occurrence_index, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, saldo, is_income,
                cuotas_pendientes, valor_cuota, tx_type, categorized_by
            ) VALUES (?, 1, 'debit_checking', '2026-11-15', '2026-11', '2026-11',
                      'COMPRA JUMBO SUPERMERCADO', 'Compra Jumbo Supermercado', 'Titular',
                      30000, 150000, 0, 0, 30000, 'gasto', 'uncategorized')
            """,
            ("debit-split-test-1",),
        ).lastrowid

    split_res = client.post(
        f"/api/transactions/{parent_id}/split",
        json={
            "parts": [
                {"amount": 20000, "description": "Supermercado casa", "tx_type": "gasto", "category_id": cat1["id"]},
                {"amount": 10000, "description": "Asado amigos", "tx_type": "terceros", "third_party_name": "Amigos"},
            ]
        },
    )
    assert split_res.status_code == 200, split_res.text
    data = split_res.json()
    assert data["parent"]["id"] == parent_id
    assert bool(data["parent"]["exclude_from_summary"]) is True
    assert data["parent"]["categorized_by"] == "split_parent"
    assert len(data["children"]) == 2
    assert sum(c["valor_cuota"] for c in data["children"]) == 30000
    assert all(c["saldo"] is None for c in data["children"])
    assert all(c["parent_tx_id"] == parent_id for c in data["children"])
    assert all(c["split_group_count"] == 2 for c in data["children"])

    # Default listing hides split_parent and shows 2 children
    listed = client.get("/api/transactions?month=2026-11").json()["items"]
    assert len(listed) == 2
    assert {r["description_clean"] for r in listed} == {"Supermercado casa", "Asado amigos"}

    # Analytics summary counts only gasto child (20000) and terceros child (10000), NOT parent (30000)
    summary = client.get("/api/analytics/summary?month=2026-11").json()
    assert summary["kpis"]["own_spent"] == 20000
    assert summary["kpis"]["third_party_total"] == 10000

    # Bulk edit trying to un-ignore split_parent must NOT un-ignore it
    r_bulk = client.patch(
        "/api/transactions/bulk",
        json={"ids": [parent_id], "exclude_from_summary": False},
    )
    assert r_bulk.status_code == 200
    with get_conn(db_file) as conn:
        p_row = conn.execute("SELECT exclude_from_summary, categorized_by FROM transactions WHERE id = ?", (parent_id,)).fetchone()
        assert bool(p_row["exclude_from_summary"]) is True
        assert p_row["categorized_by"] == "split_parent"

    # Applying rules must NOT touch split_parent
    client.post(
        "/api/rules",
        json={
            "pattern": "JUMBO",
            "match_type": "contains",
            "tx_type": "gasto",
            "category_id": cat2["id"],
            "apply_now": True,
        },
    )
    client.post("/api/rules/apply?only_uncategorized=false")
    with get_conn(db_file) as conn:
        p_row = conn.execute("SELECT exclude_from_summary, categorized_by FROM transactions WHERE id = ?", (parent_id,)).fetchone()
        assert bool(p_row["exclude_from_summary"]) is True
        assert p_row["categorized_by"] == "split_parent"


def test_split_with_cuotas_distributes_monto_and_preserves_dedup_on_reupload(client_and_db):
    client, _ = client_and_db
    cats = client.get("/api/categories").json()
    stmt = parse_falabella_lines(SAMPLE_LINES)

    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        up1 = client.post("/api/uploads/pdf", files={"file": ("cmr1.pdf", b"%PDF-1.4", "application/pdf")})
    assert up1.status_code == 200, up1.text
    assert up1.json()["inserted_rows"] == 3

    txs = client.get("/api/transactions").json()["items"]
    falabella = next(t for t in txs if "FALABELLA" in t["description_clean"].upper())
    assert falabella["valor_cuota"] == 25000
    assert falabella["monto"] == 100000
    assert falabella["cuotas_pendientes"] == 4

    # Split Falabella (valor_cuota 25000, monto 100000) into 3 parts
    sp = client.post(
        f"/api/transactions/{falabella['id']}/split",
        json={
            "parts": [
                {"amount": 10000, "description": "Ropa", "tx_type": "gasto", "category_id": cats[0]["id"]},
                {"amount": 10000, "description": "Hogar", "tx_type": "gasto", "category_id": cats[1]["id"]},
                {"amount": 5000, "description": "Regalo", "tx_type": "gasto", "category_id": cats[0]["id"]},
            ]
        },
    )
    assert sp.status_code == 200, sp.text
    children = sp.json()["children"]
    assert sum(c["valor_cuota"] for c in children) == 25000
    assert sum(c["monto"] for c in children) == 100000
    assert all(c["cuotas_pendientes"] == 4 for c in children)

    # Re-upload same PDF: parent dedup_key is still present -> skipped_rows == 3, no duplicate!
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        up2 = client.post("/api/uploads/pdf", files={"file": ("cmr2.pdf", b"%PDF-1.4", "application/pdf")})
    assert up2.status_code == 200, up2.text
    assert up2.json()["inserted_rows"] == 0
    assert up2.json()["skipped_rows"] == len(stmt.transactions)


def test_split_edit_get_unsplit_and_validations(client_and_db):
    client, _ = client_and_db
    cats = client.get("/api/categories").json()
    tx = _seed_manual_tx(client, "COMPRA GRANDE", 15000)

    # Error: sum mismatch -> 400
    r_bad_sum = client.post(
        f"/api/transactions/{tx['id']}/split",
        json={"parts": [{"amount": 10000, "description": "A"}, {"amount": 4000, "description": "B"}]},
    )
    assert r_bad_sum.status_code == 400

    # Error: < 2 parts -> 422
    r_one = client.post(
        f"/api/transactions/{tx['id']}/split",
        json={"parts": [{"amount": 15000, "description": "A"}]},
    )
    assert r_one.status_code == 422

    # Error: amount <= 0 -> 422
    r_zero = client.post(
        f"/api/transactions/{tx['id']}/split",
        json={"parts": [{"amount": 15000, "description": "A"}, {"amount": 0, "description": "B"}]},
    )
    assert r_zero.status_code == 422

    # Valid split
    r_ok = client.post(
        f"/api/transactions/{tx['id']}/split",
        json={
            "parts": [
                {"amount": 10000, "description": "Parte 1", "category_id": cats[0]["id"]},
                {"amount": 5000, "description": "Parte 2", "category_id": cats[1]["id"]},
            ]
        },
    )
    assert r_ok.status_code == 200
    child_id = r_ok.json()["children"][0]["id"]

    # Error: cannot split a child -> 400
    r_split_child = client.post(
        f"/api/transactions/{child_id}/split",
        json={"parts": [{"amount": 5000, "description": "X"}, {"amount": 5000, "description": "Y"}]},
    )
    assert r_split_child.status_code == 400

    # GET split info using child_id
    r_get = client.get(f"/api/transactions/{child_id}/split")
    assert r_get.status_code == 200
    assert r_get.json()["parent"]["id"] == tx["id"]
    assert len(r_get.json()["children"]) == 2

    # Re-split parent (edit split) -> replaces children atomically
    r_edit = client.post(
        f"/api/transactions/{tx['id']}/split",
        json={
            "parts": [
                {"amount": 5000, "description": "Nueva 1"},
                {"amount": 5000, "description": "Nueva 2"},
                {"amount": 5000, "description": "Nueva 3"},
            ]
        },
    )
    assert r_edit.status_code == 200
    assert len(r_edit.json()["children"]) == 3

    # Export CSV excludes split_parent and includes 3 children
    csv_res = client.get("/api/export/transactions.csv")
    assert csv_res.status_code == 200
    csv_text = csv_res.text
    assert "Nueva 1" in csv_text
    assert "Nueva 2" in csv_text
    assert "Nueva 3" in csv_text
    assert "Compra Grande" not in csv_text

    # Unsplit via child id restores parent
    new_child_id = r_edit.json()["children"][0]["id"]
    r_del = client.delete(f"/api/transactions/{new_child_id}/split")
    assert r_del.status_code == 200
    assert r_del.json()["restored_tx_id"] == tx["id"]

    listed = client.get("/api/transactions").json()["items"]
    assert len(listed) == 1
    assert listed[0]["id"] == tx["id"]
    assert bool(listed[0]["exclude_from_summary"]) is False
