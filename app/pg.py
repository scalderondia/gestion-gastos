"""PostgreSQL connection layer (opt-in). SQLite remains the default runtime.

Set ``DATABASE_URL`` (e.g. ``postgresql+psycopg://user:pass@host/db``) to enable.
Tenant isolation uses RLS keyed on the ``app.current_user_id`` session setting.
"""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

_engine: Any = None
_engine_url: str | None = None
_engine_config_key: tuple[Any, ...] | None = None
_engine_lock = threading.Lock()
_UNSET = object()


def _env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, min_value: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return max(min_value, int(raw.strip()))


def _resolve_prepare_threshold() -> Any:
    """Resolve psycopg v3 ``prepare_threshold`` for PgBouncer compatibility.

    Returns ``_UNSET`` when no override should be passed to ``connect_args``.
    Note: ``None`` disables server-side prepared statements (required for
    PgBouncer transaction pooling), whereas ``0`` prepares immediately.
    """
    raw = os.environ.get("PG_PREPARE_THRESHOLD")
    if raw is not None and raw.strip() != "":
        normalized = raw.strip().lower()
        if normalized in {"none", "off", "disabled"}:
            return None
        return int(normalized)
    if _env_flag("PG_PGBOUNCER", "0"):
        return None
    return _UNSET


def _build_engine_options(url: str) -> tuple[dict[str, Any], tuple[Any, ...]]:
    use_null_pool = _env_flag("PG_USE_NULL_POOL", "0")
    pool_pre_ping = _env_flag("PG_POOL_PRE_PING", "1")
    pool_size = _env_int("PG_POOL_SIZE", 5, min_value=1)
    max_overflow = _env_int("PG_MAX_OVERFLOW", 10, min_value=0)
    pool_timeout = _env_int("PG_POOL_TIMEOUT", 30, min_value=1)
    pool_recycle = _env_int("PG_POOL_RECYCLE", 300, min_value=-1)
    connect_timeout = _env_int("PG_CONNECT_TIMEOUT", 10, min_value=1)
    prepare_threshold = _resolve_prepare_threshold()

    connect_args: dict[str, Any] = {"connect_timeout": connect_timeout}
    has_prepare_threshold = prepare_threshold is not _UNSET
    if has_prepare_threshold:
        connect_args["prepare_threshold"] = prepare_threshold

    kwargs: dict[str, Any] = {
        "pool_pre_ping": pool_pre_ping,
        "connect_args": connect_args,
    }
    if use_null_pool:
        from sqlalchemy.pool import NullPool

        kwargs["poolclass"] = NullPool
    else:
        kwargs["pool_size"] = pool_size
        kwargs["max_overflow"] = max_overflow
        kwargs["pool_timeout"] = pool_timeout
        kwargs["pool_recycle"] = pool_recycle

    config_key = (
        url,
        use_null_pool,
        pool_pre_ping,
        pool_size,
        max_overflow,
        pool_timeout,
        pool_recycle,
        connect_timeout,
        has_prepare_threshold,
        None if not has_prepare_threshold else prepare_threshold,
    )
    return kwargs, config_key


def _dispose_engine_locked() -> None:
    global _engine, _engine_url, _engine_config_key
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _engine_url = None
    _engine_config_key = None


def get_database_url() -> str | None:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        return None
    # Normalize bare postgres URLs to the psycopg v3 driver.
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def is_postgres_enabled() -> bool:
    return get_database_url() is not None


def get_engine():
    global _engine, _engine_url, _engine_config_key
    url = get_database_url()
    if url is None:
        raise RuntimeError("DATABASE_URL is not set; PostgreSQL is disabled")
    kwargs, config_key = _build_engine_options(url)
    with _engine_lock:
        if _engine is not None and _engine_config_key != config_key:
            _dispose_engine_locked()
        if _engine is None:
            from sqlalchemy import create_engine

            _engine = create_engine(url, **kwargs)
            _engine_url = url
            _engine_config_key = config_key
        return _engine


def dispose_engine() -> None:
    with _engine_lock:
        _dispose_engine_locked()


@contextmanager
def pg_conn(user_id: UUID | str | None, engine: Any = None) -> Iterator[Any]:
    """Transaction-scoped connection with the RLS tenant set.

    ``user_id=None`` sets no tenant, so RLS policies match no rows (fail closed).
    Commits on success, rolls back on error.
    """
    from sqlalchemy import text

    eng = engine or get_engine()
    uid = str(UUID(str(user_id))) if user_id is not None else None
    with eng.connect() as conn:
        with conn.begin():
            if uid is not None:
                conn.execute(text("SELECT set_config('app.current_user_id', :uid, true)"), {"uid": uid})
            yield conn


def check_pg_health() -> bool:
    try:
        from sqlalchemy import text

        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
