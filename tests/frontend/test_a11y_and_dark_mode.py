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
def a11y_live_server(tmp_path_factory):
    db_file = tmp_path_factory.mktemp("db") / "a11y_dark.db"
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
    today_ym = time.strftime("%Y-%m")
    today_date = time.strftime("%Y-%m-%d")
    _api_post(
        url,
        "/api/transactions/manual",
        {
            "purchase_date": today_date,
            "description": "COMPRA A11Y TEST",
            "account_type": "credit_cmr",
            "credit_card_id": card["id"],
            "monto": 30000,
            "cuotas_pendientes": 1,
            "valor_cuota": 30000,
            "tx_type": "gasto",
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


def test_tabs_aria_and_keyboard_navigation(a11y_live_server):
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto(a11y_live_server, wait_until="networkidle")
        page.wait_for_selector("#navTabs [role='tab']", timeout=5000)

        tablist = page.locator("#navTabs")
        assert tablist.get_attribute("role") == "tablist"

        first_tab = page.locator("#tab-btn-dashboard")
        assert first_tab.get_attribute("role") == "tab"
        assert first_tab.get_attribute("aria-selected") == "true"

        first_tab.focus()
        page.keyboard.press("ArrowRight")
        assert page.evaluate("document.activeElement?.id") == "tab-btn-history"
        assert page.locator("#tab-btn-history").get_attribute("aria-selected") == "true"
        assert page.locator("#tab-history").is_visible()

        page.keyboard.press("End")
        assert page.evaluate("document.activeElement?.id") == "tab-btn-settings"
        assert page.locator("#tab-btn-settings").get_attribute("aria-selected") == "true"

        page.keyboard.press("Home")
        assert page.evaluate("document.activeElement?.id") == "tab-btn-dashboard"
        assert page.locator("#tab-btn-dashboard").get_attribute("aria-selected") == "true"

        page.keyboard.press("ArrowLeft")
        assert page.evaluate("document.activeElement?.id") == "tab-btn-settings"

        browser.close()


def test_modal_aria_focus_trap_and_restore(a11y_live_server):
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto(a11y_live_server, wait_until="networkidle")
        page.wait_for_selector("#tab-btn-transactions", timeout=5000)

        page.click("#tab-btn-transactions")
        page.wait_for_selector("#openManualTxBtn", timeout=5000)
        trigger = page.locator("#openManualTxBtn")
        trigger.focus()
        trigger.click()

        modal = page.locator("#manualModal")
        assert modal.is_visible()
        assert modal.get_attribute("role") == "dialog"
        assert modal.get_attribute("aria-modal") == "true"

        # Cycle Tab several times and ensure focus stays inside #manualModal
        for _ in range(15):
            page.keyboard.press("Tab")
            inside = page.evaluate(
                "Boolean(document.getElementById('manualModal')?.contains(document.activeElement))"
            )
            assert inside, "Focus escaped #manualModal on Tab"

        page.keyboard.press("Shift+Tab")
        inside_shift = page.evaluate(
            "Boolean(document.getElementById('manualModal')?.contains(document.activeElement))"
        )
        assert inside_shift, "Focus escaped #manualModal on Shift+Tab"

        page.keyboard.press("Escape")
        assert not modal.is_visible()
        assert page.evaluate("document.activeElement?.id") == "openManualTxBtn"

        browser.close()


def test_custom_dialogs_replace_native_prompt_and_confirm(a11y_live_server):
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        native_dialogs = []
        page.on("dialog", lambda d: (native_dialogs.append(d.message), d.dismiss()))

        page.goto(a11y_live_server, wait_until="networkidle")
        page.wait_for_selector("#tab-btn-projections", timeout=5000)

        page.click("#tab-btn-projections")
        page.wait_for_selector("#editFintualInlineBtn", timeout=5000)
        page.click("#editFintualInlineBtn")

        dialog_modal = page.locator("#appDialogModal")
        assert dialog_modal.is_visible()
        assert dialog_modal.get_attribute("role") == "dialog"
        assert dialog_modal.get_attribute("aria-modal") == "true"

        page.fill("#appDialogInput", "250000")
        page.click("#appDialogConfirmBtn")
        page.wait_for_timeout(300)

        assert not dialog_modal.is_visible()
        assert native_dialogs == [], f"Unexpected native browser dialogs: {native_dialogs}"

        browser.close()


def test_dark_mode_toggle_and_persistence(a11y_live_server):
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.goto(a11y_live_server, wait_until="networkidle")
        page.wait_for_selector("#themeToggleBtn", timeout=5000)

        light_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
        page.click("#themeToggleBtn")

        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert page.locator("#themeToggleBtn").get_attribute("aria-pressed") == "true"
        dark_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
        assert dark_bg != light_bg, f"Expected dark backgroundColor to differ from light ({light_bg})"

        page.reload(wait_until="networkidle")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert page.locator("#themeToggleBtn").get_attribute("aria-pressed") == "true"

        browser.close()
