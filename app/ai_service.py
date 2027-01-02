"""Base de integración con la CLI `agy`, paquetes de contexto compactos y caché LRU."""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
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
from app.categorizer import validate_regex_pattern
from app.db import get_db_path
from app.helpers import _read_workspace
from app.projections import build_installment_projections, compute_credit_cards_usage
from app.schemas import (
    AICategorySuggestionPayloadItem,
    AICategorySuggestionsPayload,
    AISuggestedRule,
    DashboardBriefAnomaly,
    DashboardBriefPayload,
    DashboardBriefRealVsNoise,
)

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
    cmd.append(f"--print={prompt}")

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


def _fmt_clp(amount: int) -> str:
    sign = "-" if amount < 0 else ""
    formatted = f"{abs(int(amount)):,}".replace(",", ".")
    return f"{sign}${formatted}"


def _normalize_merchant_name(desc: str | None) -> str:
    cleaned = re.sub(r"[^A-Z0-9\s]", " ", (desc or "").upper())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _build_scope_filters(
    *,
    account_type: str = "all",
    titular_adicional: str = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
) -> tuple[str, list[Any]]:
    clauses = ["COALESCE(t.categorized_by, '') != 'split_parent'"]
    params: list[Any] = []
    if account_type and account_type != "all":
        clauses.append("t.account_type = ?")
        params.append(account_type)
    if titular_adicional in ("Titular", "Adicional"):
        clauses.append("t.titular_adicional = ?")
        params.append(titular_adicional)
    if credit_card_id is not None:
        clauses.append("t.credit_card_id = ?")
        params.append(credit_card_id)
    if bank_account_id is not None:
        clauses.append("t.bank_account_id = ?")
        params.append(bank_account_id)
    return " AND ".join(clauses), params


def _descriptions_similar(desc_a: str, desc_b: str) -> bool:
    norm_a = _normalize_merchant_name(desc_a)
    norm_b = _normalize_merchant_name(desc_b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if (len(norm_a) >= 5 and norm_a in norm_b) or (len(norm_b) >= 5 and norm_b in norm_a):
        return True
    return SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.78


def detect_month_anomalies(
    conn: Any,
    month: str,
    *,
    account_type: str = "all",
    titular_adicional: str = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    max_items: int = 6,
) -> list[dict[str, Any]]:
    """Detecta anomalías deterministas del mes (duplicados, picos por categoría y comercios nuevos grandes)."""
    scope_sql, scope_params = _build_scope_filters(
        account_type=account_type,
        titular_adicional=titular_adicional,
        credit_card_id=credit_card_id,
        bank_account_id=bank_account_id,
    )

    cur_rows = conn.execute(
        f"""
        SELECT
            t.id,
            t.purchase_date,
            t.description_clean,
            t.valor_cuota,
            t.category_id,
            COALESCE(c.name, 'Sin categorizar') AS category_name
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.billing_cycle = ?
          AND t.tx_type = 'gasto'
          AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
          AND {scope_sql}
        ORDER BY t.purchase_date DESC, t.valor_cuota DESC
        """,
        [month, *scope_params],
    ).fetchall()

    if not cur_rows:
        return []

    prev_months_rows = conn.execute(
        f"""
        SELECT DISTINCT t.billing_cycle AS m
        FROM transactions t
        WHERE t.billing_cycle < ?
          AND t.tx_type = 'gasto'
          AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
          AND {scope_sql}
        ORDER BY m DESC
        LIMIT 6
        """,
        [month, *scope_params],
    ).fetchall()
    prev_months = [str(r["m"]) for r in prev_months_rows if r["m"]]
    prev_3m = prev_months[:3]

    anomalies: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    def _add(description: str, amount: int, tx_date: str, reason: str, explanation: str) -> None:
        key = (tx_date, _normalize_merchant_name(description), reason)
        if key in seen_keys:
            return
        seen_keys.add(key)
        anomalies.append(
            {
                "description": description,
                "amount": int(amount),
                "date": tx_date,
                "reason": reason,
                "explanation": explanation,
            }
        )

    # 1. Posibles duplicados: misma fecha, mismo monto positivo y descripción similar.
    by_date_amount: dict[tuple[str, int], list[Any]] = defaultdict(list)
    for r in cur_rows:
        amt = int(r["valor_cuota"] or 0)
        if amt <= 0:
            continue
        by_date_amount[(str(r["purchase_date"]), amt)].append(r)

    for (tx_date, amt), group in by_date_amount.items():
        if len(group) < 2:
            continue
        matched_ids: set[int] = set()
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                if int(a["id"]) == int(b["id"]):
                    continue
                if _descriptions_similar(str(a["description_clean"] or ""), str(b["description_clean"] or "")):
                    pair_key = int(b["id"])
                    if pair_key in matched_ids:
                        continue
                    matched_ids.add(pair_key)
                    desc_a = str(a["description_clean"] or "")
                    desc_b = str(b["description_clean"] or "")
                    _add(
                        description=desc_b or desc_a,
                        amount=amt,
                        tx_date=tx_date,
                        reason="posible_duplicado",
                        explanation=(
                            f"Se detectaron al menos 2 cargos por {_fmt_clp(amt)} el {tx_date} "
                            f"con descripciones muy similares ('{desc_a}' y '{desc_b}') que no fueron "
                            "bloqueados por la clave de deduplicación."
                        ),
                    )

    if prev_months:
        # 2. Monto inusual para la categoría respecto a los últimos 3 meses disponibles.
        placeholders_3m = ",".join("?" for _ in prev_3m)
        prev_cat_rows = conn.execute(
            f"""
            SELECT
                t.billing_cycle AS m,
                COALESCE(c.name, 'Sin categorizar') AS category_name,
                SUM(t.valor_cuota) AS total
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE t.billing_cycle IN ({placeholders_3m})
              AND t.tx_type = 'gasto'
              AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
              AND {scope_sql}
            GROUP BY t.billing_cycle, COALESCE(c.name, 'Sin categorizar')
            """,
            [*prev_3m, *scope_params],
        ).fetchall()

        cat_hist: dict[str, list[int]] = defaultdict(list)
        for pr in prev_cat_rows:
            cat_hist[str(pr["category_name"])].append(int(pr["total"] or 0))

        cur_cat_totals: dict[str, int] = defaultdict(int)
        cur_cat_top_tx: dict[str, Any] = {}
        for r in cur_rows:
            cname = str(r["category_name"])
            amt = int(r["valor_cuota"] or 0)
            cur_cat_totals[cname] += amt
            prev_top = cur_cat_top_tx.get(cname)
            if prev_top is None or amt > int(prev_top["valor_cuota"] or 0):
                cur_cat_top_tx[cname] = r

        for cname, cur_tot in cur_cat_totals.items():
            hist_vals = [v for v in cat_hist.get(cname, []) if v > 0]
            if not hist_vals:
                continue
            avg_prev = round(sum(hist_vals) / len(hist_vals))
            if avg_prev > 0 and cur_tot >= avg_prev * 1.6 and (cur_tot - avg_prev) >= 30000:
                pct_over = round(((cur_tot - avg_prev) / avg_prev) * 100)
                top_tx = cur_cat_top_tx[cname]
                _add(
                    description=f"{cname}: {top_tx['description_clean']}",
                    amount=cur_tot,
                    tx_date=str(top_tx["purchase_date"]),
                    reason="monto_inusual_categoria",
                    explanation=(
                        f"La categoría '{cname}' suma {_fmt_clp(cur_tot)} este mes, un +{pct_over}% "
                        f"sobre su promedio previo de {_fmt_clp(avg_prev)} ({len(hist_vals)} mes(es) "
                        f"anteriores). El mayor movimiento fue '{top_tx['description_clean']}' "
                        f"({_fmt_clp(int(top_tx['valor_cuota'] or 0))})."
                    ),
                )

        # 3. Comercios nuevos grandes que no aparecieron en los últimos 6 meses.
        placeholders_6m = ",".join("?" for _ in prev_months)
        prev_desc_rows = conn.execute(
            f"""
            SELECT DISTINCT t.description_clean
            FROM transactions t
            WHERE t.billing_cycle IN ({placeholders_6m})
              AND t.tx_type = 'gasto'
              AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
              AND {scope_sql}
            """,
            [*prev_months, *scope_params],
        ).fetchall()
        known_merchants = {
            _normalize_merchant_name(str(r["description_clean"] or ""))
            for r in prev_desc_rows
            if _normalize_merchant_name(str(r["description_clean"] or ""))
        }

        for r in cur_rows:
            amt = int(r["valor_cuota"] or 0)
            if amt < 40000:
                continue
            raw_desc = str(r["description_clean"] or "")
            norm = _normalize_merchant_name(raw_desc)
            if not norm or norm in known_merchants:
                continue
            if any(
                norm == km or (len(norm) >= 6 and norm in km) or (len(km) >= 6 and km in norm)
                for km in known_merchants
            ):
                continue
            _add(
                description=raw_desc,
                amount=amt,
                tx_date=str(r["purchase_date"]),
                reason="comercio_nuevo_grande",
                explanation=(
                    f"'{raw_desc}' es un cargo de {_fmt_clp(amt)} en un comercio que no registró "
                    f"movimientos en los últimos {len(prev_months)} meses analizados."
                ),
            )

    anomalies.sort(key=lambda x: (0 if x["reason"] == "posible_duplicado" else 1, -x["amount"]))
    return anomalies[:max_items]


def build_dashboard_brief_context(
    conn: Any,
    *,
    month: str | None = None,
    account_type: str = "all",
    titular_adicional: str = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
) -> dict[str, Any]:
    """Construye el contexto ejecutivo compacto para el briefing mensual y detección de anomalías."""
    target_month = _resolve_target_month(conn, month)
    workspace = _read_workspace(conn)
    scope_sql, scope_params = _build_scope_filters(
        account_type=account_type,
        titular_adicional=titular_adicional,
        credit_card_id=credit_card_id,
        bank_account_id=bank_account_id,
    )

    # Presupuesto mensual comprometido (respetando overrides mensuales si existen).
    categories = conn.execute("SELECT id, name, monthly_budget FROM categories").fetchall()
    overrides = {
        int(r["category_id"]): int(r["budget"])
        for r in conn.execute(
            "SELECT category_id, budget FROM monthly_category_budgets WHERE month = ?",
            (target_month,),
        ).fetchall()
    }
    eff_budget_by_cat_id = {
        int(c["id"]): overrides.get(int(c["id"]), int(c["monthly_budget"] or 0))
        for c in categories
    }
    total_budget = sum(eff_budget_by_cat_id.values())

    cur_rows = conn.execute(
        f"""
        SELECT
            t.id,
            t.purchase_date,
            t.tx_type,
            t.account_type,
            t.titular_adicional,
            t.valor_cuota,
            t.cuotas_pendientes,
            t.exclude_from_summary,
            t.category_id,
            COALESCE(c.name, 'Sin categorizar') AS category_name
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.billing_cycle = ?
          AND {scope_sql}
        """,
        [target_month, *scope_params],
    ).fetchall()

    row_ids_in_scope = {int(r["id"]) for r in cur_rows}
    dedup_payment_target_ids: set[int] = set()
    if account_type == "all" and row_ids_in_scope:
        confirmed_rec_rows = conn.execute(
            """
            SELECT source_tx_id, target_tx_id
            FROM transaction_reconciliations
            WHERE status = 'confirmed' AND kind = 'card_payment'
            """
        ).fetchall()
        for rr in confirmed_rec_rows:
            if int(rr["source_tx_id"]) in row_ids_in_scope and int(rr["target_tx_id"]) in row_ids_in_scope:
                dedup_payment_target_ids.add(int(rr["target_tx_id"]))

    own_spent = 0
    budgeted_spent = 0
    unbudgeted_spent = 0
    one_cuota_spent = 0
    installments_spent = 0
    third_party_total = 0
    adicional_spent = 0
    titular_spent = 0
    payments_total = 0
    income_total = 0
    tx_count = 0
    gasto_dates: list[str] = []
    cur_cat_totals: dict[str, int] = defaultdict(int)

    for r in cur_rows:
        if r["exclude_from_summary"]:
            continue
        tx_type = str(r["tx_type"] or "")
        vc = int(r["valor_cuota"] or 0)
        if tx_type in ("pago_tarjeta", "pago_anticipado"):
            if int(r["id"]) not in dedup_payment_target_ids:
                payments_total += abs(vc)
            continue
        if tx_type == "terceros":
            third_party_total += vc
            continue
        if tx_type == "ingreso":
            income_total += abs(vc)
            continue
        if tx_type == "gasto":
            own_spent += vc
            tx_count += 1
            cat_id_raw = r["category_id"]
            cat_budget = eff_budget_by_cat_id.get(int(cat_id_raw), 0) if cat_id_raw is not None else 0
            if cat_budget > 0:
                budgeted_spent += vc
            else:
                unbudgeted_spent += vc
            try:
                cp = int(r["cuotas_pendientes"] or 0)
            except (TypeError, ValueError):
                cp = 0
            if cp > 0:
                installments_spent += vc
            else:
                one_cuota_spent += vc
            pdate = str(r["purchase_date"] or "").strip()
            if pdate:
                gasto_dates.append(pdate)
            if str(r["titular_adicional"] or "") == "Adicional":
                adicional_spent += vc
            else:
                titular_spent += vc
            cur_cat_totals[str(r["category_name"])] += vc

    budget_used_pct = round((budgeted_spent / total_budget) * 100, 1) if total_budget > 0 else None
    gasto_dates.sort()
    cycle_date_range = (
        {"min_purchase_date": gasto_dates[0], "max_purchase_date": gasto_dates[-1]}
        if gasto_dates
        else None
    )

    # Baseline: promedio de los últimos 3 meses disponibles anteriores al mes seleccionado.
    prev_months_rows = conn.execute(
        f"""
        SELECT DISTINCT t.billing_cycle AS m
        FROM transactions t
        WHERE t.billing_cycle < ?
          AND t.tx_type = 'gasto'
          AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
          AND {scope_sql}
        ORDER BY m DESC
        LIMIT 3
        """,
        [target_month, *scope_params],
    ).fetchall()
    baseline_months = [str(r["m"]) for r in prev_months_rows if r["m"]]

    avg_3m_own_spent = 0
    prev_cat_avgs: dict[str, int] = {}
    if baseline_months:
        ph = ",".join("?" for _ in baseline_months)
        hist_cat_rows = conn.execute(
            f"""
            SELECT
                t.billing_cycle AS m,
                COALESCE(c.name, 'Sin categorizar') AS category_name,
                SUM(t.valor_cuota) AS total
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE t.billing_cycle IN ({ph})
              AND t.tx_type = 'gasto'
              AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
              AND {scope_sql}
            GROUP BY t.billing_cycle, COALESCE(c.name, 'Sin categorizar')
            """,
            [*baseline_months, *scope_params],
        ).fetchall()

        month_totals_prev: dict[str, int] = defaultdict(int)
        cat_sums_prev: dict[str, int] = defaultdict(int)
        for hr in hist_cat_rows:
            val = int(hr["total"] or 0)
            month_totals_prev[str(hr["m"])] += val
            cat_sums_prev[str(hr["category_name"])] += val

        n_prev = len(baseline_months)
        avg_3m_own_spent = round(sum(month_totals_prev.values()) / n_prev)
        for cname, s_val in cat_sums_prev.items():
            prev_cat_avgs[cname] = round(s_val / n_prev)

    delta_vs_avg_3m = (own_spent - avg_3m_own_spent) if baseline_months else None
    delta_vs_avg_3m_pct = (
        round(((own_spent - avg_3m_own_spent) / avg_3m_own_spent) * 100, 1)
        if baseline_months and avg_3m_own_spent > 0
        else None
    )

    all_cats = set(cur_cat_totals.keys()) | set(prev_cat_avgs.keys())
    top_category_changes = []
    for cname in all_cats:
        cur_val = cur_cat_totals.get(cname, 0)
        avg_val = prev_cat_avgs.get(cname, 0)
        delta_val = cur_val - avg_val
        if cur_val == 0 and avg_val == 0:
            continue
        top_category_changes.append(
            {
                "category": cname,
                "current": cur_val,
                "avg_3m": avg_val,
                "delta": delta_val,
            }
        )
    top_category_changes.sort(key=lambda x: (-abs(x["delta"]), -x["current"]))
    top_category_changes = top_category_changes[:5]

    anomalies = detect_month_anomalies(
        conn,
        target_month,
        account_type=account_type,
        titular_adicional=titular_adicional,
        credit_card_id=credit_card_id,
        bank_account_id=bank_account_id,
    )

    return {
        "month": target_month,
        "currency": workspace.get("default_currency", "CLP"),
        "filters": {
            "month": target_month,
            "account_type": account_type or "all",
            "titular_adicional": titular_adicional or "all",
            "credit_card_id": credit_card_id,
            "bank_account_id": bank_account_id,
        },
        "pacing": compute_month_pacing(target_month),
        "cycle_date_range": cycle_date_range,
        "summary": {
            "own_spent": own_spent,
            "budgeted_spent": budgeted_spent,
            "unbudgeted_spent": unbudgeted_spent,
            "one_cuota_spent": one_cuota_spent,
            "installments_spent": installments_spent,
            "tx_count": tx_count,
            "income_total": income_total,
            "total_budget": total_budget,
            "budget_used_pct": budget_used_pct,
            "titular_spent": titular_spent,
            "adicional_spent": adicional_spent,
            "third_party_total": third_party_total,
            "payments_total": payments_total,
        },
        "comparison": {
            "baseline_months": baseline_months,
            "avg_3m_own_spent": avg_3m_own_spent if baseline_months else None,
            "delta_vs_avg_3m": delta_vs_avg_3m,
            "delta_vs_avg_3m_pct": delta_vs_avg_3m_pct,
        },
        "top_category_changes": top_category_changes,
        "anomalies": anomalies,
    }


def _build_fallback_dashboard_brief(context: Mapping[str, Any]) -> DashboardBriefPayload:
    summary = context["summary"]
    comparison = context["comparison"]
    top_changes = context["top_category_changes"]
    anomalies_raw = context["anomalies"]
    month = context["month"]

    own_spent = int(summary["own_spent"])
    budgeted_spent = int(summary.get("budgeted_spent", own_spent))
    unbudgeted_spent = int(summary.get("unbudgeted_spent", 0))
    budget_pct = summary["budget_used_pct"]
    total_budget = int(summary["total_budget"])
    third_party_total = int(summary["third_party_total"])
    adicional_spent = int(summary["adicional_spent"])
    payments_total = int(summary["payments_total"])
    delta_pct = comparison["delta_vs_avg_3m_pct"]
    avg_3m = comparison["avg_3m_own_spent"]
    baseline_months = comparison["baseline_months"]

    headline_parts = [f"Gasto propio en {month}: {_fmt_clp(own_spent)}"]
    if budget_pct is not None:
        if unbudgeted_spent > 0:
            headline_parts.append(f"({budget_pct}% del ppto. en categorías presupuestadas)")
        else:
            headline_parts.append(f"({budget_pct}% del presupuesto)")
    if delta_pct is not None:
        sign = "+" if delta_pct > 0 else ""
        headline_parts.append(f"· {sign}{delta_pct}% vs. promedio 3M")
    headline = " ".join(headline_parts)

    findings: list[str] = []
    if baseline_months and avg_3m is not None:
        delta_amt = int(comparison["delta_vs_avg_3m"] or 0)
        direction = "por encima" if delta_amt > 0 else "por debajo" if delta_amt < 0 else "en línea con"
        pct_txt = f" ({'+' if delta_pct and delta_pct > 0 else ''}{delta_pct}%)" if delta_pct is not None else ""
        findings.append(
            f"Tu gasto propio ({_fmt_clp(own_spent)}) está {direction} del promedio de los últimos "
            f"{len(baseline_months)} mes(es) ({_fmt_clp(avg_3m)}){pct_txt}."
        )
    else:
        findings.append(
            f"Se registraron {summary['tx_count']} movimientos de gasto propio por {_fmt_clp(own_spent)} "
            "(aún no hay meses previos para calcular promedio 3M)."
        )

    if total_budget > 0 and budget_pct is not None:
        rem = total_budget - budgeted_spent
        rem_txt = f"quedan {_fmt_clp(rem)}" if rem >= 0 else f"excedido por {_fmt_clp(abs(rem))}"
        unb_txt = (
            f" (excluye {_fmt_clp(unbudgeted_spent)} en categorías sin presupuesto)"
            if unbudgeted_spent > 0
            else ""
        )
        findings.append(
            f"En categorías con presupuesto llevas {_fmt_clp(budgeted_spent)} ({budget_pct}% de "
            f"{_fmt_clp(total_budget)}); {rem_txt}{unb_txt}."
        )

    if top_changes:
        top = top_changes[0]
        if baseline_months and top["avg_3m"] > 0:
            sign = "+" if top["delta"] > 0 else ""
            findings.append(
                f"La categoría que más explica la variación es '{top['category']}' "
                f"({_fmt_clp(top['current'])} vs. {_fmt_clp(top['avg_3m'])} promedio, {sign}{_fmt_clp(top['delta'])})."
            )
        else:
            findings.append(
                f"La mayor categoría de gasto este mes es '{top['category']}' con {_fmt_clp(top['current'])}."
            )

    if anomalies_raw:
        findings.append(
            f"Se detectaron {len(anomalies_raw)} anomalía(s) para revisar. Usa '¿Por qué me aparece esto?' en cada una."
        )
    else:
        findings.append("No se detectaron duplicados, picos inusuales ni comercios nuevos grandes este mes.")

    noise_parts = []
    if third_party_total > 0:
        noise_parts.append(f"terceros ({_fmt_clp(third_party_total)})")
    if adicional_spent > 0:
        noise_parts.append(f"adicional ({_fmt_clp(adicional_spent)})")
    if payments_total > 0:
        noise_parts.append(f"pagos de tarjeta ({_fmt_clp(payments_total)})")
    summary_note = (
        f"Se separaron {', '.join(noise_parts)} para no distorsionar tu gasto propio real."
        if noise_parts
        else "No se registraron movimientos de terceros, adicional ni pagos de tarjeta en este filtro."
    )

    return DashboardBriefPayload(
        headline=headline,
        findings=findings[:4],
        real_vs_noise=DashboardBriefRealVsNoise(
            own_spent=own_spent,
            third_party_total=third_party_total,
            adicional_spent=adicional_spent,
            payments_total=payments_total,
            summary_note=summary_note,
        ),
        anomalies=[DashboardBriefAnomaly(**a) for a in anomalies_raw],
    )


def _build_dashboard_brief_prompt(context: Mapping[str, Any]) -> str:
    context_json = _canonical_json(context)
    return (
        "Eres un asistente financiero personal ejecutivo de solo lectura.\n"
        "Analiza el siguiente contexto JSON de un mes financiero y responde EXCLUSIVAMENTE con un JSON válido "
        "que cumpla exactamente este esquema:\n"
        "{\n"
        '  "headline": "Resumen corto de 1 línea en español",\n'
        '  "findings": ["Hallazgo 1", "Hallazgo 2", "Hallazgo 3"],\n'
        '  "real_vs_noise": {\n'
        '    "own_spent": 0,\n'
        '    "third_party_total": 0,\n'
        '    "adicional_spent": 0,\n'
        '    "payments_total": 0,\n'
        '    "summary_note": "Nota breve separando gasto propio real vs ruido"\n'
        "  },\n"
        '  "anomalies": [\n'
        "    {\n"
        '      "description": "Texto",\n'
        '      "amount": 0,\n'
        '      "date": "YYYY-MM-DD",\n'
        '      "reason": "posible_duplicado | monto_inusual_categoria | comercio_nuevo_grande",\n'
        '      "explanation": "Explicación clara de por qué aparece esta alerta"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Reglas:\n"
        "- Usa únicamente los datos de CONTEXTO_JSON; no inventes montos ni transacciones.\n"
        "- Entrega entre 3 y 4 hallazgos concisos en español.\n"
        "- Para evaluar cumplimiento de presupuesto usa summary.budgeted_spent y summary.budget_used_pct "
        "(solo categorías con presupuesto > 0). Nunca compares summary.own_spent completo contra "
        "summary.total_budget cuando existan gastos sin presupuesto (summary.unbudgeted_spent).\n"
        "- pacing indica únicamente el avance del mes calendario, NO del billing_cycle (que puede incluir "
        "compras de meses anteriores y cuotas; revisa cycle_date_range). No afirmes que el total de "
        "movimientos o gastos del ciclo ocurrió en los días transcurridos del mes calendario.\n"
        "- Conserva los montos exactos de summary para real_vs_noise.\n"
        "- Para cada anomalía de CONTEXTO_JSON, mantén su description/amount/date/reason y mejora su explanation si aporta claridad.\n"
        "- No incluyas texto fuera del JSON.\n\n"
        f"CONTEXTO_JSON:\n{context_json}"
    )


def generate_dashboard_brief(
    conn: Any,
    *,
    month: str | None = None,
    account_type: str = "all",
    titular_adicional: str = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    user_id: str | None = None,
    force_refresh: bool = False,
    cache: AICache | None = None,
    timeout_seconds: int | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Genera el briefing ejecutivo mensual usando `agy` con caché por fingerprint y fallback determinista."""
    cfg = get_agy_config()
    effective_model = model if model is not None else cfg["model"]
    active_cache = cache or _ai_cache

    context = build_dashboard_brief_context(
        conn,
        month=month,
        account_type=account_type,
        titular_adicional=titular_adicional,
        credit_card_id=credit_card_id,
        bank_account_id=bank_account_id,
    )
    fingerprint = compute_data_fingerprint(conn, user_id=user_id)
    fp_hash = fingerprint["hash"]
    cache_key = build_cache_key(
        section="dashboard_brief",
        filters=context["filters"],
        data_fingerprint=fingerprint,
        user_id=user_id,
        model=effective_model,
    )

    if not force_refresh:
        hit, cached_entry = active_cache.get(cache_key)
        if hit and isinstance(cached_entry, dict):
            return {
                **cached_entry,
                "cached": True,
            }

    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    prompt = _build_dashboard_brief_prompt(context)

    try:
        parsed = run_agy_structured(
            prompt,
            DashboardBriefPayload,
            timeout_seconds=timeout_seconds,
            model=effective_model,
        )
        source = "agy"
    except (AgyUnavailableError, AgyOutputParseError):
        parsed = _build_fallback_dashboard_brief(context)
        source = "fallback"

    # Garantiza que los totales de real_vs_noise sean los autoritativos de Python.
    summary = context["summary"]
    fallback_note = _build_fallback_dashboard_brief(context).real_vs_noise.summary_note
    real_vs_noise = {
        "own_spent": int(summary["own_spent"]),
        "third_party_total": int(summary["third_party_total"]),
        "adicional_spent": int(summary["adicional_spent"]),
        "payments_total": int(summary["payments_total"]),
        "summary_note": (parsed.real_vs_noise.summary_note or "").strip() or fallback_note,
    }

    findings = [str(f).strip() for f in (parsed.findings or []) if str(f).strip()][:4]
    if not findings:
        findings = _build_fallback_dashboard_brief(context).findings

    anomalies_out = [
        a.model_dump() for a in (parsed.anomalies or [])
    ] if parsed.anomalies else list(context["anomalies"])

    result = {
        "headline": (parsed.headline or "").strip() or _build_fallback_dashboard_brief(context).headline,
        "findings": findings,
        "real_vs_noise": real_vs_noise,
        "anomalies": anomalies_out,
        "cached": False,
        "generated_at": generated_at,
        "source": source,
        "fingerprint": fp_hash,
    }

    # Solo cacheamos respuestas exitosas de `agy` para no bloquear una recuperación cuando vuelva a estar disponible.
    if source == "agy":
        active_cache.set(cache_key, result)

    return result


_NON_CATEGORIZABLE_TX_TYPES = frozenset(
    {"pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio", "terceros"}
)
_RULE_PREFIXES = (
    "MERPAGO*",
    "TUU*",
    "DL*",
    "PAYU *",
    "CUOTAS SIN INTERES ",
    "REDGLOBA*",
)


def _suggest_rule_pattern(description_clean: str | None) -> str:
    s = re.sub(r"\*+$", "", (description_clean or "")).strip()
    upper = s.upper()
    for prefix in _RULE_PREFIXES:
        if upper.startswith(prefix):
            s = s[len(prefix) :].strip()
            break
    return s[:120]


def build_uncategorized_suggestions_context(
    conn: Any,
    *,
    transaction_ids: list[int] | None = None,
    month: str | None = None,
    account_type: str = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Construye el contexto compacto para sugerir categorías y reglas en movimientos sin categorizar."""
    effective_limit = max(1, min(int(limit or 25), 50))
    clauses = [
        "t.categorized_by = 'uncategorized'",
        "COALESCE(t.exclude_from_summary, FALSE) = FALSE",
    ]
    params: list[Any] = []

    clean_ids: list[int] = []
    if transaction_ids:
        seen_ids: set[int] = set()
        for raw_id in transaction_ids:
            tid = int(raw_id)
            if tid > 0 and tid not in seen_ids:
                seen_ids.add(tid)
                clean_ids.append(tid)
        clean_ids = clean_ids[:50]
        if clean_ids:
            ph = ",".join("?" for _ in clean_ids)
            clauses.append(f"t.id IN ({ph})")
            params.extend(clean_ids)

    if month:
        clauses.append("t.billing_cycle = ?")
        params.append(month)
    if account_type and account_type != "all":
        clauses.append("t.account_type = ?")
        params.append(account_type)
    if credit_card_id is not None:
        clauses.append("t.credit_card_id = ?")
        params.append(credit_card_id)
    if bank_account_id is not None:
        clauses.append("t.bank_account_id = ?")
        params.append(bank_account_id)

    where_sql = " AND ".join(clauses)

    total_row = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM transactions t WHERE {where_sql}",
        params,
    ).fetchone()
    total_uncategorized = int(total_row["cnt"] or 0) if total_row else 0

    tx_rows = conn.execute(
        f"""
        SELECT
            t.id,
            t.purchase_date,
            t.billing_cycle,
            t.description_clean,
            t.valor_cuota,
            t.titular_adicional,
            t.account_type,
            t.tx_type
        FROM transactions t
        WHERE {where_sql}
        ORDER BY t.purchase_date DESC, t.id DESC
        LIMIT ?
        """,
        [*params, effective_limit],
    ).fetchall()

    transactions = [
        {
            "id": int(r["id"]),
            "purchase_date": str(r["purchase_date"]),
            "billing_cycle": str(r["billing_cycle"] or ""),
            "description_clean": str(r["description_clean"] or ""),
            "valor_cuota": int(r["valor_cuota"] or 0),
            "titular_adicional": str(r["titular_adicional"] or "Titular"),
            "account_type": str(r["account_type"] or "credit_cmr"),
            "tx_type": str(r["tx_type"] or "gasto"),
        }
        for r in tx_rows
    ]

    cat_rows = conn.execute("SELECT id, name FROM categories ORDER BY id ASC").fetchall()
    sub_rows = conn.execute(
        "SELECT id, category_id, name FROM subcategories ORDER BY category_id ASC, id ASC"
    ).fetchall()

    subs_by_cat: dict[int, list[dict[str, Any]]] = defaultdict(list)
    sub_map: dict[int, dict[str, Any]] = {}
    for sr in sub_rows:
        sid = int(sr["id"])
        cid = int(sr["category_id"])
        s_info = {"id": sid, "category_id": cid, "name": str(sr["name"])}
        subs_by_cat[cid].append({"id": sid, "name": str(sr["name"])})
        sub_map[sid] = s_info

    categories = []
    cat_map: dict[int, str] = {}
    for cr in cat_rows:
        cid = int(cr["id"])
        cname = str(cr["name"])
        cat_map[cid] = cname
        categories.append(
            {
                "id": cid,
                "name": cname,
                "subcategories": subs_by_cat.get(cid, []),
            }
        )

    rule_rows = conn.execute(
        """
        SELECT pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, priority
        FROM rules
        ORDER BY priority ASC, id ASC
        """
    ).fetchall()

    existing_rules = [
        {
            "pattern": str(rr["pattern"] or ""),
            "match_type": str(rr["match_type"] or "contains"),
            "titular_filter": str(rr["titular_filter"] or "all"),
            "tx_type": str(rr["tx_type"] or "gasto"),
            "category_id": int(rr["category_id"]) if rr["category_id"] is not None else None,
            "subcategory_id": int(rr["subcategory_id"]) if rr["subcategory_id"] is not None else None,
            "priority": int(rr["priority"] or 40),
        }
        for rr in rule_rows
    ]
    existing_rule_keys = {
        (r["pattern"].strip().upper(), r["titular_filter"])
        for r in existing_rules
        if r["pattern"].strip()
    }

    hist_rows = conn.execute(
        """
        SELECT
            t.description_clean,
            t.tx_type,
            t.category_id,
            t.subcategory_id,
            t.third_party_name
        FROM transactions t
        WHERE COALESCE(t.categorized_by, '') NOT IN ('uncategorized', 'split_parent')
          AND COALESCE(t.exclude_from_summary, FALSE) = FALSE
        ORDER BY t.purchase_date DESC, t.id DESC
        LIMIT 250
        """
    ).fetchall()

    recent_examples: list[dict[str, Any]] = []
    seen_merchants: set[str] = set()
    for hr in hist_rows:
        desc = str(hr["description_clean"] or "").strip()
        norm = _normalize_merchant_name(desc)
        if not norm or norm in seen_merchants:
            continue
        seen_merchants.add(norm)
        recent_examples.append(
            {
                "description_clean": desc,
                "tx_type": str(hr["tx_type"] or "gasto"),
                "category_id": int(hr["category_id"]) if hr["category_id"] is not None else None,
                "subcategory_id": int(hr["subcategory_id"]) if hr["subcategory_id"] is not None else None,
                "third_party_name": str(hr["third_party_name"]).strip() if hr["third_party_name"] else None,
            }
        )
        if len(recent_examples) >= 60:
            break

    return {
        "filters": {
            "transaction_ids": sorted(clean_ids) if clean_ids else None,
            "month": month,
            "account_type": account_type or "all",
            "credit_card_id": credit_card_id,
            "bank_account_id": bank_account_id,
            "limit": effective_limit,
        },
        "total_uncategorized": total_uncategorized,
        "transactions": transactions,
        "categories": categories,
        "cat_map": cat_map,
        "sub_map": sub_map,
        "existing_rules": existing_rules[:80],
        "existing_rule_keys": existing_rule_keys,
        "recent_examples": recent_examples,
    }


def _build_suggest_categories_prompt(context: Mapping[str, Any]) -> str:
    prompt_context = {
        "transactions": context["transactions"],
        "categories": context["categories"],
        "existing_rules": context["existing_rules"],
        "recent_examples": context["recent_examples"][:40],
    }
    context_json = _canonical_json(prompt_context)
    return (
        "Eres un asistente financiero personal de solo lectura encargado de clasificar movimientos sin categoría.\n"
        "Responde EXCLUSIVAMENTE con un JSON válido que cumpla exactamente este esquema:\n"
        "{\n"
        '  "suggestions": [\n'
        "    {\n"
        '      "transaction_id": 0,\n'
        '      "tx_type": "gasto | terceros | pago_tarjeta | pago_anticipado | ingreso | transferencia | ahorro_inversion | traspaso_propio",\n'
        '      "category_id": 1,\n'
        '      "subcategory_id": null,\n'
        '      "third_party_name": null,\n'
        '      "confidence": 0.85,\n'
        '      "reason": "Motivo breve en español",\n'
        '      "suggested_rule": {\n'
        '        "pattern": "PATRON",\n'
        '        "match_type": "contains",\n'
        '        "titular_filter": "all",\n'
        '        "priority": 40,\n'
        '        "already_exists": false\n'
        "      }\n"
        "    }\n"
        "  ]\n"
        "}\n"
        "Reglas:\n"
        "- Propón exactamente una entrada por cada transaction_id de CONTEXTO_JSON.transactions.\n"
        "- Usa únicamente category_id y subcategory_id existentes en CONTEXTO_JSON.categories.\n"
        "- Verifica que subcategory_id pertenezca a category_id; si no hay subcategoría clara, usa null.\n"
        "- Para pago_tarjeta, pago_anticipado, ahorro_inversion, traspaso_propio o terceros, deja category_id y subcategory_id en null.\n"
        "- Usa third_party_name solo cuando tx_type sea 'terceros'.\n"
        "- Revisa existing_rules para evitar duplicar patrones existentes; marca already_exists=true si coincide.\n"
        "- No incluyas texto fuera del JSON.\n\n"
        f"CONTEXTO_JSON:\n{context_json}"
    )


def _sanitize_category_suggestions(
    parsed: AICategorySuggestionsPayload,
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    tx_by_id = {int(t["id"]): t for t in context["transactions"]}
    cat_map: dict[int, str] = context["cat_map"]
    sub_map: dict[int, dict[str, Any]] = context["sub_map"]
    existing_rule_keys: set[tuple[str, str]] = context["existing_rule_keys"]

    sanitized: list[dict[str, Any]] = []
    seen_tx_ids: set[int] = set()

    for item in parsed.suggestions or []:
        tid = int(item.transaction_id)
        if tid not in tx_by_id or tid in seen_tx_ids:
            continue
        seen_tx_ids.add(tid)
        tx = tx_by_id[tid]

        tx_type = item.tx_type
        category_id = int(item.category_id) if item.category_id is not None else None
        subcategory_id = int(item.subcategory_id) if item.subcategory_id is not None else None
        third_party_name = (item.third_party_name or "").strip() or None

        if tx_type in _NON_CATEGORIZABLE_TX_TYPES:
            category_id = None
            subcategory_id = None
        else:
            if category_id is not None and category_id not in cat_map:
                category_id = None
            if subcategory_id is not None:
                sub_info = sub_map.get(subcategory_id)
                if sub_info is None or (category_id is not None and sub_info["category_id"] != category_id):
                    subcategory_id = None
                elif category_id is None:
                    category_id = sub_info["category_id"]

        if tx_type != "terceros":
            third_party_name = None

        confidence = max(0.0, min(1.0, round(float(item.confidence), 2)))
        reason = (item.reason or "").strip()

        suggested_rule_out: dict[str, Any] | None = None
        if item.suggested_rule is not None:
            pattern = (item.suggested_rule.pattern or "").strip()[:120]
            if pattern:
                match_type = item.suggested_rule.match_type
                if match_type == "regex":
                    try:
                        validate_regex_pattern(pattern)
                    except ValueError:
                        match_type = "contains"
                titular_filter = item.suggested_rule.titular_filter
                priority = max(1, min(100, int(item.suggested_rule.priority or 40)))
                already_exists = (pattern.upper(), titular_filter) in existing_rule_keys
                suggested_rule_out = {
                    "pattern": pattern,
                    "match_type": match_type,
                    "titular_filter": titular_filter,
                    "priority": priority,
                    "already_exists": already_exists,
                }

        sanitized.append(
            {
                "transaction_id": tid,
                "tx_type": tx_type,
                "category_id": category_id,
                "subcategory_id": subcategory_id,
                "third_party_name": third_party_name,
                "confidence": confidence,
                "reason": reason,
                "suggested_rule": suggested_rule_out,
                "purchase_date": tx["purchase_date"],
                "description_clean": tx["description_clean"],
                "valor_cuota": tx["valor_cuota"],
                "titular_adicional": tx["titular_adicional"],
                "account_type": tx["account_type"],
                "category_name": cat_map.get(category_id) if category_id is not None else None,
                "subcategory_name": sub_map[subcategory_id]["name"] if subcategory_id is not None else None,
            }
        )

    return sanitized


def _build_fallback_category_suggestions(context: Mapping[str, Any]) -> AICategorySuggestionsPayload:
    examples = context["recent_examples"]
    existing_rule_keys: set[tuple[str, str]] = context["existing_rule_keys"]
    items: list[AICategorySuggestionPayloadItem] = []

    for tx in context["transactions"]:
        desc = tx["description_clean"]
        norm_desc = _normalize_merchant_name(desc)
        best_match: dict[str, Any] | None = None
        best_score = 0.0

        if norm_desc:
            for ex in examples:
                ex_norm = _normalize_merchant_name(ex["description_clean"])
                if not ex_norm:
                    continue
                if norm_desc == ex_norm:
                    best_match = ex
                    best_score = 1.0
                    break
                if (len(norm_desc) >= 5 and norm_desc in ex_norm) or (len(ex_norm) >= 5 and ex_norm in norm_desc):
                    if best_score < 0.85:
                        best_match = ex
                        best_score = 0.85
                else:
                    ratio = SequenceMatcher(None, norm_desc, ex_norm).ratio()
                    if ratio >= 0.72 and ratio > best_score:
                        best_match = ex
                        best_score = ratio

        pattern = _suggest_rule_pattern(desc)
        suggested_rule = (
            AISuggestedRule(
                pattern=pattern,
                match_type="contains",
                titular_filter="all",
                priority=40,
                already_exists=(pattern.upper(), "all") in existing_rule_keys,
            )
            if pattern
            else None
        )

        if best_match is not None:
            conf = 0.78 if best_score >= 0.99 else 0.62 if best_score >= 0.8 else 0.5
            items.append(
                AICategorySuggestionPayloadItem(
                    transaction_id=tx["id"],
                    tx_type=best_match["tx_type"],
                    category_id=best_match["category_id"],
                    subcategory_id=best_match["subcategory_id"],
                    third_party_name=best_match["third_party_name"],
                    confidence=conf,
                    reason=f"Coincidencia con historial previo ('{best_match['description_clean']}').",
                    suggested_rule=suggested_rule,
                )
            )
        else:
            items.append(
                AICategorySuggestionPayloadItem(
                    transaction_id=tx["id"],
                    tx_type="gasto",
                    category_id=None,
                    subcategory_id=None,
                    third_party_name=None,
                    confidence=0.2,
                    reason="Sin coincidencias en historial previo (fallback local sin agy).",
                    suggested_rule=suggested_rule,
                )
            )

    return AICategorySuggestionsPayload(suggestions=items)


def suggest_categories_for_uncategorized(
    conn: Any,
    *,
    transaction_ids: list[int] | None = None,
    month: str | None = None,
    account_type: str = "all",
    credit_card_id: int | None = None,
    bank_account_id: int | None = None,
    limit: int = 25,
    user_id: str | None = None,
    force_refresh: bool = False,
    cache: AICache | None = None,
    timeout_seconds: int | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Sugiere categorías y reglas para movimientos sin categorizar usando `agy` (solo lectura)."""
    cfg = get_agy_config()
    effective_model = model if model is not None else cfg["model"]
    active_cache = cache or _ai_cache

    context = build_uncategorized_suggestions_context(
        conn,
        transaction_ids=transaction_ids,
        month=month,
        account_type=account_type,
        credit_card_id=credit_card_id,
        bank_account_id=bank_account_id,
        limit=limit,
    )
    fingerprint = compute_data_fingerprint(conn, user_id=user_id)
    fp_hash = fingerprint["hash"]
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    if not context["transactions"]:
        return {
            "suggestions": [],
            "total_uncategorized": context["total_uncategorized"],
            "cached": False,
            "generated_at": generated_at,
            "source": "fallback",
            "fingerprint": fp_hash,
        }

    cache_key = build_cache_key(
        section="suggest_categories",
        filters=context["filters"],
        data_fingerprint=fingerprint,
        user_id=user_id,
        model=effective_model,
    )

    if not force_refresh:
        hit, cached_entry = active_cache.get(cache_key)
        if hit and isinstance(cached_entry, dict):
            return {
                **cached_entry,
                "cached": True,
            }

    prompt = _build_suggest_categories_prompt(context)
    try:
        parsed = run_agy_structured(
            prompt,
            AICategorySuggestionsPayload,
            timeout_seconds=timeout_seconds,
            model=effective_model,
        )
        source: Literal["agy", "fallback"] = "agy"
    except (AgyUnavailableError, AgyOutputParseError):
        parsed = _build_fallback_category_suggestions(context)
        source = "fallback"

    suggestions = _sanitize_category_suggestions(parsed, context)
    result = {
        "suggestions": suggestions,
        "total_uncategorized": context["total_uncategorized"],
        "cached": False,
        "generated_at": generated_at,
        "source": source,
        "fingerprint": fp_hash,
    }

    if source == "agy":
        active_cache.set(cache_key, result)

    return result
