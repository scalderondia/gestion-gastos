from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.auth import AuthUser, rate_limiter, require_authenticated_user
from app.billing import (
    PLAN_ENTITLEMENTS,
    create_checkout_session_for_user,
    create_portal_session_for_user,
    get_plan_catalog,
    get_trial_days,
    get_user_billing_status,
    is_billing_enabled,
    process_stripe_webhook,
)
from app.db_runtime import runtime_conn
from app.schemas import (
    BillingCheckoutRequest,
    BillingCheckoutResponse,
    BillingConfigOut,
    BillingPortalResponse,
    BillingStatusOut,
)

router = APIRouter(prefix="/api/billing", tags=["billing"])


@router.get("/config", response_model=BillingConfigOut)
def get_billing_config():
    return {
        "billing_enabled": is_billing_enabled(),
        "trial_days": get_trial_days(),
        "plans": get_plan_catalog(),
        "entitlements": PLAN_ENTITLEMENTS,
    }


@router.get("/status", response_model=BillingStatusOut)
def get_billing_status(user: AuthUser = Depends(require_authenticated_user)):
    with runtime_conn(user.id) as conn:
        return get_user_billing_status(conn, user.id)


@router.post("/checkout-session", response_model=BillingCheckoutResponse)
def create_checkout_session(
    body: BillingCheckoutRequest,
    user: AuthUser = Depends(require_authenticated_user),
):
    if not is_billing_enabled():
        raise HTTPException(status_code=503, detail="La facturación no está habilitada")
    rate_limiter.check(f"billing:checkout:user:{user.id}", limit=10, window_seconds=300)
    with runtime_conn(user.id) as conn:
        checkout_url, session_id = create_checkout_session_for_user(conn, user, body.plan_code)
    return {"checkout_url": checkout_url, "session_id": session_id}


@router.post("/portal-session", response_model=BillingPortalResponse)
def create_portal_session(user: AuthUser = Depends(require_authenticated_user)):
    if not is_billing_enabled():
        raise HTTPException(status_code=503, detail="La facturación no está habilitada")
    rate_limiter.check(f"billing:portal:user:{user.id}", limit=10, window_seconds=300)
    with runtime_conn(user.id) as conn:
        portal_url = create_portal_session_for_user(conn, user)
    return {"portal_url": portal_url}


@router.post("/webhook")
async def stripe_webhook(request: Request):
    payload = await request.body()
    sig_header = request.headers.get("Stripe-Signature")
    return await run_in_threadpool(process_stripe_webhook, payload, sig_header)
