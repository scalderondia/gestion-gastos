from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

from fastapi.testclient import TestClient
import jwt
import pytest

from app import auth as auth_mod
from app.db import get_conn
from app.main import app


@pytest.fixture()
def auth_env(tmp_path, monkeypatch):
    db_path = tmp_path / "auth_test.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "super-secret-test-key-at-least-32-chars-long")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "1")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")
    auth_mod.reset_rate_limiter()
    yield db_path
    auth_mod.reset_rate_limiter()


def _register(client: TestClient, email: str = "user@example.com", password: str = "StrongPass123!", display_name: str = "Usuario"):
    return client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "display_name": display_name},
    )


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(auth_mod.CSRF_COOKIE)
    return {"X-CSRF-Token": token} if token else {}


def test_argon2id_hashing_bounds_and_rehash(monkeypatch):
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")

    h = auth_mod.hash_password("ValidPassword123")
    assert h.startswith("$argon2id$")

    ok, needs_rehash = auth_mod.verify_password("ValidPassword123", h)
    assert ok is True
    assert needs_rehash is False

    bad_ok, _ = auth_mod.verify_password("WrongPassword123", h)
    assert bad_ok is False

    with pytest.raises(ValueError):
        auth_mod.hash_password("short")
    with pytest.raises(ValueError):
        auth_mod.hash_password("x" * 129)

    monkeypatch.setenv("ARGON2_TIME_COST", "2")
    ok2, needs_rehash2 = auth_mod.verify_password("ValidPassword123", h)
    assert ok2 is True
    assert needs_rehash2 is True


def test_register_login_and_cookie_flags(auth_env, monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "1")
    with TestClient(app) as client:
        r = _register(client, email="  User.Name@Example.COM ", password="StrongPassword123!")
        assert r.status_code == 201
        data = r.json()
        assert data["user"]["email"] == "user.name@example.com"

        set_cookies = r.headers.get_list("set-cookie")
        joined = "\n".join(set_cookies).lower()
        assert "gg_access_token=" in joined
        assert "gg_refresh_token=" in joined
        assert "gg_csrf_token=" in joined
        assert "httponly" in joined
        assert "samesite=lax" in joined
        assert "samesite=strict" in joined
        assert "path=/api" in joined
        assert "path=/api/auth" in joined
        assert "secure" in joined

        # Duplicate email
        dup = _register(client, email="user.name@example.com", password="StrongPassword123!")
        assert dup.status_code == 409

        # Unknown email vs wrong password return identical 401 message
        bad_email = client.post(
            "/api/auth/login",
            json={"email": "nobody@example.com", "password": "StrongPassword123!"},
        )
        bad_pw = client.post(
            "/api/auth/login",
            json={"email": "user.name@example.com", "password": "WrongPassword999!"},
        )
        assert bad_email.status_code == 401
        assert bad_pw.status_code == 401
        assert bad_email.json()["detail"] == bad_pw.json()["detail"]


def test_registration_closed_returns_403(auth_env, monkeypatch):
    monkeypatch.setenv("GASTOS_ALLOW_REGISTRATION", "0")
    with TestClient(app) as client:
        r = _register(client)
        assert r.status_code == 403


def test_token_validation_expired_tampered_and_wrong_type(auth_env):
    with TestClient(app) as client:
        r = _register(client)
        assert r.status_code == 201
        user_id = r.json()["user"]["id"]

        # Expired access token
        expired_payload = {
            "sub": user_id,
            "email": "user@example.com",
            "type": "access",
            "iss": auth_mod.JWT_ISSUER,
            "jti": str(uuid.uuid4()),
            "iat": datetime.now(timezone.utc) - timedelta(hours=2),
            "exp": datetime.now(timezone.utc) - timedelta(hours=1),
        }
        expired_tok = jwt.encode(expired_payload, auth_mod.get_jwt_secret(), algorithm="HS256")
        client.cookies.set(auth_mod.ACCESS_COOKIE, expired_tok)
        assert client.get("/api/auth/me").status_code == 401

        # Tampered signature
        client.cookies.set(auth_mod.ACCESS_COOKIE, expired_tok[:-4] + "abcd")
        assert client.get("/api/auth/me").status_code == 401

        # Refresh token presented as access token
        refresh_tok, _, _ = auth_mod.create_refresh_token(user_id, str(uuid.uuid4()))
        client.cookies.set(auth_mod.ACCESS_COOKIE, refresh_tok)
        assert client.get("/api/auth/me").status_code == 401


def test_refresh_rotation_and_reuse_detection(auth_env):
    with TestClient(app) as client:
        r = _register(client)
        assert r.status_code == 201
        old_refresh = client.cookies.get(auth_mod.REFRESH_COOKIE)
        assert old_refresh

        # Rotate once
        ref1 = client.post("/api/auth/refresh", headers=_csrf_headers(client))
        assert ref1.status_code == 200
        new_refresh = client.cookies.get(auth_mod.REFRESH_COOKIE)
        assert new_refresh and new_refresh != old_refresh

        # Replay old_refresh -> triggers family revocation
        client.cookies.set(auth_mod.REFRESH_COOKIE, old_refresh)
        replay = client.post("/api/auth/refresh", headers=_csrf_headers(client))
        assert replay.status_code == 401
        assert "reutilización" in replay.json()["detail"].lower()

        # Latest token in the same family is also revoked
        client.cookies.set(auth_mod.REFRESH_COOKIE, new_refresh)
        client.cookies.set(auth_mod.CSRF_COOKIE, "dummy")
        after_reuse = client.post("/api/auth/refresh", headers={"X-CSRF-Token": "dummy"})
        assert after_reuse.status_code == 401


def test_logout_and_logout_all_and_change_password(auth_env):
    with TestClient(app) as client1, TestClient(app) as client2:
        r = _register(client1, email="multi@example.com", password="InitialPassword123!")
        assert r.status_code == 201

        l2 = client2.post(
            "/api/auth/login",
            json={"email": "multi@example.com", "password": "InitialPassword123!"},
        )
        assert l2.status_code == 200

        # Change password on client1 revokes client2's refresh token
        cp = client1.post(
            "/api/auth/change-password",
            json={"current_password": "InitialPassword123!", "new_password": "NewStrongPassword456!"},
            headers=_csrf_headers(client1),
        )
        assert cp.status_code == 200
        assert client1.get("/api/auth/me").status_code == 200

        # client2 refresh must now fail
        ref2 = client2.post("/api/auth/refresh", headers=_csrf_headers(client2))
        assert ref2.status_code == 401

        # Logout-all on client1 revokes remaining session
        la = client1.post("/api/auth/logout-all", headers=_csrf_headers(client1))
        assert la.status_code == 200
        assert la.json()["revoked"] >= 1
        assert client1.get("/api/auth/me").status_code == 401


def test_csrf_protection_on_mutating_routes(auth_env):
    with TestClient(app) as client:
        assert _register(client).status_code == 201

        # Missing CSRF header -> 403
        no_csrf = client.post(
            "/api/categories",
            json={"name": "TestCat", "color": "#112233", "monthly_budget": 1000},
        )
        assert no_csrf.status_code == 403

        # Mismatched CSRF header -> 403
        bad_csrf = client.post(
            "/api/categories",
            json={"name": "TestCat", "color": "#112233", "monthly_budget": 1000},
            headers={"X-CSRF-Token": "wrong-token"},
        )
        assert bad_csrf.status_code == 403

        # Valid CSRF header -> 200
        ok_csrf = client.post(
            "/api/categories",
            json={"name": "TestCat", "color": "#112233", "monthly_budget": 1000},
            headers=_csrf_headers(client),
        )
        assert ok_csrf.status_code == 200


def test_rate_limiting_login_and_register(auth_env):
    with TestClient(app) as client:
        for i in range(5):
            r = _register(client, email=f"u{i}@example.com")
            assert r.status_code == 201
        blocked_reg = _register(client, email="u99@example.com")
        assert blocked_reg.status_code == 429
        assert "Retry-After" in blocked_reg.headers

        for _ in range(10):
            r = client.post(
                "/api/auth/login",
                json={"email": "u0@example.com", "password": "WrongPassword!"},
            )
            assert r.status_code == 401
        blocked_login = client.post(
            "/api/auth/login",
            json={"email": "u0@example.com", "password": "WrongPassword!"},
        )
        assert blocked_login.status_code == 429
        assert "Retry-After" in blocked_login.headers


def test_route_enforcement_when_enabled(auth_env):
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/version").status_code == 200
        st = client.get("/api/auth/status")
        assert st.status_code == 200
        assert st.json()["auth_enabled"] is True
        assert st.json()["authenticated"] is False

        for path in [
            "/api/settings",
            "/api/transactions",
            "/api/analytics/summary",
            "/api/categories",
            "/api/projections",
            "/api/uploads",
        ]:
            assert client.get(path).status_code == 401, f"Expected 401 on {path}"

        assert _register(client).status_code == 201
        assert client.get("/api/settings").status_code == 200
        assert client.get("/api/categories").status_code == 200


def test_fail_closed_missing_or_short_jwt_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "failclosed.db"))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "too-short")
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass


def test_migration_v6_to_v7_preserves_data(tmp_path, monkeypatch):
    db_path = tmp_path / "v6.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_path))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "0")

    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            color TEXT NOT NULL DEFAULT '#64748b',
            monthly_budget INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO categories (name, color, monthly_budget, sort_order)
        VALUES ('MiCategoriaV6', '#123456', 50000, 1);
        PRAGMA user_version = 6;
        """
    )
    conn.commit()
    conn.close()

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200

    with get_conn(db_path) as check_conn:
        ver = check_conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 7
        tables = {
            r[0]
            for r in check_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "users" in tables
        assert "refresh_tokens" in tables
        indexes = {
            r[0]
            for r in check_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_refresh_tokens_user_id" in indexes
        assert "idx_refresh_tokens_family_id" in indexes
        assert "idx_refresh_tokens_expires_at" in indexes
        cat = check_conn.execute(
            "SELECT name FROM categories WHERE name='MiCategoriaV6'"
        ).fetchone()
        assert cat is not None


def test_logout_all_and_change_password_revoke_access_jwt_via_token_version(auth_env):
    with TestClient(app) as client:
        assert _register(client).status_code == 201
        old_access = client.cookies.get(auth_mod.ACCESS_COOKIE)
        assert client.get("/api/auth/me").status_code == 200

        resp = client.post("/api/auth/logout-all", headers=_csrf_headers(client))
        assert resp.status_code == 200

        client.cookies.set(auth_mod.ACCESS_COOKIE, old_access, path="/api")
        assert client.get("/api/auth/me").status_code == 401


def test_refresh_token_claim_cannot_be_consumed_twice(auth_env):
    with TestClient(app) as client:
        assert _register(client).status_code == 201
        raw = client.cookies.get(auth_mod.REFRESH_COOKIE)
        with get_conn() as conn:
            conn.execute("UPDATE refresh_tokens SET revoked_at = NULL")
            first = auth_mod.rotate_refresh_token(conn, raw)
            assert first[0].email == "user@example.com"
            with pytest.raises(auth_mod.HTTPException) as exc:
                auth_mod.rotate_refresh_token(conn, raw)
            assert exc.value.status_code == 401


def test_cross_origin_mutation_rejected_and_same_origin_allowed(auth_env, monkeypatch):
    with TestClient(app) as client:
        assert _register(client).status_code == 201
        headers = _csrf_headers(client)
        bad = client.post("/api/auth/logout", headers={**headers, "Origin": "https://evil.example"})
        assert bad.status_code == 403
        ok = client.post("/api/auth/logout", headers={**headers, "Origin": "http://testserver"})
        assert ok.status_code == 200

        monkeypatch.setenv("ALLOWED_ORIGINS", "https://app.example.com")
        assert _register(client, email="b@example.com").status_code == 201
        allowed = client.post(
            "/api/auth/logout",
            headers={**_csrf_headers(client), "Origin": "https://app.example.com"},
        )
        assert allowed.status_code == 200


def test_security_headers_present(auth_env):
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["X-Frame-Options"] == "DENY"
        assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]


def test_bounded_upload_read_rejects_oversize():
    import asyncio
    import io

    from fastapi import HTTPException, UploadFile

    from app.routers.uploads import _read_upload_bounded

    up = UploadFile(filename="x.pdf", file=io.BytesIO(b"a" * 3000))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_read_upload_bounded(up, 2048))
    assert exc.value.status_code == 413
    ok = UploadFile(filename="x.pdf", file=io.BytesIO(b"a" * 100))
    assert len(asyncio.run(_read_upload_bounded(ok, 2048))) == 100
