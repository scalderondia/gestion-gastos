from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
import sqlite3
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request
import stripe

from app.auth import AuthUser, get_optional_user, require_authenticated_user
from app.db_runtime import runtime_conn, system_conn

logger = logging.getLogger(__name__)

WEBHOOK_PROCESSING_TIMEOUT_MINUTES = 5
ENTITLED_STATUSES = frozenset({"active", "trialing"})

PLAN_CATALOG_META = (
    ("pro_monthly", "Pro Mensual", "month", "STRIPE_PRICE_PRO_MONTHLY", "STRIPE_PRICE_PRO_MONTHLY_AMOUNT", 4990),
    ("pro_yearly", "Pro Anual", "year", "STRIPE_PRICE_PRO_YEARLY", "STRIPE_PRICE_PRO_YEARLY_AMOUNT", 49900),
)

FREE_ACCOUNT_LIMITS = {
    "credit_cards": 1,
    "bank_accounts": 1,
}

PLAN_ENTITLEMENTS: list[dict[str, Any]] = [
    {"key": "credit_cards", "label": "Tarjetas de crédito activas", "free": "1 tarjeta", "pro": "Ilimitadas"},
    {"key": "bank_accounts", "label": "Cuentas bancarias activas", "free": "1 cuenta", "pro": "Ilimitadas"},
    {"key": "ai_brief", "label": "Briefing Ejecutivo IA y Consultas IA", "free": False, "pro": True},
    {"key": "what_if_simulator", "label": "Simulador What-If (cuotas y prepagos)", "free": False, "pro": True},
]


def _env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def is_billing_enabled() -> bool:
    return _env_flag("GASTOS_BILLING_ENABLED", "0")


def get_stripe_secret_key() -> str:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def get_stripe_webhook_secret() -> str:
    return os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()


def get_app_base_url() -> str:
    raw = os.environ.get("APP_BASE_URL", "http://localhost:8000").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment:
        raise RuntimeError("APP_BASE_URL must be a valid http:// or https:// base URL")
    return raw


def get_trial_days() -> int:
    raw = os.environ.get("STRIPE_TRIAL_DAYS", "0").strip() or "0"
    try:
        days = int(raw)
    except ValueError as exc:
        raise RuntimeError("STRIPE_TRIAL_DAYS must be an integer between 0 and 30") from exc
    if days < 0 or days > 30:
        raise RuntimeError("STRIPE_TRIAL_DAYS must be between 0 and 30")
    return days


def get_price_id(plan_code: str) -> str:
    for code, _name, _interval, env_var, _amt_env, _amt_default in PLAN_CATALOG_META:
        if code == plan_code:
            return os.environ.get(env_var, "").strip()
    return ""


def get_billing_currency() -> str:
    return (os.environ.get("STRIPE_BILLING_CURRENCY", "CLP").strip() or "CLP").upper()


def _get_plan_amount(amt_env: str, default_amount: int) -> int:
    raw = os.environ.get(amt_env, "").strip()
    if not raw:
        return default_amount
    try:
        val = int(raw)
        return val if val >= 0 else default_amount
    except ValueError:
        return default_amount


def _format_display_price(amount: int | None, currency: str, interval: str) -> str | None:
    if amount is None:
        return None
    suffix = "/año" if interval == "year" else "/mes"
    if currency == "CLP":
        formatted = f"${amount:,}".replace(",", ".")
        return f"{formatted} {currency}{suffix}"
    return f"{currency} {amount:,}{suffix}"


def get_plan_catalog() -> list[dict[str, Any]]:
    currency = get_billing_currency()
    amounts_by_code = {
        code: _get_plan_amount(amt_env, default_amt)
        for code, _name, _interval, _env_var, amt_env, default_amt in PLAN_CATALOG_META
    }
    monthly_amt = amounts_by_code.get("pro_monthly", 0)
    catalog: list[dict[str, Any]] = []
    for code, name, interval, env_var, _amt_env, _default_amt in PLAN_CATALOG_META:
        amount = amounts_by_code[code]
        savings_pct: int | None = None
        if code == "pro_yearly" and monthly_amt > 0 and amount > 0:
            annualized = monthly_amt * 12
            if amount < annualized:
                savings_pct = round((1 - (amount / annualized)) * 100)
        catalog.append(
            {
                "code": code,
                "name": name,
                "interval": interval,
                "configured": bool(os.environ.get(env_var, "").strip()),
                "amount": amount,
                "currency": currency,
                "display_price": _format_display_price(amount, currency, interval),
                "savings_pct": savings_pct,
            }
        )
    return catalog


def get_user_entitlements(is_pro: bool) -> dict[str, Any]:
    if is_pro:
        return {
            "max_credit_cards": None,
            "max_bank_accounts": None,
            "ai_brief": True,
            "what_if_simulator": True,
        }
    return {
        "max_credit_cards": FREE_ACCOUNT_LIMITS["credit_cards"],
        "max_bank_accounts": FREE_ACCOUNT_LIMITS["bank_accounts"],
        "ai_brief": False,
        "what_if_simulator": False,
    }


def enforce_free_account_limit(conn: sqlite3.Connection, user_id: str | None, resource: str) -> None:
    """Enforce Free-tier active account/card limits (no-op when billing is disabled)."""
    if not is_billing_enabled() or not user_id:
        return
    if resource not in FREE_ACCOUNT_LIMITS:
        return
    if is_pro_user(conn, user_id):
        return
    limit = FREE_ACCOUNT_LIMITS[resource]
    if resource == "credit_cards":
        table = "credit_cards"
        msg = f"El plan Gratuito permite hasta {limit} tarjeta de crédito activa. Mejora a Pro para tarjetas ilimitadas."
    else:
        table = "bank_accounts"
        msg = f"El plan Gratuito permite hasta {limit} cuenta bancaria activa. Mejora a Pro para cuentas ilimitadas."
    row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table} WHERE is_active = TRUE").fetchone()
    count = int(row["cnt"] if row else 0)
    if count >= limit:
        raise HTTPException(status_code=402, detail=msg)


def resolve_plan_code(price_id: str | None) -> str:
    if not price_id:
        return "unknown"
    for code, _name, _interval, env_var, _amt_env, _amt_default in PLAN_CATALOG_META:
        configured = os.environ.get(env_var, "").strip()
        if configured and configured == price_id:
            return code
    return "unknown"


def validate_billing_config() -> None:
    """Fail closed at startup if billing is enabled without valid Stripe settings."""
    if not is_billing_enabled():
        return

    secret_key = get_stripe_secret_key()
    if not secret_key or not (secret_key.startswith("sk_") or secret_key.startswith("rk_")):
        raise RuntimeError(
            "STRIPE_SECRET_KEY must be set to a valid Stripe key when GASTOS_BILLING_ENABLED=1"
        )

    webhook_secret = get_stripe_webhook_secret()
    if not webhook_secret or not webhook_secret.startswith("whsec_"):
        raise RuntimeError(
            "STRIPE_WEBHOOK_SECRET must be set to a valid whsec_ secret when GASTOS_BILLING_ENABLED=1"
        )

    monthly_price = get_price_id("pro_monthly")
    if not monthly_price or not monthly_price.startswith("price_"):
        raise RuntimeError(
            "STRIPE_PRICE_PRO_MONTHLY must be set to a valid price_ ID when GASTOS_BILLING_ENABLED=1"
        )

    yearly_price = get_price_id("pro_yearly")
    if yearly_price and not yearly_price.startswith("price_"):
        raise RuntimeError("STRIPE_PRICE_PRO_YEARLY must be a valid price_ ID if configured")

    get_app_base_url()
    get_trial_days()


def get_stripe_client() -> stripe.StripeClient:
    return stripe.StripeClient(api_key=get_stripe_secret_key())


class BillingPurgeError(RuntimeError):
    """Raised when canceling active Stripe subscriptions fails during account purge."""


def cancel_subscriptions_for_purge(
    subscription_ids: list[str],
    *,
    user_id: str,
    client: stripe.StripeClient | None = None,
) -> int:
    """Cancel active Stripe subscriptions idempotently before purging an account."""
    unique_ids = list(dict.fromkeys(s.strip() for s in subscription_ids if s and s.strip()))
    if not unique_ids or not is_billing_enabled():
        return 0

    stripe_client = client or get_stripe_client()
    canceled_count = 0
    for sub_id in unique_ids:
        try:
            stripe_client.subscriptions.cancel(
                sub_id,
                options={"idempotency_key": f"purge_cancel_sub:{user_id}:{sub_id}"},
            )
            canceled_count += 1
        except stripe.InvalidRequestError as exc:
            msg = str(exc).lower()
            if getattr(exc, "code", None) == "resource_missing" or "no such subscription" in msg or "already canceled" in msg:
                logger.info("stripe_subscription_already_absent sub_id=%s", sub_id)
                continue
            logger.warning("stripe_purge_cancel_invalid_request sub_id=%s err=%s", sub_id, exc)
            raise BillingPurgeError(f"Error al cancelar suscripción {sub_id} en Stripe") from exc
        except stripe.StripeError as exc:
            logger.warning("stripe_purge_cancel_failed sub_id=%s err=%s", sub_id, exc)
            raise BillingPurgeError(f"Error al cancelar suscripción {sub_id} en Stripe") from exc

    return canceled_count


def _ts_to_iso(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
    if isinstance(value, str):
        return value
    return str(value)


def _obj_get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def get_user_subscription(conn: sqlite3.Connection, user_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id,
               plan_code, status, current_period_start, current_period_end,
               cancel_at_period_end, canceled_at, trial_end, created_at, updated_at
        FROM subscriptions
        WHERE user_id = ?
        ORDER BY CASE status
            WHEN 'active' THEN 0
            WHEN 'trialing' THEN 1
            WHEN 'past_due' THEN 2
            ELSE 3
        END, updated_at DESC, id DESC
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    if not row:
        return None
    return dict(row)


def is_pro_user(conn: sqlite3.Connection, user_id: str) -> bool:
    sub = get_user_subscription(conn, user_id)
    return sub is not None and sub["status"] in ENTITLED_STATUSES


def get_user_billing_status(conn: sqlite3.Connection, user_id: str) -> dict[str, Any]:
    user_row = conn.execute(
        "SELECT stripe_customer_id FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    can_manage = bool(user_row and user_row["stripe_customer_id"])
    sub = get_user_subscription(conn, user_id)
    is_pro = sub is not None and sub["status"] in ENTITLED_STATUSES
    sub_out = (
        {
            "plan_code": sub["plan_code"],
            "status": sub["status"],
            "current_period_start": sub["current_period_start"],
            "current_period_end": sub["current_period_end"],
            "cancel_at_period_end": bool(sub["cancel_at_period_end"]),
            "canceled_at": sub["canceled_at"],
            "trial_end": sub["trial_end"],
        }
        if sub
        else None
    )
    return {
        "billing_enabled": is_billing_enabled(),
        "tier": "pro" if is_pro else "free",
        "is_pro": is_pro,
        "can_manage_billing": can_manage,
        "subscription": sub_out,
        "entitlements": get_user_entitlements(is_pro),
    }


def require_pro_plan(request: Request) -> AuthUser | None:
    """Reusable FastAPI dependency to gate Pro-only features."""
    if not is_billing_enabled():
        return get_optional_user(request)
    user = require_authenticated_user(request)
    with runtime_conn(user.id) as conn:
        if not is_pro_user(conn, user.id):
            raise HTTPException(status_code=402, detail="Requiere suscripción Pro activa")
    return user


def get_or_create_stripe_customer(
    conn: sqlite3.Connection, user: AuthUser, client: stripe.StripeClient
) -> str:
    row = conn.execute(
        "SELECT stripe_customer_id FROM users WHERE id = ?",
        (user.id,),
    ).fetchone()
    if row and row["stripe_customer_id"]:
        return row["stripe_customer_id"]

    try:
        customer = client.customers.create(
            params={
                "email": user.email,
                "name": user.display_name or user.email,
                "metadata": {"user_id": user.id},
            },
            options={"idempotency_key": f"create_customer:{user.id}"},
        )
    except stripe.StripeError as exc:
        logger.warning("Stripe customer creation failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Error al comunicarse con el proveedor de pagos"
        ) from exc

    customer_id = _obj_get(customer, "id")
    if not customer_id:
        raise HTTPException(status_code=502, detail="Respuesta inválida del proveedor de pagos")

    conn.execute(
        "UPDATE users SET stripe_customer_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (customer_id, user.id),
    )
    return customer_id


def create_checkout_session_for_user(
    conn: sqlite3.Connection,
    user: AuthUser,
    plan_code: str,
    client: stripe.StripeClient | None = None,
) -> tuple[str, str]:
    existing_sub = get_user_subscription(conn, user.id)
    if existing_sub and existing_sub["status"] in ENTITLED_STATUSES:
        raise HTTPException(
            status_code=409,
            detail="Ya tienes una suscripción activa. Usa el portal de facturación para gestionarla.",
        )

    price_id = get_price_id(plan_code)
    if not price_id:
        raise HTTPException(status_code=400, detail="Plan de suscripción no configurado")

    stripe_client = client or get_stripe_client()
    customer_id = get_or_create_stripe_customer(conn, user, stripe_client)
    base_url = get_app_base_url()
    trial_days = get_trial_days()

    sub_data: dict[str, Any] = {"metadata": {"user_id": user.id, "plan_code": plan_code}}
    # Trial only for users who never had a subscription (anti trial-abuse).
    if trial_days > 0 and existing_sub is None:
        sub_data["trial_period_days"] = trial_days

    try:
        session = stripe_client.checkout.sessions.create(
            params={
                "mode": "subscription",
                "customer": customer_id,
                "line_items": [{"price": price_id, "quantity": 1}],
                "client_reference_id": user.id,
                "metadata": {"user_id": user.id, "plan_code": plan_code},
                "subscription_data": sub_data,
                "allow_promotion_codes": True,
                "success_url": f"{base_url}/?billing=success&session_id={{CHECKOUT_SESSION_ID}}",
                "cancel_url": f"{base_url}/?billing=canceled",
            }
        )
    except stripe.StripeError as exc:
        logger.warning("Stripe checkout session creation failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Error al iniciar el proceso de pago con Stripe"
        ) from exc

    checkout_url = _obj_get(session, "url")
    session_id = _obj_get(session, "id")
    if not checkout_url or not session_id:
        raise HTTPException(status_code=502, detail="Respuesta inválida del proveedor de pagos")
    return checkout_url, session_id


def create_portal_session_for_user(
    conn: sqlite3.Connection,
    user: AuthUser,
    client: stripe.StripeClient | None = None,
) -> str:
    row = conn.execute(
        "SELECT stripe_customer_id FROM users WHERE id = ?",
        (user.id,),
    ).fetchone()
    customer_id = row["stripe_customer_id"] if row else None
    if not customer_id:
        raise HTTPException(status_code=400, detail="No tienes un perfil de facturación activo aún.")

    stripe_client = client or get_stripe_client()
    base_url = get_app_base_url()

    try:
        session = stripe_client.billing_portal.sessions.create(
            params={
                "customer": customer_id,
                "return_url": f"{base_url}/?tab=settings",
            }
        )
    except stripe.StripeError as exc:
        logger.warning("Stripe portal session creation failed for user %s: %s", user.id, type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Error al abrir el portal de facturación"
        ) from exc

    portal_url = _obj_get(session, "url")
    if not portal_url:
        raise HTTPException(status_code=502, detail="Respuesta inválida del proveedor de pagos")
    return portal_url


def _resolve_user_id_from_stripe(
    conn: sqlite3.Connection,
    customer_id: str | None,
    metadata: dict[str, Any] | None = None,
    client_reference_id: str | None = None,
    subscription_id: str | None = None,
) -> str | None:
    if client_reference_id:
        row = conn.execute("SELECT id FROM users WHERE id = ?", (client_reference_id,)).fetchone()
        if row:
            return row["id"]
    if metadata and metadata.get("user_id"):
        row = conn.execute("SELECT id FROM users WHERE id = ?", (str(metadata["user_id"]),)).fetchone()
        if row:
            return row["id"]
    if customer_id:
        row = conn.execute(
            "SELECT id FROM users WHERE stripe_customer_id = ?", (customer_id,)
        ).fetchone()
        if row:
            return row["id"]
    # subscriptions is RLS-protected: a system connection (no tenant) sees no rows in PG.
    if subscription_id and not getattr(conn, "is_postgres", False):
        row = conn.execute(
            "SELECT user_id FROM subscriptions WHERE stripe_subscription_id = ?",
            (subscription_id,),
        ).fetchone()
        if row:
            return row["user_id"]
    return None


def _extract_price_id(sub_obj: Any) -> str:
    items = _obj_get(sub_obj, "items")
    data = _obj_get(items, "data", []) if items is not None else []
    if data:
        first_item = data[0]
        price = _obj_get(first_item, "price")
        price_id = _obj_get(price, "id")
        if price_id:
            return str(price_id)
    plan = _obj_get(sub_obj, "plan")
    plan_id = _obj_get(plan, "id")
    return str(plan_id) if plan_id else ""


def _upsert_subscription_from_object(
    conn: sqlite3.Connection, sub_obj: Any, fallback_user_id: str | None = None
) -> None:
    sub_id = _obj_get(sub_obj, "id")
    customer_id = _obj_get(sub_obj, "customer")
    metadata = _obj_get(sub_obj, "metadata") or {}
    user_id = _resolve_user_id_from_stripe(conn, customer_id, metadata) or fallback_user_id
    if not user_id or not sub_id or not customer_id:
        logger.warning("Cannot resolve user/subscription for Stripe sub %s", sub_id)
        return

    conn.execute(
        "UPDATE users SET stripe_customer_id = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND (stripe_customer_id IS NULL OR stripe_customer_id = '')",
        (customer_id, user_id),
    )

    price_id = _extract_price_id(sub_obj)
    plan_code = resolve_plan_code(price_id)
    if plan_code == "unknown" and isinstance(metadata, dict) and metadata.get("plan_code"):
        plan_code = str(metadata["plan_code"])

    status = str(_obj_get(sub_obj, "status", "incomplete"))
    current_period_start = _ts_to_iso(_obj_get(sub_obj, "current_period_start"))
    current_period_end = _ts_to_iso(_obj_get(sub_obj, "current_period_end"))
    cancel_at_period_end = bool(_obj_get(sub_obj, "cancel_at_period_end", False))
    canceled_at = _ts_to_iso(_obj_get(sub_obj, "canceled_at"))
    trial_end = _ts_to_iso(_obj_get(sub_obj, "trial_end"))

    conn.execute(
        """
        INSERT INTO subscriptions (
            user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id,
            plan_code, status, current_period_start, current_period_end,
            cancel_at_period_end, canceled_at, trial_end, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT(stripe_subscription_id) DO UPDATE SET
            user_id = excluded.user_id,
            stripe_customer_id = excluded.stripe_customer_id,
            stripe_price_id = CASE
                WHEN excluded.stripe_price_id != '' THEN excluded.stripe_price_id
                ELSE subscriptions.stripe_price_id
            END,
            plan_code = CASE
                WHEN excluded.plan_code != 'unknown' THEN excluded.plan_code
                ELSE subscriptions.plan_code
            END,
            status = excluded.status,
            current_period_start = COALESCE(excluded.current_period_start, subscriptions.current_period_start),
            current_period_end = COALESCE(excluded.current_period_end, subscriptions.current_period_end),
            cancel_at_period_end = excluded.cancel_at_period_end,
            canceled_at = COALESCE(excluded.canceled_at, subscriptions.canceled_at),
            trial_end = COALESCE(excluded.trial_end, subscriptions.trial_end),
            updated_at = CURRENT_TIMESTAMP
        """,
        (
            user_id,
            customer_id,
            sub_id,
            price_id,
            plan_code,
            status,
            current_period_start,
            current_period_end,
            cancel_at_period_end,
            canceled_at,
            trial_end,
        ),
    )


def _handle_checkout_session_completed(conn: sqlite3.Connection, session_obj: Any) -> None:
    customer_id = _obj_get(session_obj, "customer")
    metadata = _obj_get(session_obj, "metadata") or {}
    client_ref = _obj_get(session_obj, "client_reference_id")
    user_id = _resolve_user_id_from_stripe(conn, customer_id, metadata, client_ref)
    if user_id and customer_id:
        conn.execute(
            "UPDATE users SET stripe_customer_id = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND (stripe_customer_id IS NULL OR stripe_customer_id = '')",
            (customer_id, user_id),
        )

    sub_id = _obj_get(session_obj, "subscription")
    mode = _obj_get(session_obj, "mode")
    if mode == "subscription" and sub_id and user_id and customer_id:
        plan_code = str(metadata.get("plan_code", "unknown")) if isinstance(metadata, dict) else "unknown"
        price_id = get_price_id(plan_code) if plan_code != "unknown" else ""
        conn.execute(
            """
            INSERT INTO subscriptions (
                user_id, stripe_customer_id, stripe_subscription_id, stripe_price_id,
                plan_code, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'active', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT(stripe_subscription_id) DO NOTHING
            """,
            (user_id, customer_id, sub_id, price_id, plan_code),
        )


def _handle_subscription_deleted(conn: sqlite3.Connection, sub_obj: Any) -> None:
    sub_id = _obj_get(sub_obj, "id")
    if not sub_id:
        return
    canceled_at = _ts_to_iso(_obj_get(sub_obj, "canceled_at")) or datetime.now(timezone.utc).isoformat()
    existing = conn.execute(
        "SELECT id FROM subscriptions WHERE stripe_subscription_id = ?", (sub_id,)
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE subscriptions
            SET status = 'canceled',
                cancel_at_period_end = FALSE,
                canceled_at = COALESCE(?, canceled_at, CURRENT_TIMESTAMP),
                updated_at = CURRENT_TIMESTAMP
            WHERE stripe_subscription_id = ?
            """,
            (canceled_at, sub_id),
        )
    else:
        _upsert_subscription_from_object(conn, sub_obj)
        conn.execute(
            """
            UPDATE subscriptions
            SET status = 'canceled',
                cancel_at_period_end = FALSE,
                canceled_at = COALESCE(?, canceled_at, CURRENT_TIMESTAMP),
                updated_at = CURRENT_TIMESTAMP
            WHERE stripe_subscription_id = ?
            """,
            (canceled_at, sub_id),
        )


def _handle_invoice_payment_succeeded(conn: sqlite3.Connection, invoice_obj: Any) -> None:
    sub_id = _obj_get(invoice_obj, "subscription")
    if not sub_id:
        return
    period_end = None
    lines = _obj_get(_obj_get(invoice_obj, "lines"), "data", [])
    if lines:
        period = _obj_get(lines[0], "period")
        period_end = _ts_to_iso(_obj_get(period, "end"))

    conn.execute(
        """
        UPDATE subscriptions
        SET status = CASE WHEN status IN ('past_due', 'incomplete') THEN 'active' ELSE status END,
            current_period_end = COALESCE(?, current_period_end),
            updated_at = CURRENT_TIMESTAMP
        WHERE stripe_subscription_id = ?
        """,
        (period_end, sub_id),
    )


def _handle_invoice_payment_failed(conn: sqlite3.Connection, invoice_obj: Any) -> None:
    sub_id = _obj_get(invoice_obj, "subscription")
    if not sub_id:
        return
    conn.execute(
        """
        UPDATE subscriptions
        SET status = 'past_due',
            updated_at = CURRENT_TIMESTAMP
        WHERE stripe_subscription_id = ?
        """,
        (sub_id,),
    )


def process_stripe_webhook(payload: bytes, sig_header: str | None) -> dict[str, Any]:
    webhook_secret = get_stripe_webhook_secret()
    if not is_billing_enabled() or not webhook_secret:
        raise HTTPException(status_code=503, detail="Facturación no habilitada")

    if not sig_header:
        raise HTTPException(status_code=400, detail="Falta cabecera Stripe-Signature")

    try:
        event = stripe.Webhook.construct_event(
            payload=payload,
            sig_header=sig_header,
            secret=webhook_secret,
        )
    except (ValueError, stripe.SignatureVerificationError) as exc:
        logger.warning("Invalid Stripe webhook signature/payload: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="Firma de webhook inválida") from exc

    event_id = str(_obj_get(event, "id"))
    event_type = str(_obj_get(event, "type"))
    data_obj = _obj_get(_obj_get(event, "data"), "object")
    payload_hash = hashlib.sha256(payload).hexdigest()

    with system_conn() as conn:
        inserted = conn.execute(
            """
            INSERT INTO stripe_webhook_events (event_id, event_type, status, payload_hash)
            VALUES (?, ?, 'processing', ?)
            ON CONFLICT(event_id) DO NOTHING
            """,
            (event_id, event_type, payload_hash),
        ).rowcount
        if not inserted:
            # Atomic claim: only retry failed events or stale 'processing' ones.
            stale_cutoff = (
                datetime.now(timezone.utc) - timedelta(minutes=WEBHOOK_PROCESSING_TIMEOUT_MINUTES)
            ).strftime("%Y-%m-%d %H:%M:%S")
            claimed = conn.execute(
                """
                UPDATE stripe_webhook_events
                SET status = 'processing', payload_hash = ?, error_message = NULL,
                    received_at = CURRENT_TIMESTAMP
                WHERE event_id = ?
                  AND (status = 'failed' OR (status = 'processing' AND received_at < ?))
                """,
                (payload_hash, event_id, stale_cutoff),
            ).rowcount
            if not claimed:
                current = conn.execute(
                    "SELECT status FROM stripe_webhook_events WHERE event_id = ?", (event_id,)
                ).fetchone()
                if current and current["status"] == "processed":
                    return {"received": True, "duplicate": True}
                raise HTTPException(status_code=409, detail="Evento de webhook en procesamiento")

    handled_events = {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "invoice.payment_succeeded",
        "invoice.payment_failed",
    }
    ignored = event_type not in handled_events
    try:
        if not ignored:
            with system_conn() as sys_conn:
                customer_id = _obj_get(data_obj, "customer")
                metadata = _obj_get(data_obj, "metadata") or {}
                client_ref = (
                    _obj_get(data_obj, "client_reference_id")
                    if event_type == "checkout.session.completed"
                    else None
                )
                sub_id = (
                    _obj_get(data_obj, "subscription")
                    if event_type.startswith("invoice.")
                    else _obj_get(data_obj, "id")
                )
                user_id = _resolve_user_id_from_stripe(
                    sys_conn, customer_id, metadata, client_ref, subscription_id=sub_id
                )

            if not user_id:
                logger.warning("Cannot resolve user_id for Stripe webhook event %s (%s)", event_id, event_type)
                ignored = True
            else:
                with runtime_conn(user_id) as conn:
                    if event_type == "checkout.session.completed":
                        _handle_checkout_session_completed(conn, data_obj)
                    elif event_type in {"customer.subscription.created", "customer.subscription.updated"}:
                        _upsert_subscription_from_object(conn, data_obj)
                    elif event_type == "customer.subscription.deleted":
                        _handle_subscription_deleted(conn, data_obj)
                    elif event_type == "invoice.payment_succeeded":
                        _handle_invoice_payment_succeeded(conn, data_obj)
                    elif event_type == "invoice.payment_failed":
                        _handle_invoice_payment_failed(conn, data_obj)

        with system_conn() as conn:
            conn.execute(
                """
                UPDATE stripe_webhook_events
                SET status = 'processed', processed_at = CURRENT_TIMESTAMP, error_message = NULL
                WHERE event_id = ?
                """,
                (event_id,),
            )
    except Exception as exc:
        logger.exception("Error processing Stripe webhook event %s (%s)", event_id, event_type)
        with system_conn() as err_conn:
            err_conn.execute(
                """
                UPDATE stripe_webhook_events
                SET status = 'failed', error_message = ?
                WHERE event_id = ?
                """,
                (str(exc)[:500], event_id),
            )
        raise HTTPException(status_code=500, detail="Error procesando evento de webhook") from exc

    if ignored:
        return {"received": True, "ignored": True}
    return {"received": True}
