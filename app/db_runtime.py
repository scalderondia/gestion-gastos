"""Dual-backend SQLite / PostgreSQL runtime compatibility layer."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime
import sqlite3
from typing import Any, Iterator
from uuid import UUID

from fastapi import Depends, HTTPException

from app.auth import AuthUser, is_auth_enabled, require_auth
from app.db import get_conn
from app.pg import is_postgres_enabled, pg_conn

try:
    from sqlalchemy.exc import IntegrityError as SAIntegrityError

    DBIntegrityError: tuple[type[Exception], ...] = (sqlite3.IntegrityError, SAIntegrityError)
except ImportError:  # pragma: no cover
    DBIntegrityError = (sqlite3.IntegrityError,)


def _normalize_pg_value(val: Any) -> Any:
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return val


def _translate_qmark_sql(
    sql: str,
    params: Sequence[Any] | Mapping[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    if params is None:
        return sql, {}
    if isinstance(params, Mapping):
        return sql, dict(params)

    out: list[str] = []
    bound: dict[str, Any] = {}
    idx = 0
    i = 0
    n = len(sql)
    in_single_quote = False

    while i < n:
        ch = sql[i]
        if in_single_quote:
            out.append(ch)
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                in_single_quote = False
            i += 1
            continue

        if ch == "'":
            in_single_quote = True
            out.append(ch)
        elif ch == "?":
            key = f"p{idx}"
            out.append(f":{key}")
            bound[key] = params[idx]
            idx += 1
        else:
            out.append(ch)
        i += 1

    return "".join(out), bound


class CompatRow(Mapping[str, Any]):
    """Row wrapper normalizing PostgreSQL types to match sqlite3.Row."""

    __slots__ = ("_data", "_keys")

    def __init__(self, mapping: Mapping[str, Any]) -> None:
        self._data = {k: _normalize_pg_value(v) for k, v in mapping.items()}
        self._keys = list(self._data.keys())

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return self._data[self._keys[key]]
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def keys(self) -> list[str]:
        return list(self._keys)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def __repr__(self) -> str:
        return f"CompatRow({self._data!r})"


class CompatResult:
    """Result wrapper for SQLAlchemy CursorResult exposing sqlite3.Cursor-like methods."""

    __slots__ = ("_res",)

    def __init__(self, res: Any) -> None:
        self._res = res

    def fetchone(self) -> CompatRow | None:
        row = self._res.mappings().fetchone()
        return CompatRow(row) if row is not None else None

    def fetchall(self) -> list[CompatRow]:
        return [CompatRow(r) for r in self._res.mappings().fetchall()]

    @property
    def rowcount(self) -> int:
        return int(self._res.rowcount or 0)


class CompatConnection:
    """Thin dual-dialect connection wrapper over sqlite3.Connection or SQLAlchemy Connection."""

    __slots__ = ("_conn", "is_postgres")

    def __init__(self, conn: Any, *, is_postgres: bool) -> None:
        self._conn = conn
        self.is_postgres = is_postgres

    def execute(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        if not self.is_postgres:
            return self._conn.execute(sql, params or ())
        from sqlalchemy import text

        pg_sql, bound = _translate_qmark_sql(sql, params)
        return CompatResult(self._conn.execute(text(pg_sql), bound))

    def insert_returning_id(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> int:
        if not self.is_postgres:
            cur = self._conn.execute(sql, params or ())
            assert cur.lastrowid is not None
            return int(cur.lastrowid)
        pg_sql = sql if "RETURNING" in sql.upper() else f"{sql.rstrip().rstrip(';')} RETURNING id"
        row = self.execute(pg_sql, params).fetchone()
        assert row is not None
        return int(row[0])

    def commit(self) -> None:
        if not self.is_postgres:
            self._conn.commit()

    def null_safe_eq_sql(self, col: str) -> str:
        return f"{col} IS NOT DISTINCT FROM ?" if self.is_postgres else f"{col} IS ?"

    def date_diff_days_sql(self, col: str) -> str:
        return (
            f"ABS({col} - CAST(? AS DATE))"
            if self.is_postgres
            else f"ABS(julianday({col}) - julianday(?))"
        )

    def upsert_conflict_cols(self, cols: str) -> str:
        return f"user_id, {cols}" if self.is_postgres else cols


def validate_runtime_config() -> None:
    """Fail closed if PostgreSQL is enabled without authentication."""
    if is_postgres_enabled() and not is_auth_enabled():
        raise RuntimeError("GASTOS_AUTH_ENABLED=1 is required when DATABASE_URL is set")


def set_pg_tenant(conn: CompatConnection, user_id: UUID | str) -> None:
    """Set app.current_user_id within an active PostgreSQL transaction."""
    if conn.is_postgres:
        uid = str(UUID(str(user_id)))
        conn.execute("SELECT set_config('app.current_user_id', ?, true)", (uid,))


@contextmanager
def runtime_conn(user_id: UUID | str | None = None) -> Iterator[CompatConnection]:
    """Open a tenant-scoped connection (SQLite in local mode, PG with RLS when enabled)."""
    if not is_postgres_enabled():
        with get_conn() as conn:
            yield CompatConnection(conn, is_postgres=False)
        return
    if user_id is None:
        raise HTTPException(status_code=401, detail="No autenticado")
    with pg_conn(user_id) as conn:
        yield CompatConnection(conn, is_postgres=True)


@contextmanager
def system_conn() -> Iterator[CompatConnection]:
    """Open a system connection for non-RLS global tables (users, refresh_tokens, webhook events)."""
    if not is_postgres_enabled():
        with get_conn() as conn:
            yield CompatConnection(conn, is_postgres=False)
        return
    with pg_conn(None) as conn:
        yield CompatConnection(conn, is_postgres=True)


def get_tenant_user_id(user: AuthUser | None = Depends(require_auth)) -> str | None:
    """FastAPI dependency returning authenticated tenant ID, failing closed in PG mode."""
    if is_postgres_enabled() and user is None:
        raise HTTPException(status_code=401, detail="No autenticado")
    return user.id if user else None
