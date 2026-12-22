from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from app.main import app


def _get_free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _api_post(base_url: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _launch_chromium(playwright):
    try:
        return playwright.chromium.launch(headless=True)
    except Exception:
        fallback = Path("/opt/hermes/tools/chromium-1254/chrome-linux64/chrome")
        if fallback.exists():
            return playwright.chromium.launch(headless=True, executable_path=str(fallback))
        raise


@pytest.fixture(scope="module")
def mobile_live_server(tmp_path_factory):
    db_file = tmp_path_factory.mktemp("db") / "mobile_responsive.db"
    prev_db = os.environ.get("GASTOS_DB_PATH")
    os.environ["GASTOS_DB_PATH"] = str(db_file)

    port = _get_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}/"
    start_time = time.time()
    while time.time() - start_time < 15:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.2)

    # Seed representative data so all tables, pending lists, rules, and cards render real rows
    card = _api_post(
        url,
        "/api/credit-cards",
        {
            "name": "CMR Test",
            "bank": "Falabella",
            "last4": "4321",
            "credit_limit": 2000000,
            "color": "#ef4444",
            "is_active": 1,
        },
    )
    _api_post(
        url,
        "/api/rules",
        {
            "pattern": "UNIMARC",
            "match_type": "contains",
            "tx_type": "gasto",
            "priority": 30,
            "apply_now": False,
        },
    )
    _api_post(
        url,
        "/api/fixed-expenses",
        {
            "name": "Internet Fibra",
            "amount": 25000,
            "entry_type": "expense",
            "is_active": True,
        },
    )
    today_ym = time.strftime("%Y-%m")
    today_date = time.strftime("%Y-%m-%d")
    _api_post(
        url,
        "/api/pending-items",
        {
            "month": today_ym,
            "name": "Pago Luz",
            "amount": 18000,
            "direction": "payable",
        },
    )
    _api_post(
        url,
        "/api/transactions/manual",
        {
            "purchase_date": today_date,
            "description": "COMPRA CUOTAS TEST",
            "account_type": "credit_cmr",
            "credit_card_id": card["id"],
            "monto": 90000,
            "cuotas_pendientes": 3,
            "valor_cuota": 30000,
            "tx_type": "terceros",
            "third_party_name": "Mamá",
            "billing_cycle": today_ym,
        },
    )

    yield url

    server.should_exit = True
    thread.join(timeout=5)
    if prev_db is None:
        os.environ.pop("GASTOS_DB_PATH", None)
    else:
        os.environ["GASTOS_DB_PATH"] = prev_db


def _assert_min_touch_target(locator, label: str, min_size: float = 43.5):
    count = locator.count()
    assert count > 0, f"Expected at least one element for {label}"
    for i in range(count):
        el = locator.nth(i)
        if not el.is_visible():
            continue
        box = el.bounding_box()
        assert box is not None, f"Missing bounding box for {label}[{i}]"
        assert box["width"] >= min_size and box["height"] >= min_size, (
            f"Touch target too small for {label}[{i}]: "
            f"{box['width']:.1f}x{box['height']:.1f} (expected >= {min_size}x{min_size})"
        )


@pytest.mark.parametrize("viewport", [{"width": 360, "height": 800}, {"width": 390, "height": 844}])
def test_no_horizontal_overflow_narrow_mobile(mobile_live_server, viewport):
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        page = browser.new_page(viewport=viewport)
        page.goto(mobile_live_server, wait_until="networkidle")
        page.wait_for_selector("#dashMonthSelect", timeout=5000)

        # Expand collapsible dashboard panels if hidden
        for btn_sel, wrap_sel in [
            ("#toggleDashFiltersBtn", "#dashFiltersWrap"),
            ("#togglePendingListsBtn", "#pendingListsWrap"),
        ]:
            wrap = page.locator(wrap_sel)
            if wrap.count() > 0 and not wrap.is_visible():
                page.locator(btn_sel).click()

        tabs = ["dashboard", "history", "transactions", "projections", "rules", "settings"]
        for tab in tabs:
            page.locator(f"button[data-tab='{tab}']").click()
            page.wait_for_timeout(250)
            overflow = page.evaluate(
                "() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth })"
            )
            assert overflow["scrollWidth"] <= overflow["innerWidth"], (
                f"Horizontal overflow on tab '{tab}' at {viewport['width']}px: "
                f"scrollWidth={overflow['scrollWidth']} > innerWidth={overflow['innerWidth']}"
            )

        browser.close()


def test_touch_targets_at_least_44px_mobile(mobile_live_server):
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        page = browser.new_page(viewport={"width": 360, "height": 800})
        page.goto(mobile_live_server, wait_until="networkidle")
        page.wait_for_selector("#dashMonthSelect", timeout=5000)

        # Topbar & Navigation
        _assert_min_touch_target(page.locator("#quickUploadBtn"), "#quickUploadBtn")
        _assert_min_touch_target(page.locator(".nav-tab"), ".nav-tab")

        # Dashboard collapsible panels & quick buttons
        _assert_min_touch_target(page.locator("#toggleDashFiltersBtn"), "#toggleDashFiltersBtn")
        _assert_min_touch_target(page.locator("#togglePendingListsBtn"), "#togglePendingListsBtn")
        if not page.locator("#pendingListsWrap").is_visible():
            page.locator("#togglePendingListsBtn").click()
        page.wait_for_selector("#pendingPayableList .pend-del", timeout=5000)
        _assert_min_touch_target(page.locator("#importFixedPayableBtn"), "#importFixedPayableBtn")
        _assert_min_touch_target(page.locator("#importThirdPartyPendingBtn"), "#importThirdPartyPendingBtn")
        _assert_min_touch_target(page.locator(".pend-del"), ".pend-del")

        # Transactions tab
        page.locator("button[data-tab='transactions']").click()
        page.wait_for_selector("#txTableBody tr[data-id]", timeout=5000)
        _assert_min_touch_target(page.locator("#openManualTxBtn"), "#openManualTxBtn")
        _assert_min_touch_target(page.locator("#exportCsvBtn"), "#exportCsvBtn")
        _assert_min_touch_target(page.locator(".btn-toggle-ignore"), ".btn-toggle-ignore")
        _assert_min_touch_target(page.locator(".btn-save-rule"), ".btn-save-rule")
        _assert_min_touch_target(page.locator(".btn-del-tx"), ".btn-del-tx")
        _assert_min_touch_target(page.locator(".tx-note-add"), ".tx-note-add")

        # Projections tab
        page.locator("button[data-tab='projections']").click()
        page.wait_for_selector("#activePlansFilterToggle .seg-btn", timeout=5000)
        _assert_min_touch_target(page.locator("#activePlansFilterToggle .seg-btn"), "#activePlansFilterToggle .seg-btn")

        # Rules tab
        page.locator("button[data-tab='rules']").click()
        page.wait_for_selector("#rulesTableBody [data-edit-rule]", timeout=5000)
        _assert_min_touch_target(page.locator("#applyRulesBtn"), "#applyRulesBtn")
        _assert_min_touch_target(page.locator("[data-edit-rule]"), "[data-edit-rule]")
        _assert_min_touch_target(page.locator("[data-del-rule]"), "[data-del-rule]")

        # Settings tab & Credit Card modal
        page.locator("button[data-tab='settings']").click()
        page.wait_for_selector("#creditCardsTableBody .btn-edit-cc", timeout=5000)
        _assert_min_touch_target(page.locator("#openCreditCardModalBtn"), "#openCreditCardModalBtn")
        _assert_min_touch_target(page.locator(".btn-edit-cc"), ".btn-edit-cc")
        _assert_min_touch_target(page.locator(".btn-toggle-cc"), ".btn-toggle-cc")
        if page.locator(".btn-del-cat").count() > 0:
            _assert_min_touch_target(page.locator(".btn-del-cat"), ".btn-del-cat")
        if page.locator(".sub-pill .btn-del-sub").count() > 0:
            _assert_min_touch_target(page.locator(".sub-pill .btn-del-sub"), ".sub-pill .btn-del-sub")

        page.locator("#openCreditCardModalBtn").click()
        page.wait_for_selector("#creditCardModal:not(.hidden)", timeout=5000)
        _assert_min_touch_target(page.locator("#closeCreditCardModal"), "#closeCreditCardModal")
        _assert_min_touch_target(page.locator(".cc-color-swatch"), ".cc-color-swatch")

        browser.close()


def test_secondary_tables_responsive_and_desktop_regression(mobile_live_server):
    with sync_playwright() as p:
        browser = _launch_chromium(p)

        # Narrow mobile: secondary table theads hidden (card mode)
        mobile_page = browser.new_page(viewport={"width": 360, "height": 800})
        mobile_page.goto(mobile_live_server, wait_until="networkidle")
        mobile_page.locator("button[data-tab='projections']").click()
        mobile_page.wait_for_selector("#activePlansBody tr[data-plan-id]", timeout=5000)
        assert not mobile_page.locator(".table-active-plans thead").is_visible()

        mobile_page.locator("button[data-tab='rules']").click()
        mobile_page.wait_for_selector("#rulesTableBody tr", timeout=5000)
        assert not mobile_page.locator(".table-rules thead").is_visible()

        mobile_page.locator("button[data-tab='settings']").click()
        mobile_page.wait_for_selector("#creditCardsTableBody tr[data-card-id]", timeout=5000)
        assert not mobile_page.locator(".table-uploads thead").is_visible()
        assert not mobile_page.locator(".table-credit-cards thead").is_visible()
        mobile_page.close()

        # Desktop: secondary table theads visible
        desktop_page = browser.new_page(viewport={"width": 1280, "height": 800})
        desktop_page.goto(mobile_live_server, wait_until="networkidle")
        desktop_page.locator("button[data-tab='projections']").click()
        desktop_page.wait_for_selector("#activePlansBody tr[data-plan-id]", timeout=5000)
        assert desktop_page.locator(".table-active-plans thead").is_visible()

        desktop_page.locator("button[data-tab='rules']").click()
        desktop_page.wait_for_selector("#rulesTableBody tr", timeout=5000)
        assert desktop_page.locator(".table-rules thead").is_visible()

        desktop_page.locator("button[data-tab='settings']").click()
        desktop_page.wait_for_selector("#creditCardsTableBody tr[data-card-id]", timeout=5000)
        assert desktop_page.locator(".table-uploads thead").is_visible()
        assert desktop_page.locator(".table-credit-cards thead").is_visible()
        desktop_page.close()

        browser.close()
