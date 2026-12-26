from __future__ import annotations

import hashlib
import io
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app.db import get_conn
from app.pdf_parser import parse_falabella_lines


class FakeS3Client:
    """In-memory S3/R2 client implementing the boto3 methods used by R2StorageClient."""

    def __init__(self, *, fail_head_bucket: bool = False) -> None:
        self.objects: dict[str, dict] = {}
        self.fail_head_bucket = fail_head_bucket
        self.presigned_calls: list[dict] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str, Metadata=None):
        etag = hashlib.md5(Body).hexdigest()
        self.objects[Key] = {
            "Bucket": Bucket,
            "Body": Body,
            "ContentType": ContentType,
            "Metadata": dict(Metadata or {}),
            "ContentLength": len(Body),
            "ETag": f'"{etag}"',
        }
        return {"ETag": f'"{etag}"'}

    def get_object(self, *, Bucket: str, Key: str):
        obj = self.objects.get(Key)
        if obj is None or obj["Bucket"] != Bucket:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                "GetObject",
            )
        return {
            "Body": io.BytesIO(obj["Body"]),
            "ContentType": obj["ContentType"],
            "ContentLength": obj["ContentLength"],
            "ETag": obj["ETag"],
            "Metadata": obj["Metadata"],
        }

    def delete_object(self, *, Bucket: str, Key: str):
        obj = self.objects.get(Key)
        if obj is not None and obj["Bucket"] == Bucket:
            del self.objects[Key]
        return {}

    def head_object(self, *, Bucket: str, Key: str):
        obj = self.objects.get(Key)
        if obj is None or obj["Bucket"] != Bucket:
            raise ClientError(
                {"Error": {"Code": "404", "Message": "Not found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                "HeadObject",
            )
        return {
            "ContentType": obj["ContentType"],
            "ContentLength": obj["ContentLength"],
            "ETag": obj["ETag"],
            "Metadata": obj["Metadata"],
        }

    def head_bucket(self, *, Bucket: str):
        if self.fail_head_bucket:
            raise ClientError(
                {"Error": {"Code": "403", "Message": "Forbidden"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
                "HeadBucket",
            )
        return {}

    def generate_presigned_url(self, ClientMethod: str, Params: dict, ExpiresIn: int):
        self.presigned_calls.append(
            {"ClientMethod": ClientMethod, "Params": dict(Params), "ExpiresIn": ExpiresIn}
        )
        disp = Params.get("ResponseContentDisposition", "")
        return (
            f"https://r2.example.test/{Params['Bucket']}/{Params['Key']}"
            f"?X-Amz-Expires={ExpiresIn}&disp={disp}"
        )


def _clear_r2_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "R2_ACCOUNT_ID",
        "R2_ENDPOINT_URL",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "R2_BUCKET_NAME",
        "R2_REGION",
        "R2_KEY_PREFIX",
        "R2_PRESIGNED_URL_TTL_SECONDS",
        "R2_MAX_PDF_BYTES",
        "R2_MAX_RECEIPT_BYTES",
        "R2_REQUIRED",
    ):
        monkeypatch.delenv(var, raising=False)


def _configure_r2_env(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    _clear_r2_env(monkeypatch)
    monkeypatch.setenv("R2_ACCOUNT_ID", "acc-test-123")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setenv("R2_BUCKET_NAME", "gastos-private")
    for k, v in overrides.items():
        monkeypatch.setenv(k, v)


@pytest.fixture(autouse=True)
def _reset_storage_singleton():
    from app.storage import reset_storage_client

    reset_storage_client()
    yield
    reset_storage_client()


def _install_fake_r2(monkeypatch: pytest.MonkeyPatch, fake: FakeS3Client | None = None) -> FakeS3Client:
    from app.storage import R2StorageClient, load_storage_config

    fake_s3 = fake or FakeS3Client()
    cfg = load_storage_config()
    assert cfg is not None
    client = R2StorageClient(cfg, s3_client=fake_s3)
    monkeypatch.setattr("app.storage.get_storage_client", lambda: client)
    monkeypatch.setattr("app.routers.uploads.get_storage_client", lambda: client)
    return fake_s3


# ---------------------------------------------------------------------------
# 1. Configuration & Startup
# ---------------------------------------------------------------------------


def test_r2_disabled_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.storage import is_r2_enabled, validate_storage_config

    _clear_r2_env(monkeypatch)
    assert is_r2_enabled() is False
    validate_storage_config()

    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "t.db"))
    from app.main import app

    with TestClient(app) as c:
        res = c.get("/api/health")
        assert res.status_code == 200
        assert res.json() == {"status": "ok"}


def test_r2_config_account_id_and_endpoint_override(monkeypatch: pytest.MonkeyPatch):
    from app.storage import is_r2_enabled, load_storage_config

    _configure_r2_env(monkeypatch)
    assert is_r2_enabled() is True
    cfg = load_storage_config()
    assert cfg is not None
    assert cfg.endpoint_url == "https://acc-test-123.r2.cloudflarestorage.com"
    assert cfg.region == "auto"

    monkeypatch.setenv("R2_ENDPOINT_URL", "https://eu.r2.example.com/")
    cfg2 = load_storage_config()
    assert cfg2 is not None
    assert cfg2.endpoint_url == "https://eu.r2.example.com"


def test_r2_partial_config_and_required_flag(monkeypatch: pytest.MonkeyPatch):
    from app.storage import validate_storage_config

    _clear_r2_env(monkeypatch)
    monkeypatch.setenv("R2_BUCKET_NAME", "only-bucket")
    with pytest.raises(RuntimeError):
        validate_storage_config()

    _clear_r2_env(monkeypatch)
    monkeypatch.setenv("R2_REQUIRED", "1")
    with pytest.raises(RuntimeError):
        validate_storage_config()


def test_r2_presigned_ttl_clamping(monkeypatch: pytest.MonkeyPatch):
    from app.storage import load_storage_config

    _configure_r2_env(monkeypatch, R2_PRESIGNED_URL_TTL_SECONDS="10")
    assert load_storage_config().presigned_url_ttl == 60

    _configure_r2_env(monkeypatch, R2_PRESIGNED_URL_TTL_SECONDS="99999")
    assert load_storage_config().presigned_url_ttl == 3600


# ---------------------------------------------------------------------------
# 2. Object Key Builder & File Validation
# ---------------------------------------------------------------------------


def test_build_object_key_tenant_isolation_and_sanitization():
    from app.storage import build_object_key

    sha = "a" * 64
    k_auth = build_object_key(
        "statement",
        tenant_id="user_123-abc",
        filename="../../secret file (1).pdf",
        content_sha256=sha,
        prefix="/prod/",
    )
    assert k_auth.startswith("prod/tenants/user_123-abc/statements/")
    assert ".." not in k_auth
    assert k_auth.endswith("secret_file__1_.pdf")

    k_local = build_object_key(
        "receipt",
        tenant_id=None,
        filename="boleta.png",
        content_sha256=sha,
    )
    assert k_local.startswith("tenants/local/receipts/")
    assert k_local.endswith("_boleta.png")


def test_validate_pdf_bytes():
    from app.storage import StorageValidationError, validate_pdf_bytes

    validate_pdf_bytes(b"%PDF-1.4\n...", max_bytes=1024)

    with pytest.raises(StorageValidationError) as exc_empty:
        validate_pdf_bytes(b"", max_bytes=1024)
    assert exc_empty.value.status_code == 400

    with pytest.raises(StorageValidationError) as exc_bad:
        validate_pdf_bytes(b"<html>not a pdf</html>", max_bytes=1024)
    assert exc_bad.value.status_code == 400

    with pytest.raises(StorageValidationError) as exc_big:
        validate_pdf_bytes(b"%PDF-1.4" + b"0" * 100, max_bytes=50)
    assert exc_big.value.status_code == 413


def test_validate_receipt_bytes():
    from app.storage import StorageValidationError, validate_receipt_bytes

    assert (
        validate_receipt_bytes(
            b"%PDF-1.7\n", filename="doc.pdf", declared_content_type="application/pdf", max_bytes=1024
        )
        == "application/pdf"
    )
    assert (
        validate_receipt_bytes(
            b"\xff\xd8\xff\xe0abc", filename="foto.jpg", declared_content_type="image/jpeg", max_bytes=1024
        )
        == "image/jpeg"
    )
    assert (
        validate_receipt_bytes(
            b"\x89PNG\r\n\x1a\nabc", filename="cap.png", declared_content_type="image/png", max_bytes=1024
        )
        == "image/png"
    )
    assert (
        validate_receipt_bytes(
            b"RIFF\x00\x00\x00\x00WEBPabc", filename="img.webp", declared_content_type="image/webp", max_bytes=1024
        )
        == "image/webp"
    )

    # Spoofed extension: .png containing HTML
    with pytest.raises(StorageValidationError) as exc_spoof:
        validate_receipt_bytes(
            b"<html>evil</html>", filename="evil.png", declared_content_type="image/png", max_bytes=1024
        )
    assert exc_spoof.value.status_code == 400

    # Extension mismatch: JPEG bytes named .png
    with pytest.raises(StorageValidationError) as exc_mismatch:
        validate_receipt_bytes(
            b"\xff\xd8\xff\xe0abc", filename="photo.png", declared_content_type="image/png", max_bytes=1024
        )
    assert exc_mismatch.value.status_code == 400

    # Oversized
    with pytest.raises(StorageValidationError) as exc_size:
        validate_receipt_bytes(
            b"\x89PNG\r\n\x1a\n" + b"0" * 100, filename="big.png", declared_content_type="image/png", max_bytes=20
        )
    assert exc_size.value.status_code == 413


# ---------------------------------------------------------------------------
# 3. R2StorageClient Unit Tests
# ---------------------------------------------------------------------------


def test_r2_storage_client_roundtrip(monkeypatch: pytest.MonkeyPatch):
    from app.storage import R2StorageClient, StorageObjectNotFoundError, load_storage_config

    _configure_r2_env(monkeypatch)
    fake = FakeS3Client()
    client = R2StorageClient(load_storage_config(), s3_client=fake)

    payload = b"%PDF-1.4\nhello"
    stored = client.put_object("tenants/local/statements/test.pdf", payload, content_type="application/pdf")
    assert stored.sha256 == hashlib.sha256(payload).hexdigest()
    assert stored.size_bytes == len(payload)

    head = client.head_object(stored.key)
    assert head is not None
    assert head["ContentLength"] == len(payload)

    data, ctype = client.get_object(stored.key)
    assert data == payload
    assert ctype == "application/pdf"

    url_attach = client.generate_presigned_download_url(stored.key, filename="mi cartola.pdf", inline=False)
    assert "attachment" in url_attach
    url_inline = client.generate_presigned_download_url(stored.key, filename="mi cartola.pdf", inline=True)
    assert "inline" in url_inline

    client.delete_object(stored.key)
    client.delete_object(stored.key)  # idempotent
    assert client.head_object(stored.key) is None

    with pytest.raises(StorageObjectNotFoundError):
        client.get_object(stored.key)

    assert client.check_health() is True
    fake.fail_head_bucket = True
    assert client.check_health() is False


# ---------------------------------------------------------------------------
# 4. Bank PDF Upload Integration
# ---------------------------------------------------------------------------


SAMPLE_CMR_LINES = [
    "28 de noviembre de",
    "2026",
    "Número de tarjeta ******1111",
    "Próxima Facturación 29/11/2026",
    "FECHA DESCRIPCIÓN TITULAR/ADICIONAL MONTO CUOTAS PENDIENTES VALOR CUOTA",
    "02/11/2026 COMPRA SUPERMERCADO Titular $12.500 0 $12.500",
]


def test_pdf_upload_without_r2_and_download_url_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _clear_r2_env(monkeypatch)
    stmt = parse_falabella_lines(SAMPLE_CMR_LINES, metadata_text="\n".join(SAMPLE_CMR_LINES[:5]))
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        res = client.post("/api/uploads/pdf", files={"file": ("cmr.pdf", b"%PDF-1.4\n1", "application/pdf")})
    assert res.status_code == 200
    body = res.json()
    assert body["stored_in_r2"] is False
    assert body["storage_key"] is None

    dl = client.get(f"/api/uploads/{body['upload_id']}/download-url")
    assert dl.status_code == 404


def test_pdf_upload_with_r2_stores_object_and_returns_presigned_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _configure_r2_env(monkeypatch)
    fake = _install_fake_r2(monkeypatch)

    pdf_bytes = b"%PDF-1.4\nreal-content"
    stmt = parse_falabella_lines(SAMPLE_CMR_LINES, metadata_text="\n".join(SAMPLE_CMR_LINES[:5]))
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        res = client.post("/api/uploads/pdf", files={"file": ("cmr.pdf", pdf_bytes, "application/pdf")})
    assert res.status_code == 200
    body = res.json()
    assert body["stored_in_r2"] is True
    assert body["storage_key"] in fake.objects
    assert fake.objects[body["storage_key"]]["Body"] == pdf_bytes

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM uploads WHERE id = ?", (body["upload_id"],)).fetchone()
    assert row["storage_key"] == body["storage_key"]
    assert row["storage_bucket"] == "gastos-private"
    assert row["file_size_bytes"] == len(pdf_bytes)
    assert row["file_sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    assert row["content_type"] == "application/pdf"

    dl = client.get(f"/api/uploads/{body['upload_id']}/download-url")
    assert dl.status_code == 200
    dl_body = dl.json()
    assert dl_body["upload_id"] == body["upload_id"]
    assert dl_body["url"].startswith("https://r2.example.test/gastos-private/")
    assert dl_body["expires_in"] == 300


def test_pdf_parse_failure_does_not_upload_to_r2(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _configure_r2_env(monkeypatch)
    fake = _install_fake_r2(monkeypatch)

    with patch("app.routers.uploads.parse_falabella_pdf", side_effect=ValueError("corrupt pdf")):
        res = client.post("/api/uploads/pdf", files={"file": ("bad.pdf", b"%PDF-1.4\nbad", "application/pdf")})
    assert res.status_code == 400
    assert fake.objects == {}


def test_pdf_db_failure_cleans_up_r2_orphan(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _configure_r2_env(monkeypatch)
    fake = _install_fake_r2(monkeypatch)
    stmt = parse_falabella_lines(SAMPLE_CMR_LINES, metadata_text="\n".join(SAMPLE_CMR_LINES[:5]))

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated db error")

    monkeypatch.setattr("app.routers.uploads._resolve_credit_card_id", _boom)
    with patch("app.routers.uploads.parse_falabella_pdf", return_value=stmt):
        with pytest.raises(RuntimeError, match="simulated db error"):
            client.post("/api/uploads/pdf", files={"file": ("cmr.pdf", b"%PDF-1.4\n1", "application/pdf")})
    assert fake.objects == {}


# ---------------------------------------------------------------------------
# 5. Receipt Endpoints Integration
# ---------------------------------------------------------------------------


def test_receipts_require_r2_enabled(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _clear_r2_env(monkeypatch)
    res = client.post("/api/receipts", files={"file": ("boleta.png", b"\x89PNG\r\n\x1a\n123", "image/png")})
    assert res.status_code == 503


def test_receipts_crud_and_filtering(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _configure_r2_env(monkeypatch)
    fake = _install_fake_r2(monkeypatch)

    # Create a transaction to link against
    tx_res = client.post(
        "/api/transactions/manual",
        json={
            "purchase_date": "2026-11-05",
            "description": "Compra boleta",
            "account_type": "credit_cmr",
            "monto": 5000,
        },
    )
    assert tx_res.status_code == 200
    tx_id = tx_res.json()["id"]

    # Non-existent transaction_id -> 404 and nothing uploaded
    missing_tx = client.post(
        "/api/receipts",
        data={"transaction_id": "999999"},
        files={"file": ("boleta.png", b"\x89PNG\r\n\x1a\n123", "image/png")},
    )
    assert missing_tx.status_code == 404
    assert fake.objects == {}

    # Upload linked receipt
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-data"
    r1 = client.post(
        "/api/receipts",
        data={"transaction_id": str(tx_id), "notes": "Supermercado"},
        files={"file": ("boleta.png", png_bytes, "image/png")},
    )
    assert r1.status_code == 201
    rec1 = r1.json()
    assert rec1["transaction_id"] == tx_id
    assert rec1["content_type"] == "image/png"
    assert rec1["storage_key"] in fake.objects

    # Upload unlinked receipt
    r2 = client.post(
        "/api/receipts",
        files={"file": ("doc.pdf", b"%PDF-1.4\nreceipt", "application/pdf")},
    )
    assert r2.status_code == 201
    rec2 = r2.json()
    assert rec2["transaction_id"] is None

    # List all vs filtered
    all_recs = client.get("/api/receipts").json()
    assert len(all_recs) == 2
    filtered = client.get(f"/api/receipts?transaction_id={tx_id}").json()
    assert len(filtered) == 1
    assert filtered[0]["id"] == rec1["id"]

    # Presigned download URLs (attachment & inline)
    dl_attach = client.get(f"/api/receipts/{rec1['id']}/download-url?inline=false")
    assert dl_attach.status_code == 200
    assert "attachment" in dl_attach.json()["url"]

    dl_inline = client.get(f"/api/receipts/{rec1['id']}/download-url?inline=true")
    assert dl_inline.status_code == 200
    assert "inline" in dl_inline.json()["url"]

    # Delete receipt -> removes DB row and R2 object
    del_res = client.delete(f"/api/receipts/{rec1['id']}")
    assert del_res.status_code == 200
    assert del_res.json() == {"deleted": True, "id": rec1["id"]}
    assert rec1["storage_key"] not in fake.objects
    assert client.get(f"/api/receipts/{rec1['id']}/download-url").status_code == 404


def test_receipts_auth_tenant_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _configure_r2_env(monkeypatch)
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "auth_r2.db"))
    monkeypatch.setenv("GASTOS_AUTH_ENABLED", "1")
    monkeypatch.setenv("JWT_SECRET", "s" * 40)
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("ARGON2_TIME_COST", "1")
    monkeypatch.setenv("ARGON2_MEMORY_COST", "1024")
    monkeypatch.setenv("ARGON2_PARALLELISM", "1")

    fake = _install_fake_r2(monkeypatch)
    from app.main import app

    with TestClient(app) as tc:
        # Unauthenticated -> 401
        unauth = tc.post(
            "/api/receipts",
            files={"file": ("b.png", b"\x89PNG\r\n\x1a\n123", "image/png")},
        )
        assert unauth.status_code == 401

        reg = tc.post(
            "/api/auth/register",
            json={"email": "r2user@example.com", "password": "strong-password-123"},
        )
        assert reg.status_code == 201
        user_id = reg.json()["user"]["id"]
        csrf = tc.cookies.get("gg_csrf_token")
        assert csrf

        res = tc.post(
            "/api/receipts",
            headers={"X-CSRF-Token": csrf},
            files={"file": ("b.png", b"\x89PNG\r\n\x1a\n123", "image/png")},
        )
        assert res.status_code == 201
        key = res.json()["storage_key"]
        assert key.startswith(f"tenants/{user_id}/receipts/")
        assert key in fake.objects


# ---------------------------------------------------------------------------
# 6. Health Endpoint
# ---------------------------------------------------------------------------


def test_health_reports_r2_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _configure_r2_env(monkeypatch)
    monkeypatch.setenv("GASTOS_DB_PATH", str(tmp_path / "health.db"))
    fake = _install_fake_r2(monkeypatch)

    from app.main import app

    with TestClient(app) as tc:
        r_ok = tc.get("/api/health")
        assert r_ok.status_code == 200
        assert r_ok.json()["r2"] == "ok"

        fake.fail_head_bucket = True
        r_bad = tc.get("/api/health")
        assert r_bad.status_code == 200
        assert r_bad.json()["r2"] == "unreachable"


# ---------------------------------------------------------------------------
# 7. SQLite Migration v7 -> v8 Lifespan Test
# ---------------------------------------------------------------------------


def test_sqlite_migration_v7_to_v8_preserves_legacy_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from app.db import SCHEMA_SQL

    db_file = tmp_path / "legacy_v7.db"
    # Build a v7 database without the new storage columns on uploads and without receipts
    legacy_schema = SCHEMA_SQL
    for col_line in (
        "    storage_key TEXT,\n",
        "    storage_bucket TEXT,\n",
        "    file_size_bytes INTEGER,\n",
        "    file_sha256 TEXT,\n",
        "    content_type TEXT,\n",
    ):
        legacy_schema = legacy_schema.replace(col_line, "")

    conn = sqlite3.connect(str(db_file))
    conn.executescript(legacy_schema)
    conn.execute("DROP TABLE IF EXISTS receipts")
    conn.execute("INSERT INTO uploads (filename, account_type) VALUES ('legacy.pdf', 'credit_cmr')")
    conn.execute("PRAGMA user_version = 7")
    conn.commit()
    conn.close()

    _clear_r2_env(monkeypatch)
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    from app.main import app

    with TestClient(app) as tc:
        with get_conn(db_file) as c:
            ver = c.execute("PRAGMA user_version").fetchone()[0]
            assert ver >= 8
            up_cols = {r[1] for r in c.execute("PRAGMA table_info(uploads)").fetchall()}
            assert {"storage_key", "storage_bucket", "file_size_bytes", "file_sha256", "content_type"}.issubset(up_cols)
            rec_tbl = c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='receipts'"
            ).fetchone()
            assert rec_tbl is not None
            idx_names = {
                r[0]
                for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            assert {"idx_uploads_storage_key", "idx_receipts_transaction_id", "idx_receipts_sha256"}.issubset(
                idx_names
            )
            legacy_row = c.execute("SELECT id, filename, storage_key FROM uploads WHERE filename='legacy.pdf'").fetchone()
            assert legacy_row is not None
            assert legacy_row["storage_key"] is None
            legacy_id = legacy_row["id"]

        dl = tc.get(f"/api/uploads/{legacy_id}/download-url")
        assert dl.status_code == 404
