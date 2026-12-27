from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app import auth as auth_mod
from app.categorizer import _rule_matches, validate_regex_pattern
from app.main import app
from app.utils import sanitize_csv_cell

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "sec_issue48.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    auth_mod.reset_rate_limiter()
    yield db_path
    auth_mod.reset_rate_limiter()


def _fake_request(client_host: str | None, xff: str | None = None):
    headers = {}
    if xff is not None:
        headers["X-Forwarded-For"] = xff
    client = SimpleNamespace(host=client_host) if client_host is not None else None
    return SimpleNamespace(client=client, headers=headers)


# ---------------------------------------------------------------------------
# 1. Auth: X-Forwarded-For spoofing
# ---------------------------------------------------------------------------


def test_get_client_ip_ignores_xff_without_trusted_proxy(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    req = _fake_request("198.51.100.42", "1.2.3.4, 5.6.7.8")
    assert auth_mod.get_client_ip(req) == "198.51.100.42"


def test_get_client_ip_ignores_xff_from_untrusted_peer(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,10.0.0.0/8")
    req = _fake_request("198.51.100.42", "203.0.113.9")
    assert auth_mod.get_client_ip(req) == "198.51.100.42"


def test_get_client_ip_walks_right_to_left_for_trusted_proxy(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,10.0.0.0/8")
    # Spoofed leftmost IP + real client IP + internal trusted proxy
    req = _fake_request("127.0.0.1", "1.1.1.1, 203.0.113.9, 10.0.0.5")
    assert auth_mod.get_client_ip(req) == "203.0.113.9"


def test_rate_limit_cannot_be_bypassed_with_spoofed_xff(tmp_path, monkeypatch):
    db_path = tmp_path / "xff_rl.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "super-secret-test-key-at-least-32-chars-long")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    auth_mod.reset_rate_limiter()

    with TestClient(app) as client:
        for i in range(5):
            r = client.post(
                "/api/auth/register",
                json={"email": f"u{i}@example.com", "password": "StrongPassword123!"},
                headers={"X-Forwarded-For": f"203.0.113.{i + 10}"},
            )
            assert r.status_code == 201

        blocked = client.post(
            "/api/auth/register",
            json={"email": "u5@example.com", "password": "StrongPassword123!"},
            headers={"X-Forwarded-For": "203.0.113.99"},
        )
        assert blocked.status_code == 429


# ---------------------------------------------------------------------------
# 2. Color XSS validation
# ---------------------------------------------------------------------------


def test_category_color_rejects_xss_and_css_injection(isolated_db):
    with TestClient(app) as client:
        bad_colors = [
            "red; background-image: url(https://evil.test)",
            "#fff\" onclick=\"alert(1)",
            "javascript:alert(1)",
            "#12345",
            "#gggggg",
        ]
        for bad in bad_colors:
            r = client.post(
                "/api/categories",
                json={"name": f"Cat-{bad[:8]}", "color": bad, "monthly_budget": 10000},
            )
            assert r.status_code == 422, f"Expected 422 for color={bad!r}, got {r.status_code}"

        ok = client.post(
            "/api/categories",
            json={"name": "Segura", "color": "#10b981", "monthly_budget": 10000},
        )
        assert ok.status_code == 200
        cat_id = ok.json()["id"]

        bad_patch = client.patch(
            f"/api/categories/{cat_id}",
            json={"color": "#111111; expression(alert(1))"},
        )
        assert bad_patch.status_code == 422


# ---------------------------------------------------------------------------
# 3. ReDoS prevention in rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_regex",
    [
        "(a+)+$",
        "([a-zA-Z]+)*",
        "(a|aa)+",
        r"(a)\1+",
        "a" * 201,
        "[unclosed",
    ],
)
def test_redos_patterns_rejected(isolated_db, bad_regex):
    with pytest.raises(ValueError):
        validate_regex_pattern(bad_regex)

    # Runtime matcher also fails closed without hanging
    assert _rule_matches(bad_regex, "regex", "A" * 40 + "!") is False

    with TestClient(app) as client:
        r = client.post(
            "/api/rules",
            json={"pattern": bad_regex, "match_type": "regex", "tx_type": "gasto"},
        )
        assert r.status_code == 400


def test_safe_regex_rules_still_work(isolated_db):
    with TestClient(app) as client:
        r = client.post(
            "/api/rules",
            json={"pattern": r"UBER|CABIFY", "match_type": "regex", "tx_type": "gasto"},
        )
        assert r.status_code == 200
        rule_id = r.json()["rule"]["id"]

        bad_patch = client.patch(
            f"/api/rules/{rule_id}",
            json={"pattern": "(a+)+$", "match_type": "regex"},
        )
        assert bad_patch.status_code == 400

    assert _rule_matches(r"UBER|CABIFY", "regex", "UBER EATS SANTIAGO") is True


# ---------------------------------------------------------------------------
# 4. CSV Injection prevention
# ---------------------------------------------------------------------------


def test_sanitize_csv_cell_and_export_neutralizes_formulas(isolated_db):
    assert sanitize_csv_cell("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@SUM(1,2)") == "'@SUM(1,2)"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("  =HYPERLINK(\"http://evil\")") == "'  =HYPERLINK(\"http://evil\")"
    assert sanitize_csv_cell(-15000) == -15000
    assert sanitize_csv_cell("SUPERMERCADO LIDER") == "SUPERMERCADO LIDER"

    with TestClient(app) as client:
        r_create = client.post(
            "/api/transactions/manual",
            json={
                "purchase_date": "2026-11-10",
                "billing_cycle": "2026-11",
                "description": "=cmd|'/C calc'!A0",
                "account_type": "debit_checking",
                "monto": -15000,
                "valor_cuota": -15000,
                "tx_type": "gasto",
            },
        )
        assert r_create.status_code == 200

        res = client.get("/api/export/transactions.csv?month=2026-11")
        assert res.status_code == 200
        body = res.content.decode("utf-8-sig")
        assert "'=cmd|'/C calc'!A0" in body
        assert ";15000;15000;" in body


# ---------------------------------------------------------------------------
# 5. Local host binding
# ---------------------------------------------------------------------------


def test_local_startup_scripts_bind_to_loopback():
    for rel in ("deploy.ps1", "iniciar.bat"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "--host 0.0.0.0" not in text, f"{rel} must not bind to 0.0.0.0"
        assert "--host 127.0.0.1" in text, f"{rel} must bind to 127.0.0.1"
