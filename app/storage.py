"""Cloudflare R2 (S3-compatible) object storage client and validation helpers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import threading
from typing import Any, Literal
import uuid

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

DEFAULT_MAX_PDF_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_RECEIPT_BYTES = 10 * 1024 * 1024
MIN_PRESIGNED_TTL = 60
MAX_PRESIGNED_TTL = 3600
DEFAULT_PRESIGNED_TTL = 300

_TENANT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9._-]")

_RECEIPT_EXT_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


class StorageError(RuntimeError):
    """Base exception for object storage errors."""


class StorageNotConfiguredError(StorageError):
    """Raised when R2 storage is requested but not configured."""


class StorageObjectNotFoundError(StorageError):
    """Raised when an object does not exist in R2."""


class StorageValidationError(StorageError):
    """Raised when an uploaded file fails size or content validation."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class StorageConfig:
    endpoint_url: str
    access_key_id: str
    secret_access_key: str
    bucket_name: str
    region: str = "auto"
    key_prefix: str = ""
    presigned_url_ttl: int = DEFAULT_PRESIGNED_TTL
    max_pdf_bytes: int = DEFAULT_MAX_PDF_BYTES
    max_receipt_bytes: int = DEFAULT_MAX_RECEIPT_BYTES


@dataclass(frozen=True)
class StoredObject:
    key: str
    bucket: str
    size_bytes: int
    content_type: str
    sha256: str
    etag: str | None = None


def _env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_flag(name: str, default: str = "0") -> bool:
    return _env_str(name, default).lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def get_max_pdf_bytes() -> int:
    return max(1024, _env_int("R2_MAX_PDF_BYTES", DEFAULT_MAX_PDF_BYTES))


def get_max_receipt_bytes() -> int:
    return max(1024, _env_int("R2_MAX_RECEIPT_BYTES", DEFAULT_MAX_RECEIPT_BYTES))


def _resolve_endpoint_url() -> str:
    explicit = _env_str("R2_ENDPOINT_URL").rstrip("/")
    if explicit:
        return explicit
    account_id = _env_str("R2_ACCOUNT_ID")
    if account_id:
        return f"https://{account_id}.r2.cloudflarestorage.com"
    return ""


def _has_any_core_r2_env() -> bool:
    return any(
        bool(_env_str(var))
        for var in (
            "R2_ACCOUNT_ID",
            "R2_ENDPOINT_URL",
            "R2_ACCESS_KEY_ID",
            "R2_SECRET_ACCESS_KEY",
            "R2_BUCKET_NAME",
        )
    )


def load_storage_config() -> StorageConfig | None:
    """Load R2 configuration from environment variables, or None if disabled."""
    endpoint_url = _resolve_endpoint_url()
    access_key_id = _env_str("R2_ACCESS_KEY_ID")
    secret_access_key = _env_str("R2_SECRET_ACCESS_KEY")
    bucket_name = _env_str("R2_BUCKET_NAME")

    if not (endpoint_url and access_key_id and secret_access_key and bucket_name):
        return None

    ttl = _env_int("R2_PRESIGNED_URL_TTL_SECONDS", DEFAULT_PRESIGNED_TTL)
    ttl = max(MIN_PRESIGNED_TTL, min(MAX_PRESIGNED_TTL, ttl))

    return StorageConfig(
        endpoint_url=endpoint_url,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        bucket_name=bucket_name,
        region=_env_str("R2_REGION", "auto") or "auto",
        key_prefix=_env_str("R2_KEY_PREFIX").strip("/"),
        presigned_url_ttl=ttl,
        max_pdf_bytes=get_max_pdf_bytes(),
        max_receipt_bytes=get_max_receipt_bytes(),
    )


def is_r2_enabled() -> bool:
    return load_storage_config() is not None


def validate_storage_config() -> None:
    """Validate R2 configuration at startup; fail closed on partial config or R2_REQUIRED=1."""
    cfg = load_storage_config()
    if cfg is not None:
        return
    if _has_any_core_r2_env():
        raise RuntimeError(
            "Incomplete Cloudflare R2 configuration: set R2_ACCOUNT_ID (or R2_ENDPOINT_URL), "
            "R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, and R2_BUCKET_NAME."
        )
    if _env_flag("R2_REQUIRED", "0"):
        raise RuntimeError("R2_REQUIRED=1 is set, but Cloudflare R2 credentials are not configured.")


def _sanitize_filename(filename: str) -> str:
    base = Path(filename or "file").name
    cleaned = _SAFE_CHAR_RE.sub("_", base).strip("._")
    if not cleaned:
        return "file"
    if len(cleaned) <= 80:
        return cleaned
    stem, ext = os.path.splitext(cleaned)
    ext = ext[:16]
    max_stem = max(1, 80 - len(ext))
    return f"{stem[:max_stem]}{ext}"


def build_object_key(
    kind: Literal["statement", "receipt"],
    *,
    tenant_id: str | None,
    filename: str,
    content_sha256: str,
    prefix: str = "",
) -> str:
    """Build a tenant-namespaced, traversal-safe object key."""
    tenant_seg = tenant_id if tenant_id else "local"
    if not _TENANT_RE.match(tenant_seg):
        raise StorageValidationError("Identificador de tenant inválido para almacenamiento.")

    now = datetime.now(timezone.utc)
    folder = "statements" if kind == "statement" else "receipts"
    safe_name = _sanitize_filename(filename)
    unique_part = f"{uuid.uuid4().hex[:12]}_{content_sha256[:12]}_{safe_name}"

    parts = []
    clean_prefix = prefix.strip("/")
    if clean_prefix:
        parts.append(clean_prefix)
    parts.extend(["tenants", tenant_seg, folder, f"{now:%Y}", f"{now:%m}", unique_part])
    return "/".join(parts)


def validate_pdf_bytes(content: bytes, *, max_bytes: int) -> None:
    """Validate non-empty PDF payload size and magic header."""
    if not content:
        raise StorageValidationError("El archivo PDF está vacío.", status_code=400)
    if len(content) > max_bytes:
        raise StorageValidationError(
            f"El archivo PDF excede el tamaño máximo permitido ({max_bytes} bytes).",
            status_code=413,
        )
    if not content.startswith(b"%PDF-"):
        raise StorageValidationError("El archivo no corresponde a un PDF válido.", status_code=400)


def _sniff_receipt_mime(content: bytes) -> str | None:
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_receipt_bytes(
    content: bytes,
    *,
    filename: str,
    declared_content_type: str | None,
    max_bytes: int,
) -> str:
    """Validate receipt size, magic bytes, and extension consistency; return canonical MIME type."""
    if not content:
        raise StorageValidationError("El comprobante está vacío.", status_code=400)
    if len(content) > max_bytes:
        raise StorageValidationError(
            f"El comprobante excede el tamaño máximo permitido ({max_bytes} bytes).",
            status_code=413,
        )

    detected_mime = _sniff_receipt_mime(content)
    if detected_mime is None:
        raise StorageValidationError(
            "Formato de comprobante no soportado. Usa PDF, JPEG, PNG o WebP.",
            status_code=400,
        )

    ext = Path(filename or "").suffix.lower()
    if ext and ext in _RECEIPT_EXT_MIME and _RECEIPT_EXT_MIME[ext] != detected_mime:
        raise StorageValidationError(
            "La extensión del archivo no coincide con su contenido real.",
            status_code=400,
        )
    if ext and ext not in _RECEIPT_EXT_MIME:
        raise StorageValidationError(
            "Extensión de comprobante no permitida. Usa .pdf, .jpg, .jpeg, .png o .webp.",
            status_code=400,
        )

    if declared_content_type:
        norm_declared = declared_content_type.split(";")[0].strip().lower()
        if norm_declared not in ("application/octet-stream", "") and norm_declared != detected_mime:
            # Allow image/jpg alias for image/jpeg
            if not (norm_declared == "image/jpg" and detected_mime == "image/jpeg"):
                raise StorageValidationError(
                    "El Content-Type declarado no coincide con el contenido del archivo.",
                    status_code=400,
                )

    return detected_mime


def _is_not_found_error(exc: ClientError) -> bool:
    code = str(exc.response.get("Error", {}).get("Code", ""))
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in {"NoSuchKey", "404", "NotFound"} or status == 404


class R2StorageClient:
    """Thin S3v4 wrapper around boto3 for Cloudflare R2."""

    def __init__(self, config: StorageConfig, s3_client: Any = None) -> None:
        self.config = config
        self._s3 = s3_client or boto3.client(
            "s3",
            endpoint_url=config.endpoint_url,
            aws_access_key_id=config.access_key_id,
            aws_secret_access_key=config.secret_access_key,
            region_name=config.region,
            config=BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=5,
                read_timeout=30,
            ),
        )

    def put_object(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> StoredObject:
        sha256 = hashlib.sha256(data).hexdigest()
        clean_meta = {str(k): str(v) for k, v in (metadata or {}).items() if v is not None}
        try:
            resp = self._s3.put_object(
                Bucket=self.config.bucket_name,
                Key=key,
                Body=data,
                ContentType=content_type,
                Metadata=clean_meta,
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"Error al subir objeto a R2: {exc}") from exc
        etag = resp.get("ETag")
        if isinstance(etag, str):
            etag = etag.strip('"')
        return StoredObject(
            key=key,
            bucket=self.config.bucket_name,
            size_bytes=len(data),
            content_type=content_type,
            sha256=sha256,
            etag=etag,
        )

    def get_object(self, key: str) -> tuple[bytes, str]:
        try:
            resp = self._s3.get_object(Bucket=self.config.bucket_name, Key=key)
        except ClientError as exc:
            if _is_not_found_error(exc):
                raise StorageObjectNotFoundError(f"Objeto no encontrado: {key}") from exc
            raise StorageError(f"Error al obtener objeto de R2: {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"Error al obtener objeto de R2: {exc}") from exc

        body = resp["Body"].read()
        content_type = resp.get("ContentType") or "application/octet-stream"
        return body, content_type

    def delete_object(self, key: str) -> None:
        try:
            self._s3.delete_object(Bucket=self.config.bucket_name, Key=key)
        except ClientError as exc:
            if _is_not_found_error(exc):
                return
            raise StorageError(f"Error al eliminar objeto de R2: {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"Error al eliminar objeto de R2: {exc}") from exc

    def head_object(self, key: str) -> dict[str, Any] | None:
        try:
            return self._s3.head_object(Bucket=self.config.bucket_name, Key=key)
        except ClientError as exc:
            if _is_not_found_error(exc):
                return None
            raise StorageError(f"Error al consultar metadata en R2: {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"Error al consultar metadata en R2: {exc}") from exc

    def generate_presigned_download_url(
        self,
        key: str,
        *,
        filename: str | None = None,
        expires_in: int | None = None,
        inline: bool = False,
    ) -> str:
        ttl = expires_in if expires_in is not None else self.config.presigned_url_ttl
        ttl = max(MIN_PRESIGNED_TTL, min(MAX_PRESIGNED_TTL, ttl))

        params: dict[str, Any] = {
            "Bucket": self.config.bucket_name,
            "Key": key,
        }
        if filename:
            safe_ascii = _SAFE_CHAR_RE.sub("_", Path(filename).name) or "download"
            disp_type = "inline" if inline else "attachment"
            params["ResponseContentDisposition"] = f'{disp_type}; filename="{safe_ascii}"'

        try:
            return self._s3.generate_presigned_url(
                "get_object",
                Params=params,
                ExpiresIn=ttl,
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"Error al generar URL firmada de R2: {exc}") from exc

    def check_health(self) -> bool:
        try:
            self._s3.head_bucket(Bucket=self.config.bucket_name)
            return True
        except Exception:
            return False


_client_lock = threading.Lock()
_cached_client: R2StorageClient | None = None
_cached_config: StorageConfig | None = None


def get_storage_client() -> R2StorageClient:
    global _cached_client, _cached_config
    cfg = load_storage_config()
    if cfg is None:
        raise StorageNotConfiguredError("Cloudflare R2 no está configurado.")
    with _client_lock:
        if _cached_client is None or _cached_config != cfg:
            _cached_client = R2StorageClient(cfg)
            _cached_config = cfg
        return _cached_client


def reset_storage_client() -> None:
    global _cached_client, _cached_config
    with _client_lock:
        _cached_client = None
        _cached_config = None


def check_r2_health() -> bool:
    if not is_r2_enabled():
        return False
    try:
        return get_storage_client().check_health()
    except Exception:
        return False
