from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.auth import (
    AuthUser,
    REFRESH_COOKIE,
    cleanup_old_refresh_tokens,
    clear_auth_cookies,
    create_access_token,
    create_refresh_token,
    get_client_ip,
    get_dummy_hash,
    get_optional_user,
    hash_password,
    is_auth_enabled,
    is_registration_open,
    normalize_email,
    rate_limiter,
    require_authenticated_user,
    revoke_all_user_tokens,
    revoke_refresh_token,
    rotate_refresh_token,
    set_auth_cookies,
    store_refresh_token,
    verify_csrf,
    verify_password,
)
from app.db_runtime import runtime_conn, system_conn
from app.pg import is_postgres_enabled
from app.schemas import (
    AuthChangePasswordRequest,
    AuthLoginRequest,
    AuthRegisterRequest,
    AuthUserOut,
)
from app.seed_data import seed_initial_data_for_conn

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/status")
def auth_status(request: Request):
    user = get_optional_user(request)
    return {
        "auth_enabled": is_auth_enabled(),
        "registration_open": is_registration_open(),
        "authenticated": user is not None,
        "user": AuthUserOut(id=user.id, email=user.email, display_name=user.display_name).model_dump()
        if user
        else None,
    }


@router.post("/register", status_code=201)
def register(body: AuthRegisterRequest, request: Request, response: Response):
    if not is_registration_open():
        raise HTTPException(status_code=403, detail="El registro público está deshabilitado")

    ip = get_client_ip(request)
    rate_limiter.check(f"reg:ip:{ip}", limit=5, window_seconds=900)

    email = normalize_email(body.email)
    try:
        pw_hash = hash_password(body.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    user_id = str(uuid.uuid4())
    family_id = str(uuid.uuid4())
    display_name = (body.display_name or "").strip() or None

    ctx = runtime_conn(user_id) if is_postgres_enabled() else system_conn()
    with ctx as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo")
        conn.execute(
            """
            INSERT INTO users (id, email, password_hash, display_name, is_active)
            VALUES (?, ?, ?, ?, TRUE)
            """,
            (user_id, email, pw_hash, display_name),
        )
        access_token = create_access_token(user_id, email)
        refresh_token, token_hash, expires_at = create_refresh_token(user_id, family_id)
        store_refresh_token(
            conn,
            user_id,
            token_hash,
            family_id,
            expires_at,
            user_agent=request.headers.get("User-Agent"),
            ip_address=ip,
        )
        if is_postgres_enabled():
            seed_initial_data_for_conn(conn)

    set_auth_cookies(response, access_token, refresh_token)
    return {
        "user": AuthUserOut(id=user_id, email=email, display_name=display_name).model_dump(),
    }


@router.post("/login")
def login(body: AuthLoginRequest, request: Request, response: Response):
    ip = get_client_ip(request)
    email = normalize_email(body.email)
    rate_limiter.check(f"login:ip:{ip}", limit=30, window_seconds=300)
    rate_limiter.check(f"login:ip_email:{ip}:{email}", limit=10, window_seconds=300)

    with system_conn() as conn:
        row = conn.execute(
            "SELECT id, email, password_hash, display_name, is_active, token_version FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        if not row:
            verify_password(body.password, get_dummy_hash())
            raise HTTPException(status_code=401, detail="Credenciales inválidas")

        ok, needs_rehash = verify_password(body.password, row["password_hash"])
        if not ok or not row["is_active"]:
            raise HTTPException(status_code=401, detail="Credenciales inválidas")

        if needs_rehash:
            new_hash = hash_password(body.password)
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (new_hash, row["id"]),
            )

        family_id = str(uuid.uuid4())
        access_token = create_access_token(row["id"], row["email"], int(row["token_version"] or 0))
        refresh_token, token_hash, expires_at = create_refresh_token(row["id"], family_id, int(row["token_version"] or 0))
        store_refresh_token(
            conn,
            row["id"],
            token_hash,
            family_id,
            expires_at,
            user_agent=request.headers.get("User-Agent"),
            ip_address=ip,
        )
        cleanup_old_refresh_tokens(conn)

    set_auth_cookies(response, access_token, refresh_token)
    return {
        "user": AuthUserOut(
            id=row["id"],
            email=row["email"],
            display_name=row["display_name"],
        ).model_dump(),
    }


@router.post("/refresh")
def refresh_session(request: Request, response: Response):
    raw_token = request.cookies.get(REFRESH_COOKIE)
    if not raw_token:
        err = JSONResponse(status_code=401, content={"detail": "Refresh token ausente"})
        clear_auth_cookies(err)
        return err

    verify_csrf(request)
    ip = get_client_ip(request)
    try:
        with system_conn() as conn:
            user, new_access, new_refresh = rotate_refresh_token(
                conn,
                raw_token,
                user_agent=request.headers.get("User-Agent"),
                ip_address=ip,
            )
    except HTTPException as exc:
        err = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        clear_auth_cookies(err)
        return err

    set_auth_cookies(response, new_access, new_refresh)
    return {
        "user": AuthUserOut(
            id=user.id, email=user.email, display_name=user.display_name
        ).model_dump(),
    }


@router.post("/logout")
def logout(request: Request, response: Response):
    if get_optional_user(request) is not None:
        verify_csrf(request)
    raw_token = request.cookies.get(REFRESH_COOKIE)
    if raw_token:
        with system_conn() as conn:
            revoke_refresh_token(conn, raw_token)
    clear_auth_cookies(response)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(
    response: Response,
    user: AuthUser = Depends(require_authenticated_user),
):
    with system_conn() as conn:
        revoked = revoke_all_user_tokens(conn, user.id)
    clear_auth_cookies(response)
    return {"ok": True, "revoked": revoked}


@router.get("/me")
def get_me(user: AuthUser = Depends(require_authenticated_user)):
    return AuthUserOut(id=user.id, email=user.email, display_name=user.display_name)


@router.post("/change-password")
def change_password(
    body: AuthChangePasswordRequest,
    request: Request,
    response: Response,
    user: AuthUser = Depends(require_authenticated_user),
):
    ip = get_client_ip(request)
    with system_conn() as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?",
            (user.id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Usuario no encontrado")
        ok, _ = verify_password(body.current_password, row["password_hash"])
        if not ok:
            raise HTTPException(status_code=401, detail="Contraseña actual incorrecta")

        try:
            new_hash = hash_password(body.new_password)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_hash, user.id),
        )
        revoke_all_user_tokens(conn, user.id)
        new_tv = int(
            conn.execute("SELECT token_version FROM users WHERE id = ?", (user.id,)).fetchone()[
                "token_version"
            ]
        )

        family_id = str(uuid.uuid4())
        access_token = create_access_token(user.id, user.email, new_tv)
        refresh_token, token_hash, expires_at = create_refresh_token(user.id, family_id, new_tv)
        store_refresh_token(
            conn,
            user.id,
            token_hash,
            family_id,
            expires_at,
            user_agent=request.headers.get("User-Agent"),
            ip_address=ip,
        )

    set_auth_cookies(response, access_token, refresh_token)
    return {"ok": True}
