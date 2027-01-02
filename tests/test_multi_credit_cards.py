from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.migrations import migrate
from app.pdf_parser import parse_falabella_lines


CARD_A_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******1111",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "27/11/2026 COMPRA UBER* Titular $5.000 0 $5.000",
    "26/11/2026 COMPRA JUMBO* Titular $15.000 0 $15.000",
]

CARD_B_LINES = [
    "28 de noviembre de",
    "2026",
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Número de tarjeta ******2222",
    "Próxima Facturación 29/11/2026",
    "Próximo Vencimiento 15/12/2026",
    "Listado de movimientos no facturados",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "25/11/2026 COMPRA STARBUCKS* Titular $4.500 0 $4.500",
]


def _create_v5_db(db_file: Path) -> None:
    """Create a v5 database without credit_cards table or credit_card_id columns."""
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
            CREATE TABLE uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                account_type TEXT NOT NULL DEFAULT 'credit_cmr',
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
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            INSERT INTO app_settings (key, value) VALUES ('cmr_credit_limit', '3500000');
            INSERT INTO uploads (id, filename, account_type, billing_cycle, card_last4, total_rows, inserted_rows)
            VALUES (1, 'cmr_nov.pdf', 'credit_cmr', '2026-11', '9876', 1, 1);
            INSERT INTO uploads (id, filename, account_type, billing_cycle, account_number, total_rows, inserted_rows)
            VALUES (2, 'debit_nov.pdf', 'debit_checking', '2026-11', '10000000001', 1, 1);
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, valor_cuota, upload_id
            ) VALUES (
                'k_credit_1', 'credit_cmr', '2026-11-20', '2026-11', '2026-11',
                'COMPRA LIDER', 'LIDER', 25000, 25000, 1
            );
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, monto, valor_cuota, upload_id
            ) VALUES (
                'k_debit_1', 'debit_checking', '2026-11-20', '2026-11', '2026-11',
                'PAGO SERVIPAG', 'PAGO SERVIPAG', 12000, 12000, 2
            );
            PRAGMA user_version = 5;
            """
        )


# ---------------------------------------------------------------------------
# 1. Schema & Migration v5 -> v6 Unit Tests
# ---------------------------------------------------------------------------


def test_init_db_includes_credit_cards_schema(tmp_path: Path):
    db_file = tmp_path / "fresh.db"
    init_db(db_file)

    with get_conn(db_file) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "credit_cards" in tables

        tx_cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        up_cols = {r[1] for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
        assert "credit_card_id" in tx_cols
        assert "credit_card_id" in up_cols


def test_migration_v5_to_v6_creates_table_seeds_default_and_backfills(tmp_path: Path):
    db_file = tmp_path / "v5_upgrade.db"
    _create_v5_db(db_file)

    migrate(db_file)

    with get_conn(db_file) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version >= 6

        cards = conn.execute("SELECT * FROM credit_cards").fetchall()
        assert len(cards) >= 1
        default_card = dict(cards[0])
        assert default_card["credit_limit"] == 3500000

        credit_up = conn.execute("SELECT credit_card_id FROM uploads WHERE id = 1").fetchone()
        debit_up = conn.execute("SELECT credit_card_id FROM uploads WHERE id = 2").fetchone()
        assert credit_up["credit_card_id"] == default_card["id"]
        assert debit_up["credit_card_id"] is None

        credit_tx = conn.execute(
            "SELECT credit_card_id FROM transactions WHERE dedup_key = 'k_credit_1'"
        ).fetchone()
        debit_tx = conn.execute(
            "SELECT credit_card_id FROM transactions WHERE dedup_key = 'k_debit_1'"
        ).fetchone()
        assert credit_tx["credit_card_id"] == default_card["id"]
        assert debit_tx["credit_card_id"] is None

    # Idempotency: running migrate again should not duplicate the seeded card
    migrate(db_file)
    with get_conn(db_file) as conn:
        cards_after = conn.execute("SELECT * FROM credit_cards").fetchall()
        assert len(cards_after) == len(cards)


# ---------------------------------------------------------------------------
# 2. Credit Cards CRUD API Tests
# ---------------------------------------------------------------------------


def test_credit_cards_crud_lifecycle(client: TestClient):
    # List initial cards (should include seeded default card)
    res_list = client.get("/api/credit-cards")
    assert res_list.status_code == 200
    initial_cards = res_list.json()
    assert isinstance(initial_cards, list)
    assert len(initial_cards) >= 1

    # Create a new credit card
    payload = {
        "name": "Visa Santander",
        "bank": "Santander",
        "last4": "4321",
        "credit_limit": 2000000,
        "billing_day": 25,
        "due_day": 10,
        "color": "#ef4444",
    }
    res_create = client.post("/api/credit-cards", json=payload)
    assert res_create.status_code in (200, 201)
    created = res_create.json()
    assert created["name"] == "Visa Santander"
    assert created["bank"] == "Santander"
    assert created["last4"] == "4321"
    assert created["credit_limit"] == 2000000
    assert "id" in created
    card_id = created["id"]

    # Update the credit card
    res_patch = client.patch(
        f"/api/credit-cards/{card_id}",
        json={"name": "Visa Platinum", "credit_limit": 2500000},
    )
    assert res_patch.status_code == 200
    updated = res_patch.json()
    assert updated["name"] == "Visa Platinum"
    assert updated["credit_limit"] == 2500000

    # Verify in list
    all_cards = client.get("/api/credit-cards").json()
    assert any(c["id"] == card_id and c["name"] == "Visa Platinum" for c in all_cards)

    # Delete the unused card
    res_del = client.delete(f"/api/credit-cards/{card_id}")
    assert res_del.status_code == 200

    # Confirm removal
    after_del = client.get("/api/credit-cards").json()
    assert all(c["id"] != card_id for c in after_del)


def test_credit_cards_validation_and_not_found(client: TestClient):
    # Invalid last4 (not 4 digits)
    bad_res = client.post(
        "/api/credit-cards",
        json={"name": "Bad Card", "last4": "12", "credit_limit": 100000},
    )
    assert bad_res.status_code == 422

    # Non-existent card PATCH & DELETE
    assert client.patch("/api/credit-cards/99999", json={"name": "Ghost"}).status_code == 404
    assert client.delete("/api/credit-cards/99999").status_code == 404


# ---------------------------------------------------------------------------
# 3. Card Linkage on Uploads, Transactions, and Analytics
# ---------------------------------------------------------------------------


def test_pdf_upload_explicit_and_auto_matched_credit_card_linkage(client: TestClient):
    card_a = client.post(
        "/api/credit-cards",
        json={"name": "CMR Titular", "bank": "Falabella", "last4": "1111", "credit_limit": 3000000},
    ).json()
    card_b = client.post(
        "/api/credit-cards",
        json={"name": "CMR Adicional / Segunda", "bank": "Falabella", "last4": "2222", "credit_limit": 1500000},
    ).json()

    stmt_a = parse_falabella_lines(CARD_A_LINES)
    stmt_b = parse_falabella_lines(CARD_B_LINES)

    # Explicit credit_card_id on upload
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_a):
        r_a = client.post(
            "/api/uploads/pdf",
            data={"credit_card_id": str(card_a["id"])},
            files={"file": ("card_a.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert r_a.status_code == 200
    assert r_a.json()["inserted_rows"] == 2

    # Auto-match by card_last4 ("2222") when credit_card_id is omitted
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_b):
        r_b = client.post(
            "/api/uploads/pdf",
            files={"file": ("card_b.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert r_b.status_code == 200
    assert r_b.json()["inserted_rows"] == 1

    # Verify uploads table linkage
    uploads = client.get("/api/uploads").json()
    up_a = next(u for u in uploads if u["filename"] == "card_a.pdf")
    up_b = next(u for u in uploads if u["filename"] == "card_b.pdf")
    assert up_a["credit_card_id"] == card_a["id"]
    assert up_b["credit_card_id"] == card_b["id"]

    # Verify transactions filtering by credit_card_id
    txs_a = client.get(f"/api/transactions?month=2026-11&credit_card_id={card_a['id']}").json()["items"]
    txs_b = client.get(f"/api/transactions?month=2026-11&credit_card_id={card_b['id']}").json()["items"]
    assert len(txs_a) == 2
    assert all(t["credit_card_id"] == card_a["id"] for t in txs_a)
    assert len(txs_b) == 1
    assert txs_b[0]["credit_card_id"] == card_b["id"]
    assert "STARBUCKS" in txs_b[0]["description_raw"]

    # Verify analytics summary filtering by credit_card_id
    sum_a = client.get(f"/api/analytics/summary?month=2026-11&credit_card_id={card_a['id']}").json()
    sum_b = client.get(f"/api/analytics/summary?month=2026-11&credit_card_id={card_b['id']}").json()
    assert sum_a["kpis"]["own_spent"] == 20000
    assert sum_b["kpis"]["own_spent"] == 4500


def test_manual_transaction_links_to_credit_card(client: TestClient):
    card = client.post(
        "/api/credit-cards",
        json={"name": "Mastercard Black", "bank": "Banco de Chile", "last4": "7788", "credit_limit": 4000000},
    ).json()

    res = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-11-28",
            "description": "COMPRA FARMACIA AHUMADA",
            "account_type": "credit_cmr",
            "credit_card_id": card["id"],
            "monto": 18500,
        },
    )
    assert res.status_code == 200
    tx = res.json()
    assert tx["credit_card_id"] == card["id"]

    filtered = client.get(f"/api/transactions?month=2026-11&credit_card_id={card['id']}").json()["items"]
    assert len(filtered) == 1
    assert filtered[0]["id"] == tx["id"]


def test_identical_statements_for_different_cards_do_not_collide(client: TestClient):
    card_a = client.post(
        "/api/credit-cards",
        json={"name": "CMR Uno", "bank": "Falabella", "last4": "1111", "credit_limit": 2000000},
    ).json()
    card_b = client.post(
        "/api/credit-cards",
        json={"name": "CMR Dos", "bank": "Falabella", "last4": "2222", "credit_limit": 2000000},
    ).json()

    stmt_a = parse_falabella_lines(CARD_A_LINES)
    stmt_b = parse_falabella_lines(CARD_A_LINES)

    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_a):
        r_a = client.post(
            "/api/uploads/pdf",
            data={"credit_card_id": str(card_a["id"])},
            files={"file": ("stmt_a.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert r_a.status_code == 200
    assert r_a.json()["inserted_rows"] == 2
    assert r_a.json()["skipped_rows"] == 0

    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_b):
        r_b = client.post(
            "/api/uploads/pdf",
            data={"credit_card_id": str(card_b["id"])},
            files={"file": ("stmt_b.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert r_b.status_code == 200
    assert r_b.json()["inserted_rows"] == 2
    assert r_b.json()["skipped_rows"] == 0

    # Re-uploading to the same card still deduplicates
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=parse_falabella_lines(CARD_A_LINES)):
        r_a_dup = client.post(
            "/api/uploads/pdf",
            data={"credit_card_id": str(card_a["id"])},
            files={"file": ("stmt_a_dup.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert r_a_dup.status_code == 200
    assert r_a_dup.json()["inserted_rows"] == 0
    assert r_a_dup.json()["skipped_rows"] == 2

    txs_a = client.get(f"/api/transactions?month=2026-11&credit_card_id={card_a['id']}").json()["items"]
    txs_b = client.get(f"/api/transactions?month=2026-11&credit_card_id={card_b['id']}").json()["items"]
    assert len(txs_a) == 2
    assert len(txs_b) == 2
    assert {t["dedup_key"] for t in txs_a}.isdisjoint({t["dedup_key"] for t in txs_b})


def test_lifespan_upgrades_v5_db_without_credit_card_id_column(tmp_path, monkeypatch):
    """Regression: starting the FastAPI app via lifespan against an existing v5 DB
    (no credit_cards table and no credit_card_id column) must succeed without
    OperationalError, upgrade to v6, and link historical rows to Falabella CMR.
    """
    import sqlite3
    from app.main import app

    db_path = tmp_path / "legacy_v5.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        PRAGMA user_version = 5;
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            color TEXT NOT NULL DEFAULT '#64748b',
            monthly_budget INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE subcategories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            UNIQUE(category_id, name)
        );
        CREATE TABLE rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern TEXT NOT NULL,
            match_type TEXT NOT NULL DEFAULT 'contains',
            titular_filter TEXT NOT NULL DEFAULT 'all',
            tx_type TEXT NOT NULL DEFAULT 'gasto',
            category_id INTEGER,
            subcategory_id INTEGER,
            third_party_name TEXT,
            priority INTEGER NOT NULL DEFAULT 100,
            min_amount INTEGER,
            max_amount INTEGER,
            exclude_from_summary INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            account_type TEXT NOT NULL DEFAULT 'credit_cmr',
            statement_date TEXT,
            next_billing_date TEXT,
            billing_cycle TEXT,
            cupo_total INTEGER,
            cupo_disponible INTEGER,
            saldo_disponible INTEGER,
            account_number TEXT,
            raw_text TEXT,
            row_count INTEGER NOT NULL DEFAULT 0,
            uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_id INTEGER REFERENCES uploads(id) ON DELETE CASCADE,
            dedup_key TEXT NOT NULL UNIQUE,
            occurrence_index INTEGER NOT NULL DEFAULT 1,
            account_type TEXT NOT NULL DEFAULT 'credit_cmr',
            purchase_date TEXT NOT NULL,
            purchase_month TEXT NOT NULL,
            billing_cycle TEXT NOT NULL,
            titular TEXT NOT NULL DEFAULT 'Titular',
            description_raw TEXT NOT NULL,
            description_clean TEXT NOT NULL,
            monto INTEGER NOT NULL,
            cuotas_total INTEGER NOT NULL DEFAULT 1,
            cuota_actual INTEGER NOT NULL DEFAULT 1,
            cuotas_pendientes INTEGER NOT NULL DEFAULT 0,
            valor_cuota INTEGER NOT NULL,
            tx_type TEXT NOT NULL DEFAULT 'gasto',
            category_id INTEGER,
            subcategory_id INTEGER,
            third_party_name TEXT,
            manual_override INTEGER NOT NULL DEFAULT 0,
            is_income INTEGER NOT NULL DEFAULT 0,
            saldo INTEGER,
            exclude_from_summary INTEGER NOT NULL DEFAULT 0,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO uploads (id, filename, account_type, row_count)
        VALUES (1, 'cmr_v5.pdf', 'credit_cmr', 1);
        INSERT INTO transactions (
            id, upload_id, dedup_key, account_type, purchase_date, purchase_month,
            billing_cycle, description_raw, description_clean, monto, valor_cuota
        ) VALUES (
            1, 1, 'v5-legacy-key-1', 'credit_cmr', '2026-10-15', '2026-10',
            '2026-11', 'SUPERMERCADO LIDER', 'SUPERMERCADO LIDER', 25000, 25000
        );
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    with TestClient(app) as c:
        res = c.get("/api/credit-cards")
        assert res.status_code == 200
        cards = res.json()
        assert len(cards) >= 1
        default_card = next(card for card in cards if "Falabella" in card["name"])

    from app.migrations import CURRENT_SCHEMA_VERSION

    check = sqlite3.connect(str(db_path))
    check.row_factory = sqlite3.Row
    assert check.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
    up = check.execute("SELECT credit_card_id FROM uploads WHERE id = 1").fetchone()
    tx = check.execute("SELECT credit_card_id, monto FROM transactions WHERE id = 1").fetchone()
    idx = check.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_tx_credit_card'"
    ).fetchone()
    check.close()

    assert up["credit_card_id"] == default_card["id"]
    assert tx["credit_card_id"] == default_card["id"]
    assert tx["monto"] == 25000
    assert idx is not None


def _setup_two_cards(client: TestClient) -> tuple[int, int]:
    r_a = client.post(
        "/api/credit-cards",
        json={"name": "Card Alpha", "bank": "Falabella", "last4": "1111", "credit_limit": 2000000, "color": "#ef4444"},
    )
    assert r_a.status_code == 201, r_a.text
    r_b = client.post(
        "/api/credit-cards",
        json={"name": "Card Beta", "bank": "Banco de Chile", "last4": "2222", "credit_limit": 1000000, "color": "#3b82f6"},
    )
    assert r_b.status_code == 201, r_b.text
    return r_a.json()["id"], r_b.json()["id"]


def test_projections_multi_card_and_dedup_isolation(client: TestClient):
    card_a, card_b = _setup_two_cards(client)
    with get_conn() as conn:
        # Identical-amount installment plans on two different cards must NOT be collapsed
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, cuotas_pendientes, valor_cuota, tx_type
            ) VALUES
            ('p_a1', 'credit_cmr', ?, '2026-11-10', '2026-11', '2026-11', 'COMPRA TV', 'TV', 'Titular', 120000, 3, 40000, 'gasto'),
            ('p_b1', 'credit_cmr', ?, '2026-11-10', '2026-11', '2026-11', 'COMPRA TV', 'TV', 'Titular', 120000, 3, 40000, 'gasto'),
            ('p_b2', 'credit_cmr', ?, '2026-11-12', '2026-11', '2026-11', 'COMPRA REGALO', 'REGALO', 'Titular', 60000, 3, 20000, 'terceros')
            """,
            (card_a, card_b, card_b),
        )

    res_all = client.get("/api/projections?reference_cycle=2026-11&months_ahead=4")
    assert res_all.status_code == 200
    data_all = res_all.json()
    assert data_all["credit_card_id"] is None
    assert len(data_all["active_plans"]) == 3
    for p in data_all["active_plans"]:
        assert p["credit_card_id"] in (card_a, card_b)
        assert p["credit_card_name"] in ("Card Alpha", "Card Beta")

    m0 = data_all["months"][0]
    assert m0["own_total"] == 80000
    assert m0["third_party_total"] == 20000
    assert m0["cmr_total"] == 100000
    assert len(m0["by_card"]) == 2
    assert all("credit_card_id" in it and "credit_card_color" in it for it in m0["items"])

    by_card_map = {c["credit_card_id"]: c for c in data_all["by_card"]}
    assert by_card_map[card_a]["own_installments_debt"] == 120000
    assert by_card_map[card_a]["third_party_installments_debt"] == 0
    assert by_card_map[card_a]["next_cycle_installments"] == 40000
    assert by_card_map[card_b]["own_installments_debt"] == 120000
    assert by_card_map[card_b]["third_party_installments_debt"] == 60000
    assert by_card_map[card_b]["installments_remaining"] == 180000
    assert by_card_map[card_b]["next_cycle_installments"] == 60000

    res_b = client.get(f"/api/projections?reference_cycle=2026-11&months_ahead=4&credit_card_id={card_b}")
    assert res_b.status_code == 200
    data_b = res_b.json()
    assert data_b["credit_card_id"] == card_b
    assert len(data_b["active_plans"]) == 2
    assert [c["credit_card_id"] for c in data_b["by_card"]] == [card_b]
    assert data_b["months"][0]["own_total"] == 40000
    assert data_b["months"][0]["third_party_total"] == 20000


def test_analytics_category_matrix_multi_card(client: TestClient):
    card_a, card_b = _setup_two_cards(client)
    with get_conn() as conn:
        cat = conn.execute("SELECT id FROM categories LIMIT 1").fetchone()
        cat_id = int(cat["id"])
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, cuotas_pendientes, valor_cuota, tx_type, category_id
            ) VALUES
            ('m_a1', 'credit_cmr', ?, '2026-11-05', '2026-11', '2026-11', 'SUPER A', 'SUPER A', 'Titular', 90000, 3, 30000, 'gasto', ?),
            ('m_b1', 'credit_cmr', ?, '2026-11-05', '2026-11', '2026-11', 'SUPER B', 'SUPER B', 'Titular', 90000, 3, 30000, 'gasto', ?),
            ('m_b2', 'credit_cmr', ?, '2026-12-05', '2026-12', '2026-12', 'SUPER B', 'SUPER B', 'Titular', 90000, 2, 30000, 'gasto', ?)
            """,
            (card_a, cat_id, card_b, cat_id, card_b, cat_id),
        )

    res_a = client.get(f"/api/analytics/category-matrix?credit_card_id={card_a}")
    assert res_a.status_code == 200
    data_a = res_a.json()
    assert data_a["credit_card_id"] == card_a
    assert data_a["month_totals"]["2026-11"] == 30000

    res_b = client.get(f"/api/analytics/category-matrix?credit_card_id={card_b}")
    assert res_b.status_code == 200
    data_b = res_b.json()
    assert data_b["credit_card_id"] == card_b
    assert data_b["month_totals"]["2026-11"] == 30000
    assert data_b["month_totals"]["2026-12"] == 30000

    # Verify monto mode deduplicates Card B's repeated cycle without collapsing Card A's identical plan
    res_monto = client.get("/api/analytics/category-matrix?amount_mode=monto")
    assert res_monto.status_code == 200
    data_monto = res_monto.json()
    assert data_monto["month_totals"]["2026-11"] == 180000
    assert data_monto["month_totals"].get("2026-12", 0) == 0


def test_net_worth_multi_card_and_clamping(client: TestClient):
    from datetime import datetime as _dt

    cur_ym = _dt.now().strftime("%Y-%m")
    card_a, card_b = _setup_two_cards(client)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, saldo, cuotas_pendientes, valor_cuota, tx_type
            ) VALUES
            ('nw_deb', 'debit_checking', NULL, ?, ?, ?, 'SALDO', 'SALDO', 'Titular', 0, 1000000, 0, 0, 'ingreso'),
            ('nw_a1', 'credit_cmr', ?, ?, ?, ?, 'COMPRA A', 'COMPRA A', 'Titular', 50000, NULL, 0, 50000, 'gasto'),
            ('nw_a_ep', 'credit_cmr', ?, ?, ?, ?, 'ABONO A', 'ABONO A', 'Titular', 120000, NULL, 0, -120000, 'pago_anticipado'),
            ('nw_b1', 'credit_cmr', ?, ?, ?, ?, 'COMPRA B', 'COMPRA B', 'Titular', 80000, NULL, 0, 80000, 'gasto'),
            ('nw_b_inst', 'credit_cmr', ?, ?, ?, ?, 'CUOTA B', 'CUOTA B', 'Titular', 60000, NULL, 2, 30000, 'gasto')
            """,
            (
                f"{cur_ym}-20", cur_ym, cur_ym,
                card_a, f"{cur_ym}-10", cur_ym, cur_ym,
                card_a, f"{cur_ym}-15", cur_ym, cur_ym,
                card_b, f"{cur_ym}-10", cur_ym, cur_ym,
                card_b, f"{cur_ym}-11", cur_ym, cur_ym,
            ),
        )

    res_all = client.get("/api/analytics/net-worth")
    assert res_all.status_code == 200
    nw = res_all.json()
    assert nw["credit_card_id"] is None
    # Card A clamps to 0; Card B has 80,000 1c + 60,000 installments = 140,000
    assert nw["liabilities"]["cmr_current_1c"] == 80000
    assert nw["liabilities"]["own_installments_debt"] == 60000
    assert nw["liabilities"]["current_cycle_own_installments"] == 30000
    assert nw["liabilities"]["current_cycle_due"] == 110000
    assert nw["liabilities"]["total_liabilities"] == 140000
    assert nw["liabilities"]["total_credit_used"] == 140000
    assert nw["assets"]["liquid_cash"] == 1000000
    assert nw["assets"]["net_liquid_cash"] == 890000
    assert nw["assets"]["emergency_liquid_cash"] == 890000
    assert nw["emergency_months"] == round(890000 / nw["monthly_base_burn"], 2)
    assert nw["net_worth"] == 860000
    assert len(nw["liabilities"]["by_card"]) >= 2

    res_a = client.get(f"/api/analytics/net-worth?credit_card_id={card_a}")
    assert res_a.status_code == 200
    nw_a = res_a.json()
    assert nw_a["credit_card_id"] == card_a
    assert nw_a["liabilities"]["total_liabilities"] == 0
    assert nw_a["liabilities"]["current_cycle_due"] == 0
    assert nw_a["assets"]["net_liquid_cash"] == 1000000
    assert nw_a["assets"]["emergency_liquid_cash"] == 1000000
    assert [c["credit_card_id"] for c in nw_a["liabilities"]["by_card"]] == [card_a]


def test_net_worth_emergency_fund_edge_cases(client: TestClient):
    from datetime import datetime as _dt

    cur_ym = _dt.now().strftime("%Y-%m")
    card_a, card_b = _setup_two_cards(client)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, saldo, cuotas_pendientes, valor_cuota, tx_type
            ) VALUES
            ('ef_deb', 'debit_checking', NULL, ?, ?, ?, 'SALDO', 'SALDO', 'Titular', 0, 200000, 0, 0, 'ingreso'),
            ('ef_a_1c', 'credit_cmr', ?, ?, ?, ?, 'COMPRA A', 'COMPRA A', 'Titular', 50000, NULL, 0, 50000, 'gasto'),
            ('ef_a_inst', 'credit_cmr', ?, ?, ?, ?, 'CUOTA A', 'CUOTA A', 'Titular', 60000, NULL, 2, 30000, 'gasto'),
            ('ef_a_ep', 'credit_cmr', ?, ?, ?, ?, 'ABONO A', 'ABONO A', 'Titular', 60000, NULL, 0, -60000, 'pago_anticipado'),
            ('ef_b_tp', 'credit_cmr', ?, ?, ?, ?, 'TERCEROS B', 'TERCEROS B', 'Titular', 90000, NULL, 3, 30000, 'terceros')
            """,
            (
                f"{cur_ym}-20", cur_ym, cur_ym,
                card_a, f"{cur_ym}-10", cur_ym, cur_ym,
                card_a, f"{cur_ym}-11", cur_ym, cur_ym,
                card_a, f"{cur_ym}-12", cur_ym, cur_ym,
                card_b, f"{cur_ym}-10", cur_ym, cur_ym,
            ),
        )

    # Case 1-3: Card A has raw_1c=50k + cur_own_inst=30k - ep=60k => cur_cycle_due=20k (cur_1c=0).
    # Card B has terceros (excluded from cur_own_inst).
    nw = client.get("/api/analytics/net-worth").json()
    by_id = {c["credit_card_id"]: c for c in nw["liabilities"]["by_card"]}
    assert by_id[card_a]["current_cycle_1c"] == 0
    assert by_id[card_a]["current_cycle_own_installments"] == 30000
    assert by_id[card_a]["current_cycle_due"] == 20000
    assert by_id[card_b]["current_cycle_own_installments"] == 0
    assert by_id[card_b]["current_cycle_due"] == 0
    assert nw["liabilities"]["own_installments_debt"] == 60000
    assert nw["liabilities"]["current_cycle_own_installments"] == 30000
    assert nw["liabilities"]["current_cycle_due"] == 20000
    assert nw["assets"]["net_liquid_cash"] == 180000
    assert nw["assets"]["emergency_liquid_cash"] == 180000
    assert nw["emergency_months"] == round(180000 / nw["monthly_base_burn"], 2)

    # Case 4: Liquidity deficit (current_cycle_due > liquid_cash) -> emergency_liquid_cash == 0, emergency_months == 0.0
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, saldo, cuotas_pendientes, valor_cuota, tx_type
            ) VALUES
            ('ef_b_big', 'credit_cmr', ?, ?, ?, ?, 'GRANDE B', 'GRANDE B', 'Titular', 500000, NULL, 0, 500000, 'gasto')
            """,
            (card_b, f"{cur_ym}-10", cur_ym, cur_ym),
        )
    nw_def = client.get("/api/analytics/net-worth").json()
    assert nw_def["liabilities"]["current_cycle_due"] == 520000
    assert nw_def["assets"]["net_liquid_cash"] == -320000
    assert nw_def["assets"]["emergency_liquid_cash"] == 0
    assert nw_def["emergency_months"] == 0.0

    # Future plan (billing_cycle > reference_cycle): adds to own_installments_debt, NOT current_cycle_own_installments
    from app.projections import build_installment_projections

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, saldo, cuotas_pendientes, valor_cuota, tx_type
            ) VALUES
            ('ef_b_fut', 'credit_cmr', ?, '2026-12-01', '2026-12', '2026-12', 'FUTURA B', 'FUTURA B', 'Titular', 100000, NULL, 2, 50000, 'gasto')
            """,
            (card_b,),
        )
        proj_nov = build_installment_projections(conn, reference_cycle="2026-11", months_ahead=2)
    by_id_nov = {c["credit_card_id"]: c for c in proj_nov["by_card"]}
    assert by_id_nov[card_b]["own_installments_debt"] == 100000
    assert by_id_nov[card_b]["current_cycle_own_installments"] == 0


def test_analytics_summary_multi_card_breakdown_and_scoping(client: TestClient):
    card_a, card_b = _setup_two_cards(client)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, cuotas_pendientes, valor_cuota, tx_type
            ) VALUES
            ('sum_a1', 'credit_cmr', ?, '2026-11-10', '2026-11', '2026-11', 'COMPRA A', 'COMPRA A', 'Titular', 100000, 0, 100000, 'gasto'),
            ('sum_b1', 'credit_cmr', ?, '2026-11-10', '2026-11', '2026-11', 'COMPRA B', 'COMPRA B', 'Titular', 250000, 0, 250000, 'gasto')
            """,
            (card_a, card_b),
        )

    res_all = client.get("/api/analytics/summary?month=2026-11")
    assert res_all.status_code == 200
    sum_all = res_all.json()
    assert "credit_cards_breakdown" in sum_all
    by_id = {c["credit_card_id"]: c for c in sum_all["credit_cards_breakdown"]}
    assert by_id[card_a]["period_spent"] == 100000
    assert by_id[card_b]["period_spent"] == 250000
    assert sum_all["kpis"]["cmr_credit_used"] == 350000
    assert sum_all["kpis"]["cmr_credit_limit"] >= 3000000

    res_b = client.get(f"/api/analytics/summary?month=2026-11&credit_card_id={card_b}")
    assert res_b.status_code == 200
    sum_b = res_b.json()
    assert [c["credit_card_id"] for c in sum_b["credit_cards_breakdown"]] == [card_b]
    assert sum_b["kpis"]["cmr_credit_limit"] == 1000000
    assert sum_b["kpis"]["cmr_credit_used"] == 250000


def test_update_credit_card_limit_persists_and_updates_summary(client: TestClient):
    card_a, card_b = _setup_two_cards(client)

    # Set a different global cmr_credit_limit in settings to ensure card limit takes precedence
    res_set = client.patch("/api/settings", json={"cmr_credit_limit": 9999999})
    assert res_set.status_code == 200

    # Update card_b's credit_limit directly via PATCH /api/credit-cards/{card_id}
    res_patch = client.patch(f"/api/credit-cards/{card_b}", json={"credit_limit": 1750000})
    assert res_patch.status_code == 200
    assert res_patch.json()["credit_limit"] == 1750000

    # Verify persisted in DB / credit-cards list
    cards = {c["id"]: c for c in client.get("/api/credit-cards").json()}
    assert cards[card_b]["credit_limit"] == 1750000

    # Verify summary scoped to card_b reflects the updated limit
    sum_b = client.get(f"/api/analytics/summary?month=2026-11&credit_card_id={card_b}").json()
    assert sum_b["kpis"]["cmr_credit_limit"] == 1750000
    assert sum_b["credit_cards_breakdown"][0]["credit_limit"] == 1750000

    # Verify aggregate summary reflects the updated card_b limit (not the stale settings value)
    sum_all = client.get("/api/analytics/summary?month=2026-11").json()
    by_id = {c["credit_card_id"]: c for c in sum_all["credit_cards_breakdown"]}
    assert by_id[card_b]["credit_limit"] == 1750000
    expected_total = sum(c["credit_limit"] for c in sum_all["credit_cards_breakdown"])
    assert sum_all["kpis"]["cmr_credit_limit"] == expected_total
    assert sum_all["kpis"]["cmr_credit_limit"] != 9999999


def test_future_month_projection_excludes_only_uploaded_card(client: TestClient):
    from datetime import datetime as _dt
    from app.parsers.base import ParsedStatement, ParsedTransaction
    from app.projections import add_months

    cur_ym = _dt.now().strftime("%Y-%m")
    next_ym = add_months(cur_ym, 1)
    card_a, card_b = _setup_two_cards(client)

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, valor_cuota,
                cuotas_pendientes, tx_type, categorized_by
            ) VALUES (?, 'credit_cmr', ?, ?, ?, ?, ?, ?, 'Titular', ?, ?, 3, 'gasto', 'manual')
            """,
            ("inst_a", card_a, f"{cur_ym}-05", cur_ym, cur_ym, "CUOTA CARD A", "CUOTA CARD A", 300000, 100000),
        )
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto, valor_cuota,
                cuotas_pendientes, tx_type, categorized_by
            ) VALUES (?, 'credit_cmr', ?, ?, ?, ?, ?, ?, 'Titular', ?, ?, 3, 'gasto', 'manual')
            """,
            ("inst_b", card_b, f"{cur_ym}-06", cur_ym, cur_ym, "CUOTA CARD B", "CUOTA CARD B", 150000, 50000),
        )

    # Before any statement upload for next_ym, both cards project into next_ym
    sum_before = client.get(f"/api/analytics/summary?month={next_ym}").json()
    assert sum_before["kpis"]["projected_cmr_own"] == 150000
    assert sum_before["kpis"]["projected_cmr_total"] == 150000

    # Upload next_ym statement PDF only for Card A
    stmt_a_next = ParsedStatement(
        statement_date=f"{next_ym}-20",
        next_billing_date=None,
        next_due_date=None,
        billing_cycle=next_ym,
        card_last4=None,
        transactions=[
            ParsedTransaction(
                purchase_date=f"{next_ym}-05",
                purchase_month=next_ym,
                billing_cycle=next_ym,
                description_raw="COMPRA CARD A NEXT",
                description_clean="COMPRA CARD A NEXT",
                titular_adicional="Titular",
                monto=20000,
                cuotas_pendientes=0,
                valor_cuota=20000,
                occurrence_index=1,
                dedup_key="card_a_next_1",
            )
        ],
    )
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt_a_next):
        up_res = client.post(
            "/api/uploads/pdf",
            data={"credit_card_id": str(card_a)},
            files={"file": ("card_a_next.pdf", b"%PDF-1.4", "application/pdf")},
        )
    assert up_res.status_code == 200

    # Card A projection is dropped to 0; Card B projection is preserved
    sum_after = client.get(f"/api/analytics/summary?month={next_ym}").json()
    assert sum_after["kpis"]["credit_spent"] == 20000
    assert sum_after["kpis"]["projected_cmr_own"] == 50000
    assert sum_after["kpis"]["projected_cmr_total"] == 50000

    sum_card_a = client.get(f"/api/analytics/summary?month={next_ym}&credit_card_id={card_a}").json()
    assert sum_card_a["kpis"]["projected_cmr_total"] == 0

    sum_card_b = client.get(f"/api/analytics/summary?month={next_ym}&credit_card_id={card_b}").json()
    assert sum_card_b["kpis"]["projected_cmr_own"] == 50000
    assert sum_card_b["kpis"]["projected_cmr_total"] == 50000


def test_global_summary_and_net_worth_invariant_with_card_filter(client: TestClient):
    card_a, card_b = _setup_two_cards(client)
    cats = {c["name"]: c["id"] for c in client.get("/api/categories").json()}
    food_id = cats["Alimentación"]
    client.patch(f"/api/categories/{food_id}", json={"monthly_budget": 300000})

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, credit_card_id, purchase_date, purchase_month,
                billing_cycle, description_raw, description_clean, titular_adicional,
                monto, saldo, cuotas_pendientes, valor_cuota, tx_type, exclude_from_summary, category_id
            ) VALUES
            ('iso_deb', 'debit_checking', NULL, '2026-11-05', '2026-11', '2026-11', 'SALDO DEB', 'SALDO DEB', 'Titular', 1000, 1000000, 0, 1000, 'traspaso_propio', 0, NULL),
            ('iso_a1', 'credit_cmr', ?, '2026-11-10', '2026-11', '2026-11', 'SUPER A', 'SUPER A', 'Titular', 200000, NULL, 0, 200000, 'gasto', 0, ?),
            ('iso_b_tit', 'credit_cmr', ?, '2026-11-11', '2026-11', '2026-11', 'SUPER B', 'SUPER B', 'Titular', 80000, NULL, 0, 80000, 'gasto', 0, ?),
            ('iso_b_adi', 'credit_cmr', ?, '2026-11-12', '2026-11', '2026-11', 'CAFE B', 'CAFE B', 'Adicional', 20000, NULL, 0, 20000, 'gasto', 0, ?),
            ('iso_b_3rd', 'credit_cmr', ?, '2026-11-13', '2026-11', '2026-11', 'TERCERO B', 'TERCERO B', 'Titular', 50000, NULL, 0, 50000, 'terceros', 0, NULL),
            ('iso_b_ign', 'credit_cmr', ?, '2026-11-14', '2026-11', '2026-11', 'IGNORADO B', 'IGNORADO B', 'Titular', 15000, NULL, 0, 15000, 'gasto', 1, NULL)
            """,
            (card_a, food_id, card_b, food_id, card_b, food_id, card_b, card_b),
        )

    global_sum = client.get("/api/analytics/summary?month=2026-11").json()
    assert global_sum["kpis"]["credit_spent"] == 300000
    breakdown_ids = {c["credit_card_id"] for c in global_sum["credit_cards_breakdown"]}
    assert {card_a, card_b}.issubset(breakdown_ids)
    if global_sum.get("month_forecast"):
        assert global_sum["month_forecast"]["spent_total"] == 300000

    card_b_sum = client.get(f"/api/analytics/summary?month=2026-11&credit_card_id={card_b}").json()
    assert card_b_sum["kpis"]["credit_spent"] == 100000
    assert card_b_sum["kpis"]["titular_spent"] == 80000
    assert card_b_sum["kpis"]["adicional_spent"] == 20000
    assert card_b_sum["kpis"]["third_party_total"] == 50000
    assert card_b_sum["kpis"]["ignored_credit_total"] == 15000
    assert card_b_sum["kpis"]["cmr_credit_used"] == 150000
    assert sum(c["spent"] for c in card_b_sum["by_category"]) == 100000
    assert {e["description"] for e in card_b_sum["top_expenses"]} == {"SUPER B", "CAFE B"}

    nw_global = client.get("/api/analytics/net-worth").json()
    by_card = {c["credit_card_id"]: c for c in nw_global["liabilities"]["by_card"]}
    assert card_a in by_card and card_b in by_card
    assert by_card[card_a]["current_cycle_1c"] == 200000
    assert by_card[card_b]["current_cycle_1c"] == 150000


