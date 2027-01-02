from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest
import stripe

from app.auth import reset_rate_limiter
from app.billing import get_user_billing_status, require_pro_plan, validate_billing_config
from app.db import get_conn
from app.main import app


def _sign_stripe_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = timestamp if timestamp is not None else int(time.time())
    signed_payload = f"{ts}.{payload.decode('utf-8')}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


@pytest.fixture()
def billing_env(tmp_path, monkeypatch):
    reset_rate_limiter()
    db_path = tmp_path / "billing_test.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_FAST_TEST", "1")
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("JWT_SECRET", "super-secret-jwt-key-with-at-least-32-chars")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "8192")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")

    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "1")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_1234567890")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_secret_1234567890")
    monkeypatch.setenv("STRIPE_PRICE_PRO_MONTHLY", "price_monthly_123")
    monkeypatch.setenv("STRIPE_PRICE_PRO_YEARLY", "price_yearly_456")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("STRIPE_TRIAL_DAYS", "0")
    return db_path


def _register_and_login(client: TestClient, email: str = "user@example.com") -> tuple[str, str]:
    r = client.post(
        "/api/auth/register",
        json={"email": email, "password": "VeryStrongPassword!123", "display_name": "Test User"},
    )
    assert r.status_code == 201, r.text
    csrf = client.cookies.get("gg_csrf_token")
    user_id = r.json()["user"]["id"]
    return user_id, csrf


class _FakeStripeClient:
    def __init__(self):
        self.customer_calls = []
        self.checkout_calls = []
        self.portal_calls = []
        self.raise_on_checkout = False

        self.customers = SimpleNamespace(create=self._create_customer)
        self.checkout = SimpleNamespace(sessions=SimpleNamespace(create=self._create_checkout))
        self.billing_portal = SimpleNamespace(sessions=SimpleNamespace(create=self._create_portal))

    def _create_customer(self, *, params, options=None):
        self.customer_calls.append({"params": params, "options": options})
        return SimpleNamespace(id="cus_test_001")

    def _create_checkout(self, *, params):
        self.checkout_calls.append(params)
        if self.raise_on_checkout:
            raise stripe.APIConnectionError("network error")
        return SimpleNamespace(id="cs_test_001", url="https://checkout.stripe.com/c/pay/cs_test_001")

    def _create_portal(self, *, params):
        self.portal_calls.append(params)
        return SimpleNamespace(url="https://billing.stripe.com/p/session/bps_test_001")


# 1. Configuration & Startup Validation
def test_billing_disabled_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "disabled.db"))
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_PRICE_PRO_MONTHLY", raising=False)

    validate_billing_config()

    with TestClient(app) as client:
        cfg = client.get("/api/billing/config")
        assert cfg.status_code == 200
        assert cfg.json()["billing_enabled"] is False

        wh = client.post("/api/billing/webhook", content=b"{}", headers={"Stripe-Signature": "t=1,v1=abc"})
        assert wh.status_code == 503


@pytest.mark.parametrize(
    "bad_env,value",
    [
        ("STRIPE_SECRET_KEY", ""),
        ("STRIPE_SECRET_KEY", "invalid_key"),
        ("STRIPE_WEBHOOK_SECRET", ""),
        ("STRIPE_WEBHOOK_SECRET", "bad_secret"),
        ("STRIPE_PRICE_PRO_MONTHLY", ""),
        ("STRIPE_PRICE_PRO_MONTHLY", "prod_not_price"),
        ("APP_BASE_URL", "ftp://evil.com"),
        ("STRIPE_TRIAL_DAYS", "99"),
    ],
)
def test_validate_billing_config_fail_closed(billing_env, monkeypatch, bad_env, value):
    monkeypatch.setenv(bad_env, value)
    with pytest.raises(RuntimeError):
        validate_billing_config()


# 2. Auth, CSRF & Rate Limiting
def test_billing_auth_csrf_and_rate_limit(billing_env, monkeypatch):
    fake = _FakeStripeClient()
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: fake)

    with TestClient(app) as client:
        assert client.get("/api/billing/status").status_code == 401
        assert client.post("/api/billing/checkout-session", json={"plan_code": "pro_monthly"}).status_code == 401
        assert client.post("/api/billing/portal-session").status_code == 401

        _uid, csrf = _register_and_login(client)
        # Missing CSRF token -> 403
        r_no_csrf = client.post("/api/billing/checkout-session", json={"plan_code": "pro_monthly"})
        assert r_no_csrf.status_code == 403

        # Exceed rate limit (10 requests per 300s)
        for _ in range(10):
            ok = client.post(
                "/api/billing/checkout-session",
                json={"plan_code": "pro_monthly"},
                headers={"X-CSRF-Token": csrf},
            )
            assert ok.status_code == 200
        limited = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "pro_monthly"},
            headers={"X-CSRF-Token": csrf},
        )
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers


# 3. Checkout Session Flow
def test_checkout_session_flow_and_guards(billing_env, monkeypatch):
    fake = _FakeStripeClient()
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: fake)

    with TestClient(app) as client:
        uid, csrf = _register_and_login(client)

        # First-time checkout creates customer once and persists stripe_customer_id
        r1 = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "pro_monthly"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r1.status_code == 200
        assert r1.json() == {
            "checkout_url": "https://checkout.stripe.com/c/pay/cs_test_001",
            "session_id": "cs_test_001",
        }
        assert len(fake.customer_calls) == 1
        assert fake.customer_calls[0]["options"]["idempotency_key"] == f"create_customer:{uid}"
        assert fake.checkout_calls[0]["mode"] == "subscription"
        assert fake.checkout_calls[0]["customer"] == "cus_test_001"

        # Returning user reuses existing stripe_customer_id
        r2 = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "pro_yearly"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r2.status_code == 200
        assert len(fake.customer_calls) == 1

        # Invalid plan_code -> 422
        r_bad = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "enterprise"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_bad.status_code == 422

        # Unconfigured pro_yearly -> 400
        monkeypatch.setenv("STRIPE_PRICE_PRO_YEARLY", "")
        r_unconf = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "pro_yearly"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_unconf.status_code == 400

        # StripeError -> 502 without leaking secrets
        fake.raise_on_checkout = True
        r_err = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "pro_monthly"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_err.status_code == 502
        assert "sk_test_" not in r_err.text

        # Existing active subscription -> 409 Conflict
        fake.raise_on_checkout = False
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id,
                                           stripe_price_id, plan_code, status)
                VALUES (?, 'cus_test_001', 'sub_existing_1', 'price_monthly_123', 'pro_monthly', 'active')
                """,
                (uid,),
            )
        r_conflict = client.post(
            "/api/billing/checkout-session",
            json={"plan_code": "pro_monthly"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_conflict.status_code == 409


# 4. Customer Billing Portal Flow
def test_billing_portal_session(billing_env, monkeypatch):
    fake = _FakeStripeClient()
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: fake)

    with TestClient(app) as client:
        uid, csrf = _register_and_login(client)

        # No customer yet -> 400
        r_no_cus = client.post("/api/billing/portal-session", headers={"X-CSRF-Token": csrf})
        assert r_no_cus.status_code == 400

        # Link customer and retry -> 200
        with get_conn() as conn:
            conn.execute("UPDATE users SET stripe_customer_id = 'cus_portal_1' WHERE id = ?", (uid,))

        r_ok = client.post("/api/billing/portal-session", headers={"X-CSRF-Token": csrf})
        assert r_ok.status_code == 200
        assert r_ok.json() == {"portal_url": "https://billing.stripe.com/p/session/bps_test_001"}


# 5. Webhook Signature Verification & Idempotency + 6. Lifecycle State Machine
def test_webhook_signature_and_lifecycle(billing_env):
    secret = "whsec_test_secret_1234567890"

    with TestClient(app) as client:
        uid, _csrf = _register_and_login(client)

        def post_event(evt: dict, sig_override: str | None = None):
            body = json.dumps(evt).encode("utf-8")
            sig = sig_override if sig_override is not None else _sign_stripe_payload(body, secret)
            headers = {"Stripe-Signature": sig} if sig else {}
            return client.post("/api/billing/webhook", content=body, headers=headers)

        # Missing signature -> 400
        assert post_event({"id": "evt_0", "type": "ping", "data": {"object": {}}}, sig_override="").status_code == 400
        # Wrong signature -> 400
        assert post_event({"id": "evt_0", "type": "ping", "data": {"object": {}}}, sig_override="t=1,v1=deadbeef").status_code == 400
        # Expired timestamp (>300s) -> 400
        body_exp = json.dumps({"id": "evt_exp", "type": "ping", "data": {"object": {}}}).encode("utf-8")
        expired_sig = _sign_stripe_payload(body_exp, secret, timestamp=int(time.time()) - 600)
        assert client.post("/api/billing/webhook", content=body_exp, headers={"Stripe-Signature": expired_sig}).status_code == 400

        # 6a. checkout.session.completed
        r_chk = post_event(
            {
                "id": "evt_chk_1",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_1",
                        "mode": "subscription",
                        "customer": "cus_life_1",
                        "subscription": "sub_life_1",
                        "client_reference_id": uid,
                        "metadata": {"user_id": uid, "plan_code": "pro_monthly"},
                    }
                },
            }
        )
        assert r_chk.status_code == 200
        assert r_chk.json() == {"received": True}

        # Idempotent replay of exact same event_id
        r_dup = post_event(
            {
                "id": "evt_chk_1",
                "type": "checkout.session.completed",
                "data": {"object": {"id": "cs_1"}},
            }
        )
        assert r_dup.status_code == 200
        assert r_dup.json() == {"received": True, "duplicate": True}

        # 6b. customer.subscription.created (trialing)
        r_sub_cr = post_event(
            {
                "id": "evt_sub_cr",
                "type": "customer.subscription.created",
                "data": {
                    "object": {
                        "id": "sub_life_1",
                        "customer": "cus_life_1",
                        "status": "trialing",
                        "items": {"data": [{"price": {"id": "price_monthly_123"}}]},
                        "current_period_start": 1700000000,
                        "current_period_end": 1702592000,
                        "trial_end": 1701209600,
                        "cancel_at_period_end": False,
                        "metadata": {"user_id": uid},
                    }
                },
            }
        )
        assert r_sub_cr.status_code == 200
        st = client.get("/api/billing/status").json()
        assert st["tier"] == "pro"
        assert st["is_pro"] is True
        assert st["can_manage_billing"] is True
        assert st["subscription"]["status"] == "trialing"

        # 6c. customer.subscription.updated (active, pro_yearly, cancel_at_period_end=True)
        r_sub_up = post_event(
            {
                "id": "evt_sub_up",
                "type": "customer.subscription.updated",
                "data": {
                    "object": {
                        "id": "sub_life_1",
                        "customer": "cus_life_1",
                        "status": "active",
                        "items": {"data": [{"price": {"id": "price_yearly_456"}}]},
                        "current_period_start": 1702592000,
                        "current_period_end": 1734128000,
                        "cancel_at_period_end": True,
                        "metadata": {"user_id": uid},
                    }
                },
            }
        )
        assert r_sub_up.status_code == 200
        st = client.get("/api/billing/status").json()
        assert st["is_pro"] is True
        assert st["subscription"]["plan_code"] == "pro_yearly"
        assert st["subscription"]["cancel_at_period_end"] is True

        # 6d. invoice.payment_failed -> past_due (is_pro=False)
        assert post_event(
            {
                "id": "evt_inv_fail",
                "type": "invoice.payment_failed",
                "data": {"object": {"id": "in_1", "subscription": "sub_life_1"}},
            }
        ).status_code == 200
        st = client.get("/api/billing/status").json()
        assert st["tier"] == "free"
        assert st["is_pro"] is False
        assert st["subscription"]["status"] == "past_due"

        # 6e. invoice.payment_succeeded -> active (is_pro=True)
        assert post_event(
            {
                "id": "evt_inv_ok",
                "type": "invoice.payment_succeeded",
                "data": {
                    "object": {
                        "id": "in_2",
                        "subscription": "sub_life_1",
                        "lines": {"data": [{"period": {"end": 1736806400}}]},
                    }
                },
            }
        ).status_code == 200
        st = client.get("/api/billing/status").json()
        assert st["tier"] == "pro"
        assert st["is_pro"] is True
        assert st["subscription"]["status"] == "active"

        # 6f. customer.subscription.deleted -> canceled (is_pro=False)
        assert post_event(
            {
                "id": "evt_sub_del",
                "type": "customer.subscription.deleted",
                "data": {
                    "object": {
                        "id": "sub_life_1",
                        "customer": "cus_life_1",
                        "status": "canceled",
                        "canceled_at": 1705000000,
                    }
                },
            }
        ).status_code == 200
        st = client.get("/api/billing/status").json()
        assert st["tier"] == "free"
        assert st["is_pro"] is False
        assert st["subscription"]["status"] == "canceled"

        # 6g. Unknown event type -> 200 ignored
        r_ign = post_event(
            {
                "id": "evt_unknown_1",
                "type": "payment_method.attached",
                "data": {"object": {"id": "pm_1"}},
            }
        )
        assert r_ign.status_code == 200
        assert r_ign.json() == {"received": True, "ignored": True}


# 7. Entitlement Dependency (require_pro_plan)
def test_require_pro_plan_dependency(billing_env, monkeypatch):
    gate_app = FastAPI()

    @gate_app.get("/api/_test_pro_gate")
    def _pro_gate(user=Depends(require_pro_plan)):
        return {"ok": True, "user_id": user.id if user else None}

    with TestClient(app) as client:
        uid, _csrf = _register_and_login(client)
        cookies = dict(client.cookies)

    with TestClient(gate_app, cookies=cookies) as gate_client:
        # Free user -> 402
        assert gate_client.get("/api/_test_pro_gate").status_code == 402

        # Active user -> 200
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id,
                                           stripe_price_id, plan_code, status)
                VALUES (?, 'cus_gate', 'sub_gate', 'price_monthly_123', 'pro_monthly', 'active')
                """,
                (uid,),
            )
        assert gate_client.get("/api/_test_pro_gate").status_code == 200

        # Billing disabled -> no-op (200 even without active subscription)
        with get_conn() as conn:
            conn.execute("UPDATE subscriptions SET status = 'canceled' WHERE user_id = ?", (uid,))
        monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
        assert gate_client.get("/api/_test_pro_gate").status_code == 200


# 8. Non-Destructive Migration Test (SQLite v7 -> v8)
def test_sqlite_v7_to_v8_migration_preserves_users(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy_v7.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, color TEXT NOT NULL DEFAULT '#64748b', monthly_budget INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE subcategories (id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER NOT NULL, name TEXT NOT NULL);
        CREATE TABLE rules (id INTEGER PRIMARY KEY AUTOINCREMENT, pattern TEXT NOT NULL, match_type TEXT NOT NULL DEFAULT 'contains', titular_filter TEXT NOT NULL DEFAULT 'all', tx_type TEXT NOT NULL DEFAULT 'gasto', category_id INTEGER, subcategory_id INTEGER, third_party_name TEXT, min_amount INTEGER, max_amount INTEGER, priority INTEGER NOT NULL DEFAULT 10, exclude_from_summary INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE credit_cards (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, bank TEXT NOT NULL DEFAULT 'Falabella', last4 TEXT, credit_limit INTEGER NOT NULL DEFAULT 0, billing_day INTEGER, due_day INTEGER, color TEXT NOT NULL DEFAULT '#ef4444', is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE uploads (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, account_type TEXT NOT NULL DEFAULT 'credit_cmr', credit_card_id INTEGER, statement_date TEXT, next_billing_date TEXT, billing_cycle TEXT, card_last4 TEXT, account_number TEXT, saldo_disponible INTEGER, total_rows INTEGER NOT NULL DEFAULT 0, inserted_rows INTEGER NOT NULL DEFAULT 0, updated_rows INTEGER NOT NULL DEFAULT 0, skipped_rows INTEGER NOT NULL DEFAULT 0, uploaded_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT NOT NULL UNIQUE, occurrence_index INTEGER NOT NULL DEFAULT 1, account_type TEXT NOT NULL DEFAULT 'credit_cmr', purchase_date TEXT NOT NULL, purchase_month TEXT NOT NULL, billing_cycle TEXT NOT NULL, description_raw TEXT NOT NULL, description_clean TEXT NOT NULL, titular_adicional TEXT NOT NULL DEFAULT 'Titular', monto INTEGER NOT NULL, saldo INTEGER, is_income INTEGER NOT NULL DEFAULT 0, cuotas_pendientes INTEGER NOT NULL DEFAULT 0, valor_cuota INTEGER NOT NULL, tx_type TEXT NOT NULL DEFAULT 'gasto', category_id INTEGER, subcategory_id INTEGER, third_party_name TEXT, notes TEXT, exclude_from_summary INTEGER NOT NULL DEFAULT 0, categorized_by TEXT NOT NULL DEFAULT 'uncategorized', rule_id INTEGER, upload_id INTEGER, credit_card_id INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now')), updated_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE fixed_expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, entry_type TEXT NOT NULL DEFAULT 'expense', is_active INTEGER NOT NULL DEFAULT 1, active_months TEXT, notes TEXT);
        CREATE TABLE pending_items (id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, name TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, direction TEXT NOT NULL DEFAULT 'payable', is_done INTEGER NOT NULL DEFAULT 0, settled_month TEXT, notes TEXT);
        CREATE TABLE projection_partner_incomes (month TEXT PRIMARY KEY, amount INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE monthly_category_budgets (month TEXT NOT NULL, category_id INTEGER NOT NULL, budget INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (month, category_id));
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, display_name TEXT, is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')), updated_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE refresh_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, family_id TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')), user_agent TEXT, ip_address TEXT);
        INSERT INTO users (id, email, password_hash, display_name) VALUES ('u-v7-1', 'v7@example.com', 'hash', 'V7 User');
        PRAGMA user_version = 7;
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")

    with TestClient(app):
        pass

    check = sqlite3.connect(str(db_path))
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] >= 9
        cols = {r[1] for r in check.execute("PRAGMA table_info(users)").fetchall()}
        assert "stripe_customer_id" in cols
        user_row = check.execute("SELECT id, email, stripe_customer_id FROM users WHERE id = 'u-v7-1'").fetchone()
        assert user_row == ("u-v7-1", "v7@example.com", None)

        tables = {
            r[0]
            for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "subscriptions" in tables
        assert "stripe_webhook_events" in tables

        indexes = {
            r[0]
            for r in check.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_users_stripe_customer_id" in indexes
        assert "idx_subscriptions_user_id" in indexes
        assert "idx_subscriptions_customer_id" in indexes
        assert "idx_subscriptions_status" in indexes
    finally:
        check.close()


def _post_signed(client: TestClient, evt: dict):
    body = json.dumps(evt).encode("utf-8")
    sig = _sign_stripe_payload(body, "whsec_test_secret_1234567890")
    return client.post("/api/billing/webhook", content=body, headers={"Stripe-Signature": sig})


def test_webhook_concurrent_processing_is_not_reprocessed(billing_env):
    evt = {"id": "evt_conc_1", "type": "ping", "data": {"object": {}}}
    with TestClient(app) as client:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO stripe_webhook_events (event_id, event_type, status, payload_hash) "
                "VALUES ('evt_conc_1', 'ping', 'processing', 'x')"
            )
        # Fresh 'processing' event -> another worker owns it
        assert _post_signed(client, evt).status_code == 409

        # Stale 'processing' event can be reclaimed
        with get_conn() as conn:
            conn.execute(
                "UPDATE stripe_webhook_events SET received_at = '2000-01-01 00:00:00' WHERE event_id = 'evt_conc_1'"
            )
        assert _post_signed(client, evt).status_code == 200
        assert _post_signed(client, evt).json().get("duplicate") is True


def test_trial_only_for_first_subscription(billing_env, monkeypatch):
    monkeypatch.setenv("STRIPE_TRIAL_DAYS", "7")
    fake = _FakeStripeClient()
    monkeypatch.setattr("app.billing.get_stripe_client", lambda: fake)
    with TestClient(app) as client:
        uid, csrf = _register_and_login(client)
        hdr = {"X-CSRF-Token": csrf}
        assert client.post("/api/billing/checkout-session", json={"plan_code": "pro_monthly"}, headers=hdr).status_code == 200
        assert fake.checkout_calls[-1]["subscription_data"]["trial_period_days"] == 7

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, "
                "stripe_price_id, plan_code, status) "
                "VALUES (?, 'cus_test_001', 'sub_old', 'price_monthly_123', 'pro_monthly', 'canceled')",
                (uid,),
            )
        assert client.post("/api/billing/checkout-session", json={"plan_code": "pro_monthly"}, headers=hdr).status_code == 200
        assert "trial_period_days" not in fake.checkout_calls[-1]["subscription_data"]


def test_resolve_user_skips_rls_subscription_lookup_in_postgres():
    from app.billing import _resolve_user_id_from_stripe

    class _Conn:
        is_postgres = True

        def execute(self, *a, **k):
            raise AssertionError("subscriptions must not be queried via system connection in PG")

    assert _resolve_user_id_from_stripe(_Conn(), None, subscription_id="sub_x") is None


def test_billing_config_exposes_pricing_trial_and_entitlements(billing_env, monkeypatch):
    monkeypatch.setenv("STRIPE_TRIAL_DAYS", "14")
    monkeypatch.setenv("STRIPE_BILLING_CURRENCY", "CLP")
    monkeypatch.setenv("STRIPE_PRICE_PRO_MONTHLY_AMOUNT", "4990")
    monkeypatch.setenv("STRIPE_PRICE_PRO_YEARLY_AMOUNT", "49900")
    with TestClient(app) as client:
        res = client.get("/api/billing/config")
        assert res.status_code == 200
        body = res.json()
        assert body["billing_enabled"] is True
        assert body["trial_days"] == 14
        assert isinstance(body["entitlements"], list) and len(body["entitlements"]) >= 4
        by_code = {p["code"]: p for p in body["plans"]}
        assert by_code["pro_monthly"]["amount"] == 4990
        assert by_code["pro_monthly"]["currency"] == "CLP"
        assert "$4.990 CLP/mes" in by_code["pro_monthly"]["display_price"]
        assert by_code["pro_yearly"]["amount"] == 49900
        assert by_code["pro_yearly"]["savings_pct"] == 17


def test_pro_gates_and_free_account_limits(billing_env):
    with TestClient(app) as client:
        uid, csrf = _register_and_login(client)
        hdr = {"X-CSRF-Token": csrf}

        # Free user is blocked on Pro-only AI and What-If endpoints
        r_brief = client.post("/api/ai/dashboard-brief", json={}, headers=hdr)
        assert r_brief.status_code == 402
        r_query = client.post("/api/ai/query", json={"prompt": "Resumen de gastos"}, headers=hdr)
        assert r_query.status_code == 402
        r_sim = client.post("/api/projections/simulate", json={"months_ahead": 6}, headers=hdr)
        assert r_sim.status_code == 402

        # Free user can have 1 active credit card, but creating a 2nd fails with 402
        r_cards = client.get("/api/credit-cards?active_only=true")
        assert r_cards.status_code == 200
        if len(r_cards.json()) == 0:
            c1 = client.post("/api/credit-cards", json={"name": "Tarjeta 1", "bank": "Falabella"}, headers=hdr)
            assert c1.status_code == 201
        c2 = client.post("/api/credit-cards", json={"name": "Tarjeta 2", "bank": "Santander"}, headers=hdr)
        assert c2.status_code == 402

        # Creating an inactive credit card is allowed, but activating it via PATCH fails with 402
        c_inactive = client.post(
            "/api/credit-cards",
            json={"name": "Tarjeta Inactiva", "bank": "BCI", "is_active": False},
            headers=hdr,
        )
        assert c_inactive.status_code == 201
        c_inactive_id = c_inactive.json()["id"]
        c_reactivate = client.patch(
            f"/api/credit-cards/{c_inactive_id}",
            json={"is_active": True},
            headers=hdr,
        )
        assert c_reactivate.status_code == 402

        # Free user can have 1 active bank account, but creating a 2nd fails with 402
        r_bas = client.get("/api/bank-accounts?active_only=true")
        assert r_bas.status_code == 200
        if len(r_bas.json()) == 0:
            b1 = client.post("/api/bank-accounts", json={"name": "Cuenta 1", "bank": "Falabella"}, headers=hdr)
            assert b1.status_code == 201
        b2 = client.post("/api/bank-accounts", json={"name": "Cuenta 2", "bank": "BCI"}, headers=hdr)
        assert b2.status_code == 402

        # Creating an inactive bank account is allowed, but activating it via PATCH fails with 402
        b_inactive = client.post(
            "/api/bank-accounts",
            json={"name": "Cuenta Inactiva", "bank": "Santander", "is_active": False},
            headers=hdr,
        )
        assert b_inactive.status_code == 201
        b_inactive_id = b_inactive.json()["id"]
        b_reactivate = client.patch(
            f"/api/bank-accounts/{b_inactive_id}",
            json={"is_active": True},
            headers=hdr,
        )
        assert b_reactivate.status_code == 402

        # Upgrading to Pro removes the limits
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO subscriptions (user_id, stripe_customer_id, stripe_subscription_id, "
                "stripe_price_id, plan_code, status) "
                "VALUES (?, 'cus_pro_121', 'sub_pro_121', 'price_monthly_123', 'pro_monthly', 'active')",
                (uid,),
            )

        st = client.get("/api/billing/status")
        assert st.status_code == 200
        assert st.json()["entitlements"]["ai_brief"] is True
        assert st.json()["entitlements"]["max_credit_cards"] is None

        c_reactivate_pro = client.patch(
            f"/api/credit-cards/{c_inactive_id}",
            json={"is_active": True},
            headers=hdr,
        )
        assert c_reactivate_pro.status_code == 200
        assert bool(c_reactivate_pro.json()["is_active"]) is True
        b_reactivate_pro = client.patch(
            f"/api/bank-accounts/{b_inactive_id}",
            json={"is_active": True},
            headers=hdr,
        )
        assert b_reactivate_pro.status_code == 200
        assert bool(b_reactivate_pro.json()["is_active"]) is True

        c2_pro = client.post("/api/credit-cards", json={"name": "Tarjeta 2 Pro", "bank": "Santander"}, headers=hdr)
        assert c2_pro.status_code == 201
        b2_pro = client.post("/api/bank-accounts", json={"name": "Cuenta 2 Pro", "bank": "BCI"}, headers=hdr)
        assert b2_pro.status_code == 201
        r_sim_pro = client.post("/api/projections/simulate", json={"months_ahead": 6}, headers=hdr)
        assert r_sim_pro.status_code == 200


def test_pro_gates_are_noop_when_billing_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "billing_off.db"))
    monkeypatch.setenv("GASTOS_BILLING_ENABLED", "0")
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")
    with TestClient(app) as client:
        r_sim = client.post("/api/projections/simulate", json={"months_ahead": 6})
        assert r_sim.status_code == 200
        c1 = client.post("/api/credit-cards", json={"name": "Card A", "bank": "Falabella"})
        c2 = client.post("/api/credit-cards", json={"name": "Card B", "bank": "BCI"})
        assert c1.status_code in (200, 201)
        assert c2.status_code in (200, 201)
