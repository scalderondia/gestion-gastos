from __future__ import annotations

import ast
import importlib
from pathlib import Path

from app.main import app


EXPECTED_ROUTES = {
    (("DELETE",), "/api/analytics/net-worth/snapshots/{month}"),
    (("DELETE",), "/api/bank-accounts/{account_id}"),
    (("DELETE",), "/api/budgets/{month}/{category_id}"),
    (("DELETE",), "/api/categories/{cat_id}"),
    (("DELETE",), "/api/credit-cards/{card_id}"),
    (("DELETE",), "/api/fixed-expenses/{fx_id}"),
    (("DELETE",), "/api/pending-items/{item_id}"),
    (("DELETE",), "/api/receipts/{receipt_id}"),
    (("DELETE",), "/api/rules/{rule_id}"),
    (("DELETE",), "/api/subcategories/{sub_id}"),
    (("DELETE",), "/api/transactions/{tx_id}"),
    (("DELETE",), "/api/transactions/{tx_id}/split"),
    (("DELETE",), "/api/uploads/{upload_id}"),
    (("GET",), "/"),
    (("GET",), "/api/analytics/category-matrix"),
    (("GET",), "/api/analytics/net-worth"),
    (("GET",), "/api/analytics/net-worth/history"),
    (("GET",), "/api/analytics/summary"),
    (("GET",), "/api/auth/me"),
    (("GET",), "/api/auth/status"),
    (("GET",), "/api/bank-accounts"),
    (("GET",), "/api/billing/config"),
    (("GET",), "/api/billing/status"),
    (("GET",), "/api/categories"),
    (("GET",), "/api/credit-cards"),
    (("GET",), "/api/export/transactions.csv"),
    (("GET",), "/api/fixed-expenses"),
    (("GET",), "/api/health"),
    (("GET",), "/api/parsers"),
    (("GET",), "/api/pending-items"),
    (("GET",), "/api/privacy/export"),
    (("GET",), "/api/projections"),
    (("GET",), "/api/receipts"),
    (("GET",), "/api/receipts/{receipt_id}/download-url"),
    (("GET",), "/api/rules"),
    (("GET",), "/api/rules/suggestions"),
    (("GET",), "/api/settings"),
    (("GET",), "/api/transactions"),
    (("GET",), "/api/transactions/{tx_id}/split"),
    (("GET",), "/api/uploads"),
    (("GET",), "/api/uploads/{upload_id}"),
    (("GET",), "/api/uploads/{upload_id}/download-url"),
    (("GET",), "/api/version"),
    (("GET",), "/api/workspace"),
    (("PATCH",), "/api/bank-accounts/{account_id}"),
    (("PATCH",), "/api/categories/{cat_id}"),
    (("PATCH",), "/api/credit-cards/{card_id}"),
    (("PATCH",), "/api/fixed-expenses/{fx_id}"),
    (("PATCH",), "/api/pending-items/{item_id}"),
    (("PATCH",), "/api/rules/{rule_id}"),
    (("PATCH",), "/api/settings"),
    (("PATCH",), "/api/transactions/bulk"),
    (("PATCH",), "/api/transactions/{tx_id}"),
    (("PATCH",), "/api/uploads/{upload_id}/bank-account"),
    (("PATCH",), "/api/uploads/{upload_id}/credit-card"),
    (("PATCH",), "/api/workspace"),
    (("POST",), "/api/auth/change-password"),
    (("POST",), "/api/auth/login"),
    (("POST",), "/api/auth/logout"),
    (("POST",), "/api/auth/logout-all"),
    (("POST",), "/api/auth/refresh"),
    (("POST",), "/api/auth/register"),
    (("POST",), "/api/bank-accounts"),
    (("POST",), "/api/billing/checkout-session"),
    (("POST",), "/api/billing/portal-session"),
    (("POST",), "/api/billing/webhook"),
    (("POST",), "/api/categories"),
    (("POST",), "/api/categories/{cat_id}/subcategories"),
    (("POST",), "/api/credit-cards"),
    (("POST",), "/api/fixed-expenses"),
    (("POST",), "/api/onboarding/complete"),
    (("POST",), "/api/onboarding/skip"),
    (("POST",), "/api/pending-items"),
    (("POST",), "/api/pending-items/import-fixed-expenses"),
    (("POST",), "/api/analytics/net-worth/snapshots"),
    (("POST",), "/api/pending-items/import-third-party"),
    (("POST",), "/api/pending-items/seed"),
    (("POST",), "/api/privacy/purge"),
    (("POST",), "/api/projections/simulate"),
    (("POST",), "/api/projections/sync-variable-history"),
    (("POST",), "/api/receipts"),
    (("POST",), "/api/rules"),
    (("POST",), "/api/rules/apply"),
    (("POST",), "/api/transactions/bulk-delete"),
    (("POST",), "/api/transactions/manual"),
    (("POST",), "/api/transactions/{tx_id}/split"),
    (("POST",), "/api/uploads/pdf"),
    (("POST",), "/api/uploads/pdf/debit"),
    (("PUT",), "/api/bank-accounts/{account_id}"),
    (("PUT",), "/api/budgets/{month}/{category_id}"),
    (("PUT",), "/api/credit-cards/{card_id}"),
    (("PUT",), "/api/projections/partner-income/{month}"),
    (("GET",), "/api/reconciliations"),
    (("POST",), "/api/reconciliations/run"),
    (("POST",), "/api/reconciliations/{rec_id}/confirm"),
    (("POST",), "/api/reconciliations/{rec_id}/reject"),
    (("POST",), "/api/reconciliations/manual"),
    (("DELETE",), "/api/reconciliations/{rec_id}"),
    (("GET",), "/api/ai/status"),
    (("POST",), "/api/ai/query"),
    (("POST",), "/api/ai/dashboard-brief"),
    (("POST",), "/api/ai/suggest-categories"),
}

ROUTER_MODULES = [
    "app.routers.auth",
    "app.routers.billing",
    "app.routers.settings",
    "app.routers.uploads",
    "app.routers.transactions",
    "app.routers.categories",
    "app.routers.analytics",
    "app.routers.projections",
    "app.routers.privacy",
    "app.routers.reconciliations",
    "app.routers.ai",
]


PARSER_MODULES = [
    "app.parsers",
    "app.parsers.base",
    "app.parsers.common",
    "app.parsers.registry",
    "app.parsers.falabella_cmr",
    "app.parsers.falabella_debit",
    "app.parsers.banco_chile",
    "app.parsers.santander",
    "app.parsers.bci",
]


def test_modular_packages_importable():
    for mod_name in ["app.schemas", "app.helpers", "app.routers", *ROUTER_MODULES, *PARSER_MODULES]:
        mod = importlib.import_module(mod_name)
        assert mod is not None


def test_route_parity_preserved():
    paths = app.openapi()["paths"]
    actual = {
        ((method.upper(),), path)
        for path, ops in paths.items()
        for method in ops.keys()
    }
    assert actual == EXPECTED_ROUTES


def test_main_is_thin_entrypoint():
    main_path = Path(__file__).resolve().parent.parent / "app" / "main.py"
    loc = len(main_path.read_text(encoding="utf-8").splitlines())
    assert loc < 100, f"Expected app/main.py < 100 LOC, got {loc}"


def test_routers_have_no_cross_router_or_main_imports():
    routers_dir = Path(__file__).resolve().parent.parent / "app" / "routers"
    for py_file in sorted(routers_dir.glob("*.py")):
        if py_file.name == "__init__.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "app.main", f"{py_file.name} imports app.main"
                assert not node.module.startswith("app.routers"), (
                    f"{py_file.name} imports from {node.module}"
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "app.main", f"{py_file.name} imports app.main"
                    assert not alias.name.startswith("app.routers"), (
                        f"{py_file.name} imports {alias.name}"
                    )


def test_frontend_es_module_entry_served(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "t.db"))
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        r = client.get("/static/js/main.js")
        assert r.status_code == 200
        assert "javascript" in r.headers["content-type"]
        assert 'src="/static/js/main.js' in client.get("/").text
