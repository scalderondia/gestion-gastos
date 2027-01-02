from __future__ import annotations

import hashlib
from datetime import datetime

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: object) -> object:
    """Neutralize spreadsheet formula injection in string CSV cells while preserving numbers."""
    if value is None:
        return ""
    if isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    if text and (text[0] in _CSV_FORMULA_PREFIXES or text.lstrip()[:1] in _CSV_FORMULA_PREFIXES):
        return f"'{text}"
    return text

SPANISH_MONTHS = {
    "enero": 1,
    "january": 1,
    "febrero": 2,
    "february": 2,
    "marzo": 3,
    "march": 3,
    "abril": 4,
    "april": 4,
    "mayo": 5,
    "may": 5,
    "junio": 6,
    "june": 6,
    "julio": 7,
    "july": 7,
    "agosto": 8,
    "august": 8,
    "septiembre": 9,
    "setiembre": 9,
    "september": 9,
    "octubre": 10,
    "october": 10,
    "noviembre": 11,
    "november": 11,
    "diciembre": 12,
    "december": 12,
}


def parse_clp(amount_str: str | None) -> int:
    """Parsea una cantidad de dinero en CLP (ej. '$11.320', '-$2.424.930', '1.300.000') a entero."""
    if not amount_str:
        return 0
    cleaned = str(amount_str).strip()
    neg = cleaned.startswith("-")
    # Remover $, puntos, comas, espacios y guiones intermedios para extraer el valor numérico
    val_str = cleaned.replace("$", "").replace(".", "").replace(",", "").replace("-", "").strip()
    if not val_str:
        return 0
    try:
        val = int(val_str)
    except ValueError:
        val = 0
    return -val if neg else val


def normalize_account_digits(value: str | None) -> str:
    """Extrae solo los dígitos de un número de cuenta bancaria."""
    if not value:
        return ""
    return "".join(ch for ch in str(value) if ch.isdigit())


def account_numbers_match(
    a: str | None,
    b: str | None,
    min_suffix_digits: int = 8,
) -> bool:
    """Determina si dos números de cuenta representan la misma cuenta (ignora separadores y prefijo)."""
    da = normalize_account_digits(a)
    db = normalize_account_digits(b)
    if not da or not db:
        return False
    if da == db:
        return True
    shorter, longer = (da, db) if len(da) <= len(db) else (db, da)
    return len(shorter) >= min_suffix_digits and longer.endswith(shorter)


def to_iso_date(dd_mm_yyyy: str) -> str:
    """Convierte una fecha DD/MM/YYYY a formato ISO YYYY-MM-DD."""
    dt = datetime.strptime(dd_mm_yyyy.strip(), "%d/%m/%Y")
    return dt.strftime("%Y-%m-%d")


def clean_description(desc: str) -> str:
    """Limpia la descripción de una transacción eliminando espacios múltiples y prefijos redundantes (ej. COMPRA )."""
    if not desc:
        return ""
    text = " ".join(str(desc).split()).strip()
    if text.upper().startswith("COMPRA "):
        text = text[7:].strip()
    return text


def canonical_for_key(desc: str) -> str:
    """Normaliza en mayúsculas y espacios colapsados una descripción para uso en llaves de deduplicación."""
    if not desc:
        return ""
    return " ".join(str(desc).upper().split()).strip()


def make_dedup_key(
    purchase_date: str,
    description_raw: str,
    titular_adicional: str,
    monto: int,
    valor_cuota: int,
    occurrence_index: int,
    credit_card_id: int | None = None,
) -> str:
    """Genera una clave de deduplicación SHA-256 robusta para transacciones de tarjeta de crédito."""
    parts = [
        str(purchase_date or ""),
        canonical_for_key(description_raw),
        str(titular_adicional or "").strip().lower(),
        str(int(monto or 0)),
        str(int(valor_cuota or 0)),
        str(int(occurrence_index or 0)),
    ]
    if credit_card_id is not None:
        parts.append(f"cc:{credit_card_id}")
    base = "|".join(parts)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:32]


def make_debit_dedup_key(
    purchase_date: str,
    description_raw: str,
    monto: int,
    is_income: int,
    occurrence_index: int,
    bank_account_id: int | None = None,
) -> str:
    """Genera una clave de deduplicación SHA-256 robusta para transacciones de débito/cuenta corriente."""
    norm_monto = abs(int(monto or 0))
    norm_income = 1 if is_income else 0
    parts = [
        str(purchase_date or ""),
        canonical_for_key(description_raw),
        str(norm_monto),
        str(norm_income),
        str(int(occurrence_index or 0)),
    ]
    if bank_account_id is not None:
        parts.append(f"ba:{bank_account_id}")
    base = "|".join(parts)
    return "deb_" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:28]


def make_legacy_signed_debit_dedup_key(
    purchase_date: str,
    description_raw: str,
    monto: int,
    is_income: int,
    occurrence_index: int,
) -> str:
    """Calcula el hash legado (con signo negativo en monto) para migración y reconciliación de BDs antiguas."""
    raw_monto = int(monto or 0)
    norm_income = 1 if is_income else 0
    base = "|".join([
        str(purchase_date or ""),
        canonical_for_key(description_raw),
        str(raw_monto),
        str(norm_income),
        str(int(occurrence_index or 0)),
    ])
    return "deb_" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:28]
