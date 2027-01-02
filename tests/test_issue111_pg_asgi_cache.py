from __future__ import annotations

import asyncio
import inspect
import io
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy.pool import NullPool
from starlette.requests import Request


PG_ENV_VARS = (
    "DATABASE_URL",
    "PG_PGBOUNCER",
    "PG_PREPARE_THRESHOLD",
    "PG_USE_NULL_POOL",
    "PG_POOL_SIZE",
    "PG_MAX_OVERFLOW",
    "PG_POOL_TIMEOUT",
    "PG_POOL_RECYCLE",
    "PG_POOL_PRE_PING",
    "PG_CONNECT_TIMEOUT",
)


@pytest.fixture()
def pg_capture(monkeypatch):
    import app.pg as pg_mod

    pg_mod.dispose_engine()
    for var in PG_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h:5432/db")

    calls: list[tuple[str, dict]] = []

    class FakeEngine:
        def __init__(self, url: str, kwargs: dict):
            self.url = url
            self.kwargs = kwargs
            self.disposed = False

        def dispose(self):
            self.disposed = True

    def fake_create_engine(url: str, **kwargs):
        calls.append((url, kwargs))
        return FakeEngine(url, kwargs)

    monkeypatch.setattr("sqlalchemy.create_engine", fake_create_engine)
    yield pg_mod, calls
    pg_mod.dispose_engine()


def test_pg_default_pool_kwargs(pg_capture):
    pg_mod, calls = pg_capture
    eng = pg_mod.get_engine()
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == "postgresql+psycopg://u:p@h:5432/db"
    assert kwargs == {
        "pool_pre_ping": True,
        "pool_size": 5,
        "max_overflow": 10,
        "pool_timeout": 30,
        "pool_recycle": 300,
        "connect_args": {"connect_timeout": 10},
    }
    assert pg_mod.get_engine() is eng
    assert len(calls) == 1


def test_pg_pgbouncer_disables_prepared_statements(pg_capture, monkeypatch):
    pg_mod, calls = pg_capture
    monkeypatch.setenv("PG_PGBOUNCER", "1")
    pg_mod.get_engine()
    assert calls[-1][1]["connect_args"] == {
        "connect_timeout": 10,
        "prepare_threshold": None,
    }


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [("none", None), ("OFF", None), ("disabled", None), ("3", 3), ("0", 0)],
)
def test_pg_prepare_threshold_override(pg_capture, monkeypatch, raw_value, expected):
    pg_mod, calls = pg_capture
    monkeypatch.setenv("PG_PGBOUNCER", "1")
    monkeypatch.setenv("PG_PREPARE_THRESHOLD", raw_value)
    pg_mod.get_engine()
    assert calls[-1][1]["connect_args"]["prepare_threshold"] == expected


def test_pg_use_null_pool_omits_queue_pool_kwargs(pg_capture, monkeypatch):
    pg_mod, calls = pg_capture
    monkeypatch.setenv("PG_USE_NULL_POOL", "1")
    monkeypatch.setenv("PG_PGBOUNCER", "1")
    pg_mod.get_engine()
    kwargs = calls[-1][1]
    assert kwargs["poolclass"] is NullPool
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["connect_args"] == {"connect_timeout": 10, "prepare_threshold": None}
    for queue_kwarg in ("pool_size", "max_overflow", "pool_timeout", "pool_recycle"):
        assert queue_kwarg not in kwargs


def test_pg_pool_env_change_rebuilds_engine(pg_capture, monkeypatch):
    pg_mod, calls = pg_capture
    e1 = pg_mod.get_engine()

    monkeypatch.setenv("PG_POOL_SIZE", "12")
    monkeypatch.setenv("PG_MAX_OVERFLOW", "20")
    monkeypatch.setenv("PG_POOL_TIMEOUT", "15")
    monkeypatch.setenv("PG_POOL_RECYCLE", "600")
    monkeypatch.setenv("PG_POOL_PRE_PING", "0")
    monkeypatch.setenv("PG_CONNECT_TIMEOUT", "5")

    e2 = pg_mod.get_engine()
    assert e1.disposed is True
    assert e2 is not e1
    assert len(calls) == 2
    assert calls[1][1] == {
        "pool_pre_ping": False,
        "pool_size": 12,
        "max_overflow": 20,
        "pool_timeout": 15,
        "pool_recycle": 600,
        "connect_args": {"connect_timeout": 5},
    }

    monkeypatch.setenv("PG_PGBOUNCER", "1")
    e3 = pg_mod.get_engine()
    assert e2.disposed is True
    assert e3 is not e2
    assert calls[2][1]["connect_args"]["prepare_threshold"] is None

    pg_mod.dispose_engine()
    assert e3.disposed is True
    assert pg_mod._engine is None
    assert pg_mod._engine_url is None
    assert pg_mod._engine_config_key is None


def test_pg_get_engine_thread_safe_initialization(pg_capture, monkeypatch):
    import time

    pg_mod, calls = pg_capture
    barrier = threading.Barrier(4)
    results: list[object] = []
    lock = threading.Lock()

    orig_create = __import__("sqlalchemy").create_engine

    def slow_create(url: str, **kwargs):
        time.sleep(0.02)
        return orig_create(url, **kwargs)

    monkeypatch.setattr("sqlalchemy.create_engine", slow_create)

    def worker():
        barrier.wait()
        eng = pg_mod.get_engine()
        with lock:
            results.append(eng)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 1
    assert all(r is results[0] for r in results)


def test_upload_handlers_are_sync_and_bounded():
    from app.routers import uploads

    for fn in (
        uploads._read_upload_bounded,
        uploads.upload_pdf,
        uploads.upload_debit_pdf,
        uploads.upload_receipt,
    ):
        assert not inspect.iscoroutinefunction(fn), f"{fn.__name__} should be sync"

    oversize = UploadFile(filename="big.pdf", file=io.BytesIO(b"x" * (2 * 1024 * 1024 + 1)))
    with pytest.raises(HTTPException) as exc:
        uploads._read_upload_bounded(oversize, 2 * 1024 * 1024)
    assert exc.value.status_code == 413

    exact = UploadFile(filename="ok.pdf", file=io.BytesIO(b"y" * 4096))
    assert uploads._read_upload_bounded(exact, 4096) == b"y" * 4096


def test_stripe_webhook_runs_in_worker_thread(monkeypatch):
    from app.routers import billing

    loop_thread_id: int | None = None
    worker_thread_id: int | None = None

    def fake_process(payload: bytes, sig_header: str | None):
        nonlocal worker_thread_id
        worker_thread_id = threading.get_ident()
        assert payload == b'{"type":"ping"}'
        assert sig_header == "t=1,v1=sig"
        return {"received": True}

    monkeypatch.setattr(billing, "process_stripe_webhook", fake_process)

    async def invoke():
        nonlocal loop_thread_id
        loop_thread_id = threading.get_ident()

        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b'{"type":"ping"}', "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/billing/webhook",
            "headers": [(b"stripe-signature", b"t=1,v1=sig")],
            "query_string": b"",
        }
        request = Request(scope, receive=receive)
        return await billing.stripe_webhook(request)

    result = asyncio.run(invoke())
    assert result == {"received": True}
    assert loop_thread_id is not None
    assert worker_thread_id is not None
    assert worker_thread_id != loop_thread_id


def _make_request(*, cookie_token: str | None = None, method: str = "GET") -> Request:
    headers = []
    if cookie_token is not None:
        headers.append((b"cookie", f"gg_access_token={cookie_token}".encode("latin-1")))
    scope = {
        "type": "http",
        "method": method,
        "path": "/api/test",
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope)


def test_get_optional_user_caches_authenticated_user_per_request(monkeypatch):
    from app import auth, db_runtime

    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "s" * 40)

    token = auth.create_access_token("user-123", "u@example.com", token_version=1)
    user_state = {"token_version": 1}
    db_queries = 0

    class FakeConn:
        def execute(self, sql, params):
            nonlocal db_queries
            db_queries += 1
            cur = MagicMock()
            cur.fetchone.return_value = {
                "id": "user-123",
                "email": "u@example.com",
                "display_name": "Tester",
                "is_active": 1,
                "token_version": user_state["token_version"],
            }
            return cur

    class FakeCtx:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_runtime, "system_conn", lambda: FakeCtx())

    req1 = _make_request(cookie_token=token)
    u1 = auth.require_auth(req1)
    u2 = auth.require_authenticated_user(req1)
    u3 = auth.get_optional_user(req1)

    assert u1 == u2 == u3 == auth.AuthUser(id="user-123", email="u@example.com", display_name="Tester")
    assert db_queries == 1

    # Revoking token_version must take effect on a new Request (no cross-request cache).
    user_state["token_version"] = 2
    req2 = _make_request(cookie_token=token)
    assert auth.get_optional_user(req2) is None
    assert db_queries == 2


def test_get_optional_user_caches_none_and_handles_missing_state(monkeypatch):
    from app import auth

    decode_calls = 0

    def fake_decode(token: str, expected_type: str):
        nonlocal decode_calls
        decode_calls += 1
        raise auth.jwt.InvalidTokenError("bad token")

    monkeypatch.setattr(auth, "decode_token", fake_decode)

    req_invalid = _make_request(cookie_token="invalid-jwt")
    assert auth.get_optional_user(req_invalid) is None
    assert auth.get_optional_user(req_invalid) is None
    assert decode_calls == 1

    req_anon = _make_request()
    assert auth.get_optional_user(req_anon) is None
    assert auth.get_optional_user(req_anon) is None
    assert getattr(req_anon.state, auth._REQUEST_USER_CACHE_ATTR) is None

    # Defensive path: minimal mock request without .state
    req_no_state = SimpleNamespace(cookies={})
    assert auth.get_optional_user(req_no_state) is None
