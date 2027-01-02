"""Base de integración con la CLI `agy`, paquetes de contexto compactos y caché LRU."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import threading
from typing import Any, Iterator, Literal, Mapping, TypeVar
from urllib.parse import quote

from pydantic import BaseModel, ValidationError

from app.analytics import compute_month_pacing, compute_net_worth
from app.db import get_db_path
from app.helpers import _read_workspace
from app.projections import build_installment_projections, compute_credit_cards_usage

T = TypeVar("T", bound=BaseModel)

VALID_AI_SECTIONS = frozenset(
    {"overview", "credit_cards", "projections", "net_worth", "transactions_summary"}
)

_DEFAULT_BINARY = "agy"
_DEFAULT_TIMEOUT_SECONDS = 60
_DEFAULT_CACHE_MAX_SIZE = 64
_MAX_ERROR_SNIPPET = 500
_VALID_OUTPUT_FORMATS = ("text", "json", "stream-json")
OutputFormat = Literal["text", "json", "stream-json"]
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


class AgyError(RuntimeError):
    """Error base para invocaciones de la CLI `agy`."""

    code: str = "agy_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class AgyUnavailableError(AgyError):
    code = "agy_unavailable"


class AgyTimeoutError(AgyError):
    code = "agy_timeout"


class AgyExecutionError(AgyError):
    code = "agy_execution_error"


class AgyOutputParseError(AgyError):
    code = "agy_output_parse_error"


def get_agy_config() -> dict[str, Any]:
    """Lee la configuración de ejecución de `agy` desde variables de entorno."""
    binary = (os.environ.get("AGY_CLI_BIN") or _DEFAULT_BINARY).strip() or _DEFAULT_BINARY
    raw_timeout = (os.environ.get("AGY_TIMEOUT_SECONDS") or "").strip()
    try:
        timeout_seconds = int(raw_timeout) if raw_timeout else _DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        timeout_seconds = _DEFAULT_TIMEOUT_SECONDS
    timeout_seconds = max(1, min(timeout_seconds, 600))

    model = (os.environ.get("AGY_MODEL") or "").strip() or None
    effort = (os.environ.get("AGY_EFFORT") or "").strip() or None
    return {
        "binary": binary,
        "timeout_seconds": timeout_seconds,
        "model": model,
        "effort": effort,
    }


def resolve_agy_binary(binary: str | None = None) -> str | None:
    """Devuelve la ruta absoluta de la CLI `agy` si está disponible en PATH."""
    target = (binary or get_agy_config()["binary"]).strip()
    if not target:
        return None
    return shutil.which(target)


@contextmanager
def get_readonly_sqlite_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Abre SQLite en estricto modo solo lectura (`file:...?mode=ro` + `PRAGMA query_only`)."""
    path = (db_path or get_db_path()).resolve()
    uri = f"file:{quote(path.as_posix(), safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        yield conn
    finally:
        conn.close()


class AICache:
    """Caché LRU en memoria con tamaño acotado y estadísticas básicas."""

    def __init__(self, max_size: int = _DEFAULT_CACHE_MAX_SIZE) -> None:
        self._max_size = max(1, int(max_size))
        self._store: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    def get(self, key: str) -> tuple[bool, Any]:
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
                self._hits += 1
                return True, self._store[key]
            self._misses += 1
            return False, None

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
                self._store[key] = value
                return
            self._store[key] = value
            while len(self._store) > self._max_size:
                self._store.popitem(last=False)
                self._evictions += 1

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._hits = 0
            self._misses = 0
            self._evictions = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._store),
                "max_size": self._max_size,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
            }


_ai_cache = AICache(max_size=_DEFAULT_CACHE_MAX_SIZE)


def get_ai_cache() -> AICache:
    """Devuelve la instancia global de caché en memoria para consultas AI."""
    return _ai_cache


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def compute_data_fingerprint(conn: Any, *, user_id: str | None = None) -> dict[str, Any]:
    """Calcula un fingerprint determinista de datos a partir de `transactions` y `uploads`."""
    tx_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MAX(updated_at) AS max_updated FROM transactions"
    ).fetchone()
    up_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MAX(uploaded_at) AS max_uploaded FROM uploads"
    ).fetchone()

    tx_count = int(tx_row["cnt"] or 0) if tx_row else 0
    tx_max_updated = str(tx_row["max_updated"]) if tx_row and tx_row["max_updated"] is not None else ""
    up_count = int(up_row["cnt"] or 0) if up_row else 0
    up_max_uploaded = str(up_row["max_uploaded"]) if up_row and up_row["max_uploaded"] is not None else ""

    tenant_key = str(user_id) if user_id is not None else "local"
    raw = {
        "user_id": tenant_key,
        "tx_count": tx_count,
        "tx_max_updated": tx_max_updated,
        "up_count": up_count,
        "up_max_uploaded": up_max_uploaded,
    }
    digest = hashlib.sha256(_canonical_json(raw).encode("utf-8")).hexdigest()
    return {
        "hash": digest,
        **raw,
    }


def build_cache_key(
    section: str,
    filters: Mapping[str, Any] | None,
    data_fingerprint: str | Mapping[str, Any],
    *,
    user_id: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    prompt: str | None = None,
) -> str:
    """Construye la clave SHA-256 aislando por `user_id`, sección, filtros y fingerprint."""
    fp_hash = data_fingerprint["hash"] if isinstance(data_fingerprint, Mapping) else str(data_fingerprint)
    tenant_key = str(user_id) if user_id is not None else "local"
    prompt_hash = (
        hashlib.sha256(prompt.strip().encode("utf-8")).hexdigest()
        if prompt is not None
        else None
    )
    payload = {
        "user_id": tenant_key,
        "section": str(section),
        "filters": dict(filters or {}),
        "data_fingerprint": fp_hash,
        "model": model or "",
        "effort": effort or "",
        "prompt_hash": prompt_hash or "",
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _resolve_target_month(conn: Any, month: str | None) -> str:
    if month:
        return month
    row = conn.execute(
        "SELECT MAX(billing_cycle) AS m FROM transactions WHERE billing_cycle IS NOT NULL"
    ).fetchone()
    if row and row["m"]:
        return str(row["m"])
    return date.today().strftime("%Y-%m")


def _summarize_month_transactions(
    conn: Any,
    month: str,
    *,
    account_type: str = "all",
    credit_card_id: int | None = None,
) -> dict[str, Any]:
    clauses = [
        "t.billing_cycle = ?",
        "COALESCE(t.exclude_from_summary, FALSE) = FALSE",
        "COALESCE(t.categorized_by, '') != 'split_parent'",
    ]
    params: list[Any] = [month]

    if account_type and account_type != "all":
        clauses.append("t.account_type = ?")
        params.append(account_type)
    if credit_card_id is not None:
        clauses.append("t.credit_card_id = ?")
        params.append(credit_card_id)

    where_sql = " AND ".join(clauses)

    totals_row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS tx_count,
            COALESCE(SUM(CASE WHEN t.tx_type = 'gasto' THEN t.valor_cuota ELSE 0 END), 0) AS total_gasto,
            COALESCE(SUM(CASE WHEN t.tx_type = 'ingreso' THEN ABS(t.monto) ELSE 0 END), 0) AS total_ingreso,
            COALESCE(SUM(CASE WHEN t.tx_type = 'terceros' THEN t.valor_cuota ELSE 0 END), 0) AS total_terceros,
            COALESCE(SUM(CASE WHEN t.categorized_by = 'uncategorized' THEN 1 ELSE 0 END), 0) AS uncategorized_count
        FROM transactions t
        WHERE {where_sql}
        """,
        params,
    ).fetchone()

    top_cats = conn.execute(
        f"""
        SELECT
            COALESCE(c.name, 'Sin categoría') AS category,
            SUM(t.valor_cuota) AS amount,
            COUNT(*) AS count
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE {where_sql} AND t.tx_type = 'gasto'
        GROUP BY COALESCE(c.name, 'Sin categoría')
        ORDER BY amount DESC
        LIMIT 8
        """,
        params,
    ).fetchall()

    return {
        "month": month,
        "tx_count": int(totals_row["tx_count"] or 0) if totals_row else 0,
        "total_gasto": int(totals_row["total_gasto"] or 0) if totals_row else 0,
        "total_ingreso": int(totals_row["total_ingreso"] or 0) if totals_row else 0,
        "total_terceros": int(totals_row["total_terceros"] or 0) if totals_row else 0,
        "uncategorized_count": int(totals_row["uncategorized_count"] or 0) if totals_row else 0,
        "top_categories": [
            {
                "category": str(r["category"]),
                "amount": int(r["amount"] or 0),
                "count": int(r["count"] or 0),
            }
            for r in top_cats
        ],
    }


def _compact_credit_cards_usage(
    conn: Any,
    *,
    reference_cycle: str,
    credit_card_id: int | None = None,
) -> dict[str, Any]:
    raw_cards = compute_credit_cards_usage(
        conn,
        reference_cycle=reference_cycle,
        credit_card_id=credit_card_id,
    )
    cards = [
        {
            "credit_card_id": c.get("credit_card_id"),
            "name": c.get("name"),
            "bank": c.get("bank"),
            "credit_limit": int(c.get("credit_limit") or 0),
            "used_amount": int(c.get("used_limit") or 0),
            "available_amount": c.get("available_limit"),
            "usage_pct": c.get("utilization_pct"),
            "current_cycle_due": int(c.get("current_cycle_due") or 0),
            "active_plans_count": int(c.get("active_plans_count") or 0),
            "is_legacy": bool(c.get("credit_card_id") is None),
        }
        for c in raw_cards
    ]
    total_limit = sum(c["credit_limit"] for c in cards)
    total_used = sum(c["used_amount"] for c in cards)
    return {
        "reference_cycle": reference_cycle,
        "totals": {
            "credit_limit": total_limit,
            "used_amount": total_used,
            "available_amount": (total_limit - total_used) if total_limit > 0 else None,
        },
        "cards": cards,
    }


def build_context_packet(
    conn: Any,
    section: str = "overview",
    *,
    month: str | None = None,
    account_type: str = "all",
    credit_card_id: int | None = None,
    extra_filters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Construye un paquete de contexto JSON compacto reutilizando helpers y analítica."""
    if section not in VALID_AI_SECTIONS:
        raise ValueError(f"Sección AI no soportada: {section}")

    target_month = _resolve_target_month(conn, month)
    workspace = _read_workspace(conn)

    packet: dict[str, Any] = {
        "section": section,
        "month": target_month,
        "currency": workspace.get("default_currency", "CLP"),
        "filters": {
            "month": target_month,
            "account_type": account_type or "all",
            "credit_card_id": credit_card_id,
            **(dict(extra_filters or {})),
        },
        "pacing": compute_month_pacing(target_month),
    }

    if section == "overview":
        packet["summary"] = _summarize_month_transactions(
            conn,
            target_month,
            account_type=account_type,
            credit_card_id=credit_card_id,
        )
        packet["credit_cards"] = _compact_credit_cards_usage(
            conn,
            reference_cycle=target_month,
            credit_card_id=credit_card_id,
        )
        packet["net_worth"] = compute_net_worth(conn, credit_card_id=credit_card_id)
    elif section == "transactions_summary":
        packet["summary"] = _summarize_month_transactions(
            conn,
            target_month,
            account_type=account_type,
            credit_card_id=credit_card_id,
        )
    elif section == "credit_cards":
        packet["credit_cards"] = _compact_credit_cards_usage(
            conn,
            reference_cycle=target_month,
            credit_card_id=credit_card_id,
        )
    elif section == "net_worth":
        packet["net_worth"] = compute_net_worth(conn, credit_card_id=credit_card_id)
    elif section == "projections":
        proj = build_installment_projections(
            conn,
            reference_cycle=target_month,
            months_ahead=6,
            credit_card_id=credit_card_id,
        )
        packet["projections"] = {
            "reference_cycle": target_month,
            "months": [
                {
                    "month": m.get("month"),
                    "total_cuotas": int(m.get("own_total", 0) or 0),
                    "total_terceros": int(m.get("third_party_total", 0) or 0),
                    "items_count": len(m.get("items") or []),
                }
                for m in (proj.get("months") or [])[:6]
            ],
        }

    return packet


def extract_json_payload(raw_text: str) -> Any:
    """Extrae JSON de texto plano o envuelto en bloques markdown ```json ... ```."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise AgyOutputParseError("Respuesta vacía de la CLI agy.")

    fenced_match = _FENCED_JSON_RE.search(cleaned)
    candidates = []
    if fenced_match:
        candidates.append(fenced_match.group(1).strip())
    candidates.append(cleaned)

    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue

    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        try:
            return json.loads(cleaned[first_brace : last_brace + 1])
        except json.JSONDecodeError:
            pass

    first_bracket = cleaned.find("[")
    last_bracket = cleaned.rfind("]")
    if first_bracket != -1 and last_bracket > first_bracket:
        try:
            return json.loads(cleaned[first_bracket : last_bracket + 1])
        except json.JSONDecodeError:
            pass

    raise AgyOutputParseError("No se pudo extraer un JSON válido de la respuesta.")


def parse_structured_output(raw_text: str, model_cls: type[T]) -> T:
    """Extrae y valida una salida JSON estructurada usando un modelo Pydantic."""
    payload = extract_json_payload(raw_text)
    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        raise AgyOutputParseError(f"La respuesta JSON no cumple el esquema esperado: {exc}") from exc


def build_prompt_with_context(user_prompt: str, context_packet: Mapping[str, Any]) -> str:
    """Combina la instrucción del usuario con el paquete de contexto JSON compacto."""
    context_json = _canonical_json(context_packet)
    return (
        "Eres un asistente de análisis financiero personal de solo lectura.\n"
        "Responde en español de forma concisa y precisa usando únicamente el contexto JSON proporcionado.\n"
        "No intentes modificar archivos, ejecutar comandos ni alterar bases de datos.\n\n"
        f"CONTEXTO_JSON:\n{context_json}\n\n"
        f"SOLICITUD:\n{user_prompt.strip()}"
    )


def get_agy_status(*, data_fingerprint: str | None = None) -> dict[str, Any]:
    """Devuelve el estado actual de disponibilidad de `agy`, configuración y caché."""
    cfg = get_agy_config()
    resolved = resolve_agy_binary(cfg["binary"])
    return {
        "available": resolved is not None,
        "binary": cfg["binary"],
        "resolved_path": resolved,
        "model": cfg["model"],
        "effort": cfg["effort"],
        "timeout_seconds": cfg["timeout_seconds"],
        "cache": _ai_cache.stats(),
        "data_fingerprint": data_fingerprint,
    }


def _truncate_snippet(text: str | None) -> str:
    raw = (text or "").strip()
    if len(raw) <= _MAX_ERROR_SNIPPET:
        return raw
    return raw[:_MAX_ERROR_SNIPPET] + "..."


def run_agy(
    prompt: str,
    *,
    timeout_seconds: int | None = None,
    model: str | None = None,
    effort: str | None = None,
    output_format: OutputFormat = "text",
) -> str:
    """Ejecuta `agy --print` mediante `subprocess.run` con timeout y manejo limpio de errores."""
    if output_format not in _VALID_OUTPUT_FORMATS:
        raise ValueError(f"output_format no soportado: {output_format}")

    cfg = get_agy_config()
    binary = cfg["binary"]
    resolved = resolve_agy_binary(binary)
    if not resolved:
        raise AgyUnavailableError(f"CLI '{binary}' no está disponible en el entorno.")

    effective_timeout = int(timeout_seconds if timeout_seconds is not None else cfg["timeout_seconds"])
    effective_timeout = max(1, min(effective_timeout, 600))
    effective_model = model if model is not None else cfg["model"]
    effective_effort = effort if effort is not None else cfg["effort"]

    cmd = [
        resolved,
        "--print",
        "--disable-slash-commands",
        "--sandbox",
        "--output-format",
        output_format,
        "--print-timeout",
        f"{effective_timeout}s",
    ]
    if effective_model:
        cmd.extend(["--model", effective_model])
    if effective_effort:
        cmd.extend(["--effort", effective_effort])
    cmd.extend(["--", prompt])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=effective_timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AgyUnavailableError(f"CLI '{binary}' no encontrada al ejecutar.") from exc
    except subprocess.TimeoutExpired as exc:
        raise AgyTimeoutError(f"La invocación de agy excedió el timeout de {effective_timeout}s.") from exc

    if proc.returncode != 0:
        detail = _truncate_snippet(proc.stderr) or _truncate_snippet(proc.stdout) or f"exit code {proc.returncode}"
        raise AgyExecutionError(f"agy finalizó con código {proc.returncode}: {detail}")

    return (proc.stdout or "").strip()


def run_agy_structured(
    prompt: str,
    model_cls: type[T],
    *,
    timeout_seconds: int | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> T:
    """Ejecuta `agy` y valida la salida JSON contra un modelo Pydantic."""
    raw = run_agy(
        prompt,
        timeout_seconds=timeout_seconds,
        model=model,
        effort=effort,
        output_format="text",
    )
    return parse_structured_output(raw, model_cls)


def query_with_cache(
    conn: Any,
    *,
    prompt: str,
    section: str = "overview",
    month: str | None = None,
    account_type: str = "all",
    credit_card_id: int | None = None,
    user_id: str | None = None,
    use_cache: bool = True,
    allow_fallback: bool = True,
    cache: AICache | None = None,
    timeout_seconds: int | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    """Ejecuta una consulta AI de solo lectura con contexto compacto y caché invalidada por datos."""
    cfg = get_agy_config()
    effective_model = model if model is not None else cfg["model"]
    effective_effort = effort if effort is not None else cfg["effort"]
    active_cache = cache or _ai_cache

    context_packet = build_context_packet(
        conn,
        section=section,
        month=month,
        account_type=account_type,
        credit_card_id=credit_card_id,
    )
    fingerprint = compute_data_fingerprint(conn, user_id=user_id)
    cache_key = build_cache_key(
        section=section,
        filters=context_packet["filters"],
        data_fingerprint=fingerprint,
        user_id=user_id,
        model=effective_model,
        effort=effective_effort,
        prompt=prompt,
    )

    if use_cache:
        hit, cached_value = active_cache.get(cache_key)
        if hit:
            return {
                "ok": True,
                "section": section,
                "cached": True,
                "fallback": False,
                "model": effective_model,
                "cache_key": cache_key,
                "data_fingerprint": fingerprint["hash"],
                "response": cached_value,
                "error": None,
                "error_code": None,
            }

    full_prompt = build_prompt_with_context(prompt, context_packet)
    try:
        output = run_agy(
            full_prompt,
            timeout_seconds=timeout_seconds,
            model=effective_model,
            effort=effective_effort,
            output_format="text",
        )
    except AgyUnavailableError as exc:
        if not allow_fallback:
            raise
        return {
            "ok": False,
            "section": section,
            "cached": False,
            "fallback": True,
            "model": effective_model,
            "cache_key": cache_key,
            "data_fingerprint": fingerprint["hash"],
            "response": (
                "El asistente AI local (agy CLI) no está disponible en este entorno. "
                "Tus datos siguen intactos y puedes continuar usando los módulos de análisis."
            ),
            "error": str(exc),
            "error_code": exc.code,
        }

    if use_cache:
        active_cache.set(cache_key, output)

    return {
        "ok": True,
        "section": section,
        "cached": False,
        "fallback": False,
        "model": effective_model,
        "cache_key": cache_key,
        "data_fingerprint": fingerprint["hash"],
        "response": output,
        "error": None,
        "error_code": None,
    }
