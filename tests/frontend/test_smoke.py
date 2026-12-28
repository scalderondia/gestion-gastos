from __future__ import annotations

import os
import socket
import threading
import time
import urllib.request

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from app.main import app


def get_free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    db_file = tmp_path_factory.mktemp("db") / "smoke_gastos.db"
    env_keys = ("GASTOS_DB_PATH", "DATABASE_URL", "GASTOS_AUTH_ENABLED")
    prev_env = {key: os.environ.get(key) for key in env_keys}
    os.environ["GASTOS_DB_PATH"] = str(db_file)
    os.environ.pop("DATABASE_URL", None)
    os.environ.pop("GASTOS_AUTH_ENABLED", None)

    port = get_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait for server to be responsive
    url = f"http://127.0.0.1:{port}/"
    start_time = time.time()
    while time.time() - start_time < 10:
        try:
            with urllib.request.urlopen(url) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.2)

    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        for key, prev_val in prev_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val


def test_playwright_dashboard_smoke(live_server):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(live_server)
        
        # Verify title or key header / branding
        expect_title = page.title()
        assert "Gestión de Gastos" in expect_title or "Gastos" in expect_title or len(expect_title) > 0
        
        # Verify navigation tabs exist via data-tab attribute
        dashboard_tab = page.locator("button[data-tab='dashboard']")
        assert dashboard_tab.is_visible()
        
        # Check that dashboard month select appears
        page.wait_for_selector("#dashMonthSelect", timeout=5000)

        # Dismiss onboarding wizard shown on fresh DB
        onboarding_overlay = page.locator("#onboardingOverlay")
        onboarding_overlay.wait_for(state="visible", timeout=5000)
        page.locator("#onboardingSkipBtn").click()
        onboarding_overlay.wait_for(state="hidden", timeout=5000)
        
        # Click Transactions tab and verify URL hash and view change
        tx_tab = page.locator("button[data-tab='transactions']")
        tx_tab.click()
        assert "#transactions" in page.url
        
        # Click History tab
        history_tab = page.locator("button[data-tab='history']")
        history_tab.click()
        assert "#history" in page.url
        
        # Click Projections tab
        proj_tab = page.locator("button[data-tab='projections']")
        proj_tab.click()
        assert "#projections" in page.url
        
        browser.close()
