from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import os
import secrets
import sqlite3
import threading
import time
from typing import Literal
import uuid

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import HTTPException, Request, Response
import jwt

from app.db import get_conn

ACCESS_COOKIE = "gg_access_token"
REFRESH_COOKIE = "gg_refresh_token"
CSRF_COOKIE = "gg_csrf_token"

JWT_ISSUER = "gestion-gastos"
JWT_ALGORITHM = "HS256"

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128

_EPHEMERAL_SECRET = secrets.token_urlsafe(48)
_DUMMY_HASH_CACHE: dict[tuple[int, int, int], str] = {}
_DUMMY_HASH_LOCK = threading.Lock()
_USER_CACHE_UNSET = object()
_REQUEST_USER_CACHE_ATTR = "_cached_auth_user"


@dataclass(frozen=True)
class AuthUser:
    id: str
    email: str
    display_name: str | None = None


def _env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def is_auth_enabled() -> bool:
    return _env_flag("GASTOS_AUTH_ENABLED", "0")


def is_registration_open() -> bool:
    return _env_flag("GASTOS_ALLOW_REGISTRATION", "1")


def is_cookie_secure() -> bool:
    default = "1" if is_auth_enabled() else "0"
    return _env_flag("COOKIE_SECURE", default)


def get_access_ttl() -> int:
    return max(60, int(os.environ.get("JWT_ACCESS_TTL_SECONDS", "900")))


def get_refresh_ttl() -> int:
    return max(300, int(os.environ.get("JWT_REFRESH_TTL_SECONDS", "604800")))


def get_jwt_secret() -> str:
    secret = os.environ.get("JWT_SECRET", "")
    if is_auth_enabled():
        if len(secret) < 32:
            raise RuntimeError(
                "JWT_SECRET must be set to at least 32 characters when GASTOS_AUTH_ENABLED=1"
            )
        return secret
    return secret if secret else _EPHEMERAL_SECRET


def validate_auth_config() -> None:
    """Fail closed at startup if auth is enabled without a strong JWT_SECRET."""
    if is_auth_enabled():
        get_jwt_secret()


def _argon2_params() -> tuple[int, int, int]:
    time_cost = max(1, int(os.environ.get("ARGON2_TIME_COST", "3")))
    memory_cost = max(1024, int(os.environ.get("ARGON2_MEMORY_COST", "65536")))
    parallelism = max(1, int(os.environ.get("ARGON2_PARALLELISM", "2")))
    return time_cost, memory_cost, parallelism


def _get_password_hasher() -> PasswordHasher:
    time_cost, memory_cost, parallelism = _argon2_params()
    return PasswordHasher(
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=32,
        salt_len=16,
        type=Type.ID,
    )


def get_dummy_hash() -> str:
    params = _argon2_params()
    with _DUMMY_HASH_LOCK:
        cached = _DUMMY_HASH_CACHE.get(params)
        if cached is None:
            cached = _get_password_hasher().hash("dummy-password-for-timing-parity")
            _DUMMY_HASH_CACHE[params] = cached
        return cached


def hash_password(plain: str) -> str:
    if not isinstance(plain, str) or len(plain) < MIN_PASSWORD_LENGTH or len(plain) > MAX_PASSWORD_LENGTH:
        raise ValueError(
            f"La contraseña debe tener entre {MIN_PASSWORD_LENGTH} y {MAX_PASSWORD_LENGTH} caracteres"
        )
    if len(plain.encode("utf-8")) > 512:
        raise ValueError("La contraseña excede el tamaño máximo permitido")
    return _get_password_hasher().hash(plain)


def verify_password(plain: str, stored_hash: str) -> tuple[bool, bool]:
    if not plain or len(plain) > MAX_PASSWORD_LENGTH or not stored_hash:
        return False, False
    ph = _get_password_hasher()
    try:
        ph.verify(stored_hash, plain)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
    return True, ph.check_needs_rehash(stored_hash)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_access_token(user_id: str, email: str, token_version: int = 0) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "email": email,
        "type": "access",
        "tv": int(token_version),
        "iss": JWT_ISSUER,
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(seconds=get_access_ttl()),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def create_refresh_token(
    user_id: str, family_id: str, token_version: int = 0
) -> tuple[str, str, datetime]:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=get_refresh_ttl())
    payload = {
        "sub": user_id,
        "type": "refresh",
        "fam": family_id,
        "tv": int(token_version),
        "iss": JWT_ISSUER,
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": expires_at,
    }
    raw = jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)
    return raw, hash_token(raw), expires_at


def decode_token(token: str, expected_type: Literal["access", "refresh"]) -> dict:
    payload = jwt.decode(
        token,
        get_jwt_secret(),
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={"require": ["sub", "exp", "iat", "jti", "type"]},
    )
    if payload.get("type") != expected_type:
        raise jwt.InvalidTokenError("Unexpected token type")
    return payload


def set_auth_cookies(response: Response, access_token: str, refresh_token: str) -> str:
    secure = is_cookie_secure()
    csrf_token = secrets.token_urlsafe(32)
    response.set_cookie(
        key=ACCESS_COOKIE,
        value=access_token,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/api",
        max_age=get_access_ttl(),
    )
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=refresh_token,
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/api/auth",
        max_age=get_refresh_ttl(),
    )
    response.set_cookie(
        key=CSRF_COOKIE,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
        max_age=get_refresh_ttl(),
    )
    return csrf_token


def clear_auth_cookies(response: Response) -> None:
    secure = is_cookie_secure()
    response.delete_cookie(
        key=ACCESS_COOKIE, path="/api", httponly=True, samesite="lax", secure=secure
    )
    response.delete_cookie(
        key=REFRESH_COOKIE, path="/api/auth", httponly=True, samesite="strict", secure=secure
    )
    response.delete_cookie(
        key=CSRF_COOKIE, path="/", httponly=False, samesite="lax", secure=secure
    )


def _allowed_origins() -> set[str]:
    raw = os.environ.get("ALLOWED_ORIGINS", "")
    return {o.strip().rstrip("/").lower() for o in raw.split(",") if o.strip()}


def verify_origin(request: Request) -> None:
    """Reject unsafe cross-origin requests (defense in depth alongside CSRF token)."""
    if request.method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    origin = request.headers.get("Origin")
    if not origin:
        return
    origin = origin.strip().rstrip("/").lower()
    host = (request.headers.get("Host") or "").lower()
    same_origin = origin in {f"http://{host}", f"https://{host}"}
    if not same_origin and origin not in _allowed_origins():
        raise HTTPException(status_code=403, detail="Origen no permitido")


def verify_csrf(request: Request) -> None:
    if request.method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    verify_origin(request)
    cookie_val = request.cookies.get(CSRF_COOKIE)
    header_val = request.headers.get("X-CSRF-Token")
    if not cookie_val or not header_val or not hmac.compare_digest(cookie_val, header_val):
        raise HTTPException(status_code=403, detail="CSRF token inválido o ausente")


def store_refresh_token(
    conn: sqlite3.Connection,
    user_id: str,
    token_hash: str,
    family_id: str,
    expires_at: datetime,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO refresh_tokens (user_id, token_hash, family_id, expires_at, user_agent, ip_address)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            token_hash,
            family_id,
            expires_at.isoformat(),
            (user_agent or "")[:256] or None,
            (ip_address or "")[:64] or None,
        ),
    )


def cleanup_old_refresh_tokens(conn: sqlite3.Connection) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    conn.execute(
        """
        DELETE FROM refresh_tokens
        WHERE expires_at < ? OR (revoked_at IS NOT NULL AND revoked_at < ?)
        """,
        (cutoff, cutoff),
    )


def _revoke_family(conn: sqlite3.Connection, family_id: str) -> None:
    sql_revoke = """
        UPDATE refresh_tokens
        SET revoked_at = CURRENT_TIMESTAMP
        WHERE family_id = ? AND revoked_at IS NULL
        """
    if not getattr(conn, "is_postgres", False):
        conn.execute(sql_revoke, (family_id,))
        conn.commit()
    else:
        from app.db_runtime import system_conn

        with system_conn() as rev_conn:
            rev_conn.execute(sql_revoke, (family_id,))


def rotate_refresh_token(
    conn: sqlite3.Connection,
    raw_token: str,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> tuple[AuthUser, str, str]:
    try:
        payload = decode_token(raw_token, expected_type="refresh")
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado") from exc

    t_hash = hash_token(raw_token)
    row = conn.execute(
        """
        SELECT id, user_id, family_id, expires_at, revoked_at
        FROM refresh_tokens
        WHERE token_hash = ?
        """,
        (t_hash,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")

    if row["revoked_at"] is not None:
        # Reuse detected: revoke the entire token family immediately.
        _revoke_family(conn, row["family_id"])
        raise HTTPException(status_code=401, detail="Sesión revocada por reutilización de token")

    try:
        exp_dt = datetime.fromisoformat(row["expires_at"])
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        exp_dt = datetime.min.replace(tzinfo=timezone.utc)

    if exp_dt <= datetime.now(timezone.utc):
        sql_expire = "UPDATE refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE id = ?"
        if not getattr(conn, "is_postgres", False):
            conn.execute(sql_expire, (row["id"],))
            conn.commit()
        else:
            from app.db_runtime import system_conn

            with system_conn() as rev_conn:
                rev_conn.execute(sql_expire, (row["id"],))
        raise HTTPException(status_code=401, detail="Refresh token expirado")

    user_row = conn.execute(
        "SELECT id, email, display_name, is_active, token_version FROM users WHERE id = ?",
        (row["user_id"],),
    ).fetchone()
    if not user_row or not user_row["is_active"]:
        raise HTTPException(status_code=401, detail="Usuario inválido o inactivo")
    current_tv = int(user_row["token_version"] or 0)
    if int(payload.get("tv", 0)) != current_tv:
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")

    # Atomic claim: only one concurrent request can revoke (consume) this token.
    claimed = conn.execute(
        "UPDATE refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE id = ? AND revoked_at IS NULL",
        (row["id"],),
    )
    if claimed.rowcount != 1:
        _revoke_family(conn, row["family_id"])
        raise HTTPException(status_code=401, detail="Sesión revocada por reutilización de token")

    user = AuthUser(
        id=user_row["id"],
        email=user_row["email"],
        display_name=user_row["display_name"],
    )
    new_access = create_access_token(user.id, user.email, current_tv)
    new_refresh, new_hash, new_exp = create_refresh_token(user.id, row["family_id"], current_tv)
    store_refresh_token(
        conn,
        user.id,
        new_hash,
        row["family_id"],
        new_exp,
        user_agent=user_agent,
        ip_address=ip_address,
    )
    cleanup_old_refresh_tokens(conn)
    return user, new_access, new_refresh


def revoke_refresh_token(conn: sqlite3.Connection, raw_token: str | None) -> None:
    if not raw_token:
        return
    t_hash = hash_token(raw_token)
    conn.execute(
        """
        UPDATE refresh_tokens
        SET revoked_at = CURRENT_TIMESTAMP
        WHERE token_hash = ? AND revoked_at IS NULL
        """,
        (t_hash,),
    )


def revoke_all_user_tokens(
    conn: sqlite3.Connection, user_id: str, exclude_hash: str | None = None
) -> int:
    # Bump token_version so every outstanding JWT (access included) is rejected.
    conn.execute(
        "UPDATE users SET token_version = token_version + 1 WHERE id = ?", (user_id,)
    )
    if exclude_hash:
        cur = conn.execute(
            """
            UPDATE refresh_tokens
            SET revoked_at = CURRENT_TIMESTAMP
            WHERE user_id = ? AND revoked_at IS NULL AND token_hash != ?
            """,
            (user_id, exclude_hash),
        )
    else:
        cur = conn.execute(
            """
            UPDATE refresh_tokens
            SET revoked_at = CURRENT_TIMESTAMP
            WHERE user_id = ? AND revoked_at IS NULL
            """,
            (user_id,),
        )
    return cur.rowcount


class RateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self, max_keys: int = 5000) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            if len(self._buckets) > self._max_keys:
                stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
                for k in stale:
                    del self._buckets[k]
            dq = self._buckets.setdefault(key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(dq[0] + window_seconds - now) + 1)
                raise HTTPException(
                    status_code=429,
                    detail="Demasiados intentos. Intenta más tarde.",
                    headers={"Retry-After": str(retry_after)},
                )
            dq.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = RateLimiter()


def reset_rate_limiter() -> None:
    rate_limiter.reset()


def _trusted_proxy_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = os.environ.get("TRUSTED_PROXY_IPS", "")
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return networks


def _parse_ip(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return None


def _is_trusted_proxy(
    ip_str: str,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    addr = _parse_ip(ip_str)
    if addr is None:
        return False
    return any(addr in net for net in networks)


def get_client_ip(request: Request) -> str:
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    networks = _trusted_proxy_networks()
    if not networks or not _is_trusted_proxy(peer_ip, networks):
        return peer_ip

    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        for part in reversed(forwarded.split(",")):
            candidate = part.strip()
            if not candidate:
                continue
            addr = _parse_ip(candidate)
            if addr is None:
                return peer_ip
            if not _is_trusted_proxy(candidate, networks):
                return str(addr)
    return peer_ip


def _resolve_optional_user(request: Request) -> AuthUser | None:
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        return None
    try:
        payload = decode_token(token, expected_type="access")
    except jwt.PyJWTError:
        return None

    user_id = payload.get("sub")
    if not user_id:
        return None

    from app.db_runtime import system_conn

    with system_conn() as conn:
        row = conn.execute(
            "SELECT id, email, display_name, is_active, token_version FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if not row or not row["is_active"]:
        return None
    if int(payload.get("tv", 0)) != int(row["token_version"] or 0):
        return None
    return AuthUser(id=row["id"], email=row["email"], display_name=row["display_name"])


def get_optional_user(request: Request) -> AuthUser | None:
    state = getattr(request, "state", None)
    if state is not None:
        cached = getattr(state, _REQUEST_USER_CACHE_ATTR, _USER_CACHE_UNSET)
        if cached is not _USER_CACHE_UNSET:
            return cached

    user = _resolve_optional_user(request)
    if state is not None:
        setattr(state, _REQUEST_USER_CACHE_ATTR, user)
    return user


def require_auth(request: Request) -> AuthUser | None:
    if not is_auth_enabled():
        return get_optional_user(request)
    user = get_optional_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="No autenticado")
    verify_csrf(request)
    return user


def require_authenticated_user(request: Request) -> AuthUser:
    user = get_optional_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="No autenticado")
    verify_csrf(request)
    return user
