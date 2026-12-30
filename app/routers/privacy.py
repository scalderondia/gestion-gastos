from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.auth import (
    AuthUser,
    clear_auth_cookies,
    get_client_ip,
    rate_limiter,
    require_auth,
    verify_csrf,
    verify_password,
)
from app.billing import BillingPurgeError
from app.db import get_conn
from app.pg import is_postgres_enabled, pg_conn
from app.privacy import build_user_export_zip, purge_account
from app.schemas import AccountPurgeRequest, AccountPurgeResponse

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


def _verify_user_password(user: AuthUser, password: str | None) -> None:
    if not password:
        raise HTTPException(status_code=401, detail="Debes ingresar tu contraseña actual para confirmar.")

    stored_hash: str | None = None
    if is_postgres_enabled():
        from sqlalchemy import text

        with pg_conn(user.id) as conn:
            row = conn.execute(
                text("SELECT password_hash FROM users WHERE id = :uid"),
                {"uid": user.id},
            ).fetchone()
            stored_hash = row[0] if row else None
    else:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT password_hash FROM users WHERE id = ?",
                (user.id,),
            ).fetchone()
            stored_hash = row["password_hash"] if row else None

    if not stored_hash:
        raise HTTPException(status_code=401, detail="No autenticado")

    ok, _ = verify_password(password, stored_hash)
    if not ok:
        raise HTTPException(status_code=401, detail="Contraseña incorrecta.")


@router.get("/export")
def export_privacy_data(
    request: Request,
    user: AuthUser | None = Depends(require_auth),
) -> Response:
    actor_key = user.id if user is not None else get_client_ip(request)
    rate_limiter.check(f"privacy:export:{actor_key}", limit=5, window_seconds=900)

    zip_bytes, filename = build_user_export_zip(user)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store, no-cache, must-revalidate, private",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/purge", response_model=AccountPurgeResponse)
def purge_privacy_account(
    body: AccountPurgeRequest,
    request: Request,
    response: Response,
    user: AuthUser | None = Depends(require_auth),
) -> AccountPurgeResponse:
    if user is not None:
        verify_csrf(request)

    actor_key = user.id if user is not None else get_client_ip(request)
    rate_limiter.check(f"privacy:purge:{actor_key}", limit=5, window_seconds=900)

    if body.confirmation.strip() != "ELIMINAR":
        raise HTTPException(
            status_code=400,
            detail="Debes escribir ELIMINAR para confirmar la eliminación permanente.",
        )

    if user is not None:
        _verify_user_password(user, body.password)

    try:
        result = purge_account(user)
    except BillingPurgeError as exc:
        raise HTTPException(
            status_code=502,
            detail="No se pudo cancelar tu suscripción activa en Stripe. Intenta nuevamente antes de eliminar tu cuenta.",
        ) from exc
    clear_auth_cookies(response)
    return AccountPurgeResponse(**result)
