"""PostgreSQL connection layer (opt-in). SQLite remains the default runtime.

Set ``DATABASE_URL`` (e.g. ``postgresql+psycopg://user:pass@host/db``) to enable.
Tenant isolation uses RLS keyed on the ``app.current_user_id`` session setting.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

_engine: Any = None
_engine_url: str | None = None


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
    global _engine, _engine_url
    url = get_database_url()
    if url is None:
        raise RuntimeError("DATABASE_URL is not set; PostgreSQL is disabled")
    if _engine is not None and _engine_url != url:
        dispose_engine()
    if _engine is None:
        from sqlalchemy import create_engine

        _engine = create_engine(url, pool_pre_ping=True)
        _engine_url = url
    return _engine


def dispose_engine() -> None:
    global _engine, _engine_url
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _engine_url = None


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
