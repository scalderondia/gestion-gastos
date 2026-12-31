from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import subprocess

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.auth import is_cookie_secure, validate_auth_config
from app.billing import validate_billing_config
from app.db import init_db
from app.db_runtime import validate_runtime_config
from app.migrations import migrate
from app.pg import check_pg_health, dispose_engine, is_postgres_enabled
from app.routers import analytics, auth, billing, categories, privacy, projections, reconciliations, settings, transactions, uploads
from app.seed_data import seed_initial_data, sync_missing_rules
from app.static_assets import render_index_html
from app.storage import check_r2_health, is_r2_enabled, reset_storage_client, validate_storage_config

STATIC_DIR = Path(__file__).resolve().parent / "static"
VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def _read_app_version() -> str:
    """Read the semantic version from the latest git v* tag, or fallback to VERSION."""
    repo_root = Path(__file__).resolve().parent.parent
    try:
        tag = subprocess.check_output(
            ["git", "-C", str(repo_root), "describe", "--tags", "--match", "v*", "--abbrev=0"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if tag:
            return tag.lstrip("v")
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        value = VERSION_FILE.read_text(encoding="utf-8").strip()
        return value or "0.0.0-dev"
    except OSError:
        return "0.0.0-dev"


APP_VERSION = _read_app_version()

@asynccontextmanager
async def lifespan(_: FastAPI):
    validate_runtime_config()
    validate_auth_config()
    validate_billing_config()
    validate_storage_config()
    if not is_postgres_enabled():
        init_db()
        seed_initial_data()
        migrate()
        sync_missing_rules()
    yield
    reset_storage_client()
    if is_postgres_enabled():
        dispose_engine()


app = FastAPI(title="Gestión Gastos", version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'",
    )
    if is_cookie_secure():
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


@app.get("/api/version")
def get_version() -> dict[str, str]:
    """Return the active application version."""
    return {"version": APP_VERSION}
@app.get("/")
def serve_index():
    headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    return HTMLResponse(render_index_html(STATIC_DIR), headers=headers)


@app.get("/api/health")
def health():
    payload = {"status": "ok"}
    if is_postgres_enabled():
        payload["postgres"] = "ok" if check_pg_health() else "unreachable"
    if is_r2_enabled():
        payload["r2"] = "ok" if check_r2_health() else "unreachable"
    return payload


app.include_router(auth.router)
app.include_router(billing.router)
app.include_router(settings.router)
app.include_router(uploads.router)
app.include_router(transactions.router)
app.include_router(categories.router)
app.include_router(analytics.router)
app.include_router(projections.router)
app.include_router(privacy.router)
app.include_router(reconciliations.router)
