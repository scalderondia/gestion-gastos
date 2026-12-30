from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections import Counter
from datetime import datetime
from typing import BinaryIO

from app.parsers.base import (
    DebitStatement,
    DebitTransaction,
    ParsedStatement,
    ParsedTransaction,
    ParserError,
    StatementContext,
)
from app.utils import (
    SPANISH_MONTHS,
    canonical_for_key,
    clean_description,
    make_debit_dedup_key,
    make_dedup_key,
    parse_clp,
)

BANK_BRAND_MARKERS: dict[str, tuple[str, ...]] = {
    "falabella": ("BANCO FALABELLA", "TARJETA CMR", "BANCOFALABELLA.CL"),
    "banco_chile": (
        "BANCO DE CHILE",
        "BANCHILE",
        "BANCODECHILE.CL",
        "BANCO EDWARDS",
        "CUENTA FAN",
    ),
    "santander": (
        "BANCO SANTANDER",
        "SANTANDER CHILE",
        "SANTANDER.CL",
        "CUENTA LIFE",
        "WORLDMEMBER",
    ),
    "bci": (
        "BANCO BCI",
        "BANCO DE CREDITO E INVERSIONES",
        "BANCO DE CRÉDITO E INVERSIONES",
        "BCI.CL",
        "BCIPLUS",
    ),
}

SPANISH_MONTH_ABBR: dict[str, int] = {
    "ene": 1,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dic": 12,
}

_NUMERIC_DMY_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$")
_NUMERIC_YMD_RE = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$")
_NUMERIC_DM_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})$")
_TEXT_DATE_RE = re.compile(
    r"^(\d{1,2})(?:\s+de\s+|\s+|/)([a-záéíóú]+)(?:\s+de\s+|\s+|/)(\d{2,4})$",
    re.IGNORECASE,
)
_INSTALLMENT_PAIR_RE = re.compile(r"(\d{1,2})\s*(?:/|de)\s*(\d{1,2})", re.IGNORECASE)

_CARD_LAST4_RE = re.compile(
    r"(?:N[uú°o]*\s*(?:de\s*)?Tarjeta|Tarjeta(?:\s*N[uú°o]*)?|Terminada\s+en|XXXX|\*{4})"
    r"[\s:Xx\*\-]*?(\d{4})\b",
    re.IGNORECASE,
)
_ACCOUNT_NUMBER_RE = re.compile(
    r"(?:Cuenta\s+(?:Corriente|Vista|FAN|Life|RUT)(?:\s*N[uú°o]*)?|N[uú°o]*\s*(?:de\s*)?Cuenta|Cuenta\s*N[uú°o]*)"
    r"[\s:;]*(\d[\d\s\-]{5,24}\d)",
    re.IGNORECASE,
)
_SALDO_DISP_RE = re.compile(
    r"(?:Saldo\s+(?:Disponible|Final|Contable))[\s:;]*(-?\(?\$?\s*[\d\.\,]+-?\)?)",
    re.IGNORECASE,
)


def strip_accents(text: str) -> str:
    """Remove combining diacritical marks from text."""
    norm = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")


def normalize_header(text: str) -> str:
    """Normalize a CSV or table header for accent- and punctuation-insensitive matching."""
    ascii_lower = strip_accents(text).lower()
    cleaned = re.sub(r"[\(\)\$\.\:_\-/]+", " ", ascii_lower)
    return " ".join(cleaned.split()).strip()


def get_header_zone(text: str, max_lines: int = 15) -> str:
    """Return the upper header portion of a statement preview."""
    lines = (text or "").splitlines()
    return "\n".join(lines[:max_lines])


def has_other_bank_brand(text: str, own_bank_id: str) -> bool:
    """Return True if a competing bank's brand appears in the statement header zone.

    Checks the first 15 lines first so transfer descriptions in the statement body
    (e.g., 'TEF A BANCO SANTANDER' in a Banco de Chile cartola) do not trigger
    false cross-bank rejections. If both own and competing markers appear in the
    header zone, the earliest-occurring bank brand wins.
    """
    header_upper = strip_accents(get_header_zone(text, max_lines=15)).upper()
    own_markers = tuple(strip_accents(m).upper() for m in BANK_BRAND_MARKERS.get(own_bank_id, ()))
    own_positions = [header_upper.find(m) for m in own_markers if m in header_upper]
    earliest_own = min(own_positions) if own_positions else None

    other_positions: list[int] = []
    for bank_id, markers in BANK_BRAND_MARKERS.items():
        if bank_id == own_bank_id:
            continue
        for marker in markers:
            pos = header_upper.find(strip_accents(marker).upper())
            if pos != -1:
                other_positions.append(pos)

    if other_positions:
        earliest_other = min(other_positions)
        if earliest_own is None or earliest_other < earliest_own:
            return True
        return False

    if earliest_own is not None:
        return False

    full_upper = strip_accents(text or "").upper()
    if any(m in full_upper for m in own_markers):
        return False
    for bank_id, markers in BANK_BRAND_MARKERS.items():
        if bank_id == own_bank_id:
            continue
        for marker in markers:
            if strip_accents(marker).upper() in full_upper:
                return True
    return False


def parse_chilean_date(raw: str | None, *, reference_date: str | None = None) -> str | None:
    """Parse common Chilean statement date formats into ISO YYYY-MM-DD."""
    if not raw:
        return None
    s = " ".join(str(raw).strip().split())
    if not s:
        return None

    m_ymd = _NUMERIC_YMD_RE.match(s)
    if m_ymd:
        y, m, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        try:
            return datetime(y, m, d).strftime("%Y-%m-%d")
        except ValueError:
            return None

    m_dmy = _NUMERIC_DMY_RE.match(s)
    if m_dmy:
        d, m, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y < 100:
            y += 2000
        try:
            return datetime(y, m, d).strftime("%Y-%m-%d")
        except ValueError:
            return None

    m_txt = _TEXT_DATE_RE.match(strip_accents(s))
    if m_txt:
        d = int(m_txt.group(1))
        month_token = m_txt.group(2).lower()
        y = int(m_txt.group(3))
        if y < 100:
            y += 2000
        m = SPANISH_MONTHS.get(month_token) or SPANISH_MONTH_ABBR.get(month_token[:3])
        if m:
            try:
                return datetime(y, m, d).strftime("%Y-%m-%d")
            except ValueError:
                return None

    m_dm = _NUMERIC_DM_RE.match(s)
    if m_dm:
        d, m = int(m_dm.group(1)), int(m_dm.group(2))
        if reference_date and len(reference_date) >= 7:
            ref_year = int(reference_date[:4])
            ref_month = int(reference_date[5:7])
            year = ref_year - 1 if m > ref_month + 1 else ref_year
        else:
            year = datetime.now().year
        try:
            return datetime(year, m, d).strftime("%Y-%m-%d")
        except ValueError:
            return None

    return None


_USD_AMOUNT_RE = re.compile(
    r"(?:(?<![A-Z])(?:USD|DOLAR(?:ES)?)(?![A-Z])|US\s*\$|\$\s*US|U\$[SD])",
    re.IGNORECASE,
)
_USD_HEADER_TOKEN_RE = re.compile(
    r"\b(?:USD|US|U\s*S|U\s*D|DOLAR|DOLARES)\b",
    re.IGNORECASE,
)
_CLP_HEADER_TOKEN_RE = re.compile(
    r"\b(?:CLP|PESO|PESOS)\b",
    re.IGNORECASE,
)
_USD_SECTION_MARKERS = (
    "MOVIMIENTOS INTERNACIONALES",
    "COMPRAS INTERNACIONALES",
    "FACTURACION INTERNACIONAL",
    "OPERACIONES INTERNACIONALES",
    "OPERACIONES EN DOLARES",
    "MOVIMIENTOS EN DOLARES",
    "CARGOS EN DOLARES",
    "COMPRAS EN DOLARES",
    "DETALLE EN DOLARES",
    "ESTADO DE CUENTA EN DOLARES",
)
_CLP_SECTION_MARKERS = (
    "MOVIMIENTOS NACIONALES",
    "COMPRAS NACIONALES",
    "FACTURACION NACIONAL",
    "OPERACIONES NACIONALES",
    "OPERACIONES EN PESOS",
    "MOVIMIENTOS EN PESOS",
    "COMPRAS EN PESOS",
    "DETALLE EN PESOS",
)
_TRAILING_USD_DESC_RE = re.compile(r"(?:^|\s)(?:USD|US\$|\$US|U\$[SD])\s*$", re.IGNORECASE)
_TRAILING_US_PREFIX_RE = re.compile(r"(?:^|\s)US\s*$", re.IGNORECASE)


def is_usd_amount(raw: str | None) -> bool:
    """Return True if a raw monetary string contains an explicit USD/dollar marker."""
    if not raw:
        return False
    s = strip_accents(str(raw)).strip()
    if not s:
        return False
    return bool(_USD_AMOUNT_RE.search(s))


def is_usd_header(header: str) -> bool:
    """Return True if a column or table header refers to USD/dollars and not CLP."""
    if not header:
        return False
    s = strip_accents(header)
    if _CLP_HEADER_TOKEN_RE.search(s):
        return False
    if is_usd_amount(s):
        return True
    norm = normalize_header(s)
    return bool(_USD_HEADER_TOKEN_RE.search(norm))


def is_foreign_currency_code(raw: str | None) -> bool:
    """Return True if a currency column cell represents a non-CLP currency (e.g. USD, EUR)."""
    if not raw:
        return False
    s = strip_accents(str(raw)).strip().upper()
    if not s or s in {"-", "--", "N/A"}:
        return False
    if s in {"CLP", "$", "PESO", "PESOS", "PESO CHILENO", "PESOS CHILENOS"}:
        return False
    return True


def is_usd_section_header(line: str) -> bool:
    """Return True if a PDF line marks the start of an international/USD section or table."""
    s = strip_accents(" ".join((line or "").split())).upper()
    if not s or _PDF_DATE_START_RE.match(s):
        return False
    if any(marker in s for marker in _USD_SECTION_MARKERS):
        return True
    if re.match(r"^FECHA\b", s) and is_usd_header(s):
        return True
    return False


def is_clp_section_header(line: str) -> bool:
    """Return True if a PDF line marks the start of a national/CLP section or table."""
    s = strip_accents(" ".join((line or "").split())).upper()
    if not s or _PDF_DATE_START_RE.match(s):
        return False
    if any(marker in s for marker in _CLP_SECTION_MARKERS):
        return True
    if re.match(r"^FECHA\b", s) and not is_usd_header(s):
        if _CLP_HEADER_TOKEN_RE.search(s) or "VALOR CUOTA" in s or "MONTO CUOTA" in s:
            return True
    return False


def has_trailing_usd_marker(desc: str, amount_raw: str | None) -> bool:
    """Detect USD markers split across description and amount by PDF line regexes."""
    d = strip_accents(" ".join((desc or "").split())).strip()
    if not d:
        return False
    if _TRAILING_USD_DESC_RE.search(d):
        return True
    if _TRAILING_US_PREFIX_RE.search(d):
        amt = (amount_raw or "").strip().lstrip("-(").strip()
        if amt.startswith("$"):
            return True
    return False


def raise_if_usd_only(
    raw_rows: list[object],
    skipped_usd_rows: int,
    header_text: str | None = None,
) -> None:
    """Raise ParserError if no CLP rows were parsed and the statement is USD-only."""
    if raw_rows:
        return
    has_usd_header_line = any(
        is_usd_section_header(line) or is_usd_header(line)
        for line in (header_text or "").splitlines()
        if line.strip()
    )
    if skipped_usd_rows > 0 or has_usd_header_line:
        raise ParserError(
            "La cartola contiene únicamente movimientos en dólares (USD), "
            "los cuales no son soportados porque la aplicación opera en pesos chilenos (CLP)."
        )


def parse_clp_amount(raw: str | None) -> int | None:
    """Parse a CLP monetary string into an integer, rejecting explicit USD amounts."""
    if raw is None or is_usd_amount(raw):
        return None
    s = str(raw).strip()
    if not s or s in {"-", "--", "N/A", "n/a"}:
        return None

    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    if s.startswith("-"):
        neg = True
        s = s[1:].strip()
    elif s.endswith("-"):
        neg = True
        s = s[:-1].strip()
    elif s.startswith("+"):
        s = s[1:].strip()

    s = re.sub(r"(?:CLP|\$)", "", s, flags=re.IGNORECASE).strip()
    if not s or s in {"-", "--"}:
        return None
    if s.startswith("-"):
        neg = True
        s = s[1:].strip()

    # Handle decimal suffix with comma (e.g. 15.000,00 or 15000,50)
    m_comma_dec = re.match(r"^([\d\.]+),(\d{1,2})$", s)
    if m_comma_dec:
        int_part = parse_clp(m_comma_dec.group(1))
        frac = int(m_comma_dec.group(2).ljust(2, "0"))
        val = int_part + (1 if frac >= 50 else 0)
        return -val if neg else val

    # Handle decimal suffix with dot (only when single dot with 1-2 trailing digits, e.g. 15000.00)
    m_dot_dec = re.match(r"^(\d+)\.(\d{1,2})$", s)
    if m_dot_dec:
        int_part = int(m_dot_dec.group(1))
        frac = int(m_dot_dec.group(2).ljust(2, "0"))
        val = int_part + (1 if frac >= 50 else 0)
        return -val if neg else val

    if not re.search(r"\d", s):
        return None

    val = parse_clp(s)
    return -val if neg else val


def parse_installment_spec(raw: str | None) -> tuple[int, int, int]:
    """Parse installment notation like '03/06' or '2 de 12' into (current, total, pending)."""
    if not raw:
        return (1, 1, 0)
    s = str(raw).strip()
    if not s or s in {"-", "--", "0"}:
        return (1, 1, 0)

    m = _INSTALLMENT_PAIR_RE.search(s)
    if m:
        current = int(m.group(1))
        total = int(m.group(2))
        if total <= 1:
            return (1, 1, 0)
        pending = max(total - current, 0)
        return (current, total, pending)

    if s.isdigit():
        n = int(s)
        if n <= 1:
            return (1, 1, 0)
        return (1, n, n - 1)

    return (1, 1, 0)


def resolve_credit_amounts(
    monto_total: int | None,
    valor_cuota: int | None,
    total_cuotas: int,
) -> tuple[int, int]:
    """Resolve (monto_total, valor_cuota) consistently from partial statement columns."""
    if monto_total is not None and valor_cuota is not None:
        return (monto_total, valor_cuota)
    if valor_cuota is not None:
        if total_cuotas > 1:
            return (valor_cuota * total_cuotas, valor_cuota)
        return (valor_cuota, valor_cuota)
    if monto_total is not None:
        if total_cuotas > 1:
            return (monto_total, round(monto_total / total_cuotas))
        return (monto_total, monto_total)
    return (0, 0)


def decode_csv_text(file_bytes: bytes | BinaryIO) -> str:
    """Decode CSV bytes/stream trying UTF-8-SIG, UTF-8, then CP1252/Latin-1."""
    raw = (
        bytes(file_bytes)
        if isinstance(file_bytes, (bytes, bytearray))
        else file_bytes.read()
    )
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def detect_csv_delimiter(sample_lines: list[str]) -> str:
    """Detect the dominant CSV delimiter among ';', ',', and '\\t'."""
    candidates = [";", ",", "\t"]
    scores: dict[str, int] = {d: 0 for d in candidates}
    for line in sample_lines[:25]:
        if not line.strip():
            continue
        for d in candidates:
            scores[d] += line.count(d)
    best = max(candidates, key=lambda d: (scores[d], 1 if d == ";" else 0))
    return best if scores[best] > 0 else ";"


def _row_matches_header_groups(
    norm_cells: list[str],
    required_header_groups: tuple[tuple[str, ...], ...],
) -> bool:
    for group in required_header_groups:
        if not any(
            cell == alias or cell.startswith(alias + " ") or alias in cell
            for cell in norm_cells
            for alias in group
        ):
            return False
    return True


def extract_csv_table(
    text: str,
    required_header_groups: tuple[tuple[str, ...], ...],
) -> tuple[list[str], list[str], list[list[str]]]:
    """Locate the header row in a bank CSV (skipping preamble) and parse data rows."""
    lines = text.splitlines()
    delimiter = detect_csv_delimiter(lines)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    parsed_rows = list(reader)

    header_idx: int | None = None
    norm_headers: list[str] = []
    for idx, row in enumerate(parsed_rows):
        if not any(cell.strip() for cell in row):
            continue
        norm_cells = [normalize_header(c) for c in row]
        if _row_matches_header_groups(norm_cells, required_header_groups):
            header_idx = idx
            norm_headers = norm_cells
            break

    if header_idx is None:
        raise ParserError("No se encontraron encabezados válidos en el archivo CSV.")

    preamble_lines = [
        delimiter.join(r).strip()
        for r in parsed_rows[:header_idx]
        if any(cell.strip() for cell in r)
    ]
    data_rows = [
        [c.strip() for c in r]
        for r in parsed_rows[header_idx + 1 :]
        if any(cell.strip() for cell in r)
    ]
    return preamble_lines, norm_headers, data_rows


def find_column_index(
    headers: list[str],
    aliases: tuple[str, ...],
    *,
    exclude: set[int] | None = None,
    exclude_usd: bool = False,
) -> int | None:
    """Find the first column index matching any normalized alias (exact, then substring)."""
    excluded = exclude or set()
    norm_aliases = [normalize_header(a) for a in aliases]

    for idx, h in enumerate(headers):
        if idx in excluded:
            continue
        if exclude_usd and is_usd_header(h):
            continue
        if h in norm_aliases:
            return idx

    for idx, h in enumerate(headers):
        if idx in excluded or not h:
            continue
        if exclude_usd and is_usd_header(h):
            continue
        if any(h.startswith(a + " ") or a in h for a in norm_aliases):
            return idx

    return None


def extract_card_last4(text: str) -> str | None:
    m = _CARD_LAST4_RE.search(text or "")
    return m.group(1) if m else None


def extract_account_number(text: str) -> str | None:
    m = _ACCOUNT_NUMBER_RE.search(text or "")
    if not m:
        return None
    return re.sub(r"\s+", "", m.group(1)).strip("-")


def extract_labeled_date(text: str, label_patterns: tuple[str, ...]) -> str | None:
    for pat in label_patterns:
        m = re.search(
            rf"(?:{pat})[\s:;]*([^\n\r,;]+)",
            text or "",
            re.IGNORECASE,
        )
        if m:
            candidate = m.group(1).strip()
            # Try extracting first date token from candidate
            m_tok = re.search(
                r"(\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{1,2}\s+(?:de\s+)?[a-záéíóú]+\s+(?:de\s+)?\d{2,4})",
                candidate,
                re.IGNORECASE,
            )
            if m_tok:
                iso = parse_chilean_date(m_tok.group(1))
                if iso:
                    return iso
    return None


def extract_saldo_disponible(text: str) -> int | None:
    m = _SALDO_DISP_RE.search(text or "")
    return parse_clp_amount(m.group(1)) if m else None


def classify_debit_tx_type(desc: str, is_income: int) -> str:
    """Classify a checking/debit transaction into ingreso, pago_tarjeta, transferencia, or gasto."""
    if is_income == 1:
        return "ingreso"
    u = strip_accents(desc).upper()
    if any(
        k in u
        for k in (
            "PAGO TARJETA",
            "PAGO CMR",
            "PAGO VISA",
            "PAGO MASTERCARD",
            "PAGO TC",
            "PAC TARJETA",
            "PAGO LINEA",
        )
    ):
        return "pago_tarjeta"
    if any(
        k in u
        for k in (
            "TRANSF.",
            "TRANSF ",
            "TRANSFERENCIA",
            "TEF A",
            "TEF PARA",
            "TRASPASO",
            "GIRO A",
        )
    ):
        return "transferencia"
    return "gasto"


def build_credit_transactions(
    raw_rows: list[tuple[str, str, str, int, int, int]],
    *,
    billing_cycle: str,
) -> list[ParsedTransaction]:
    """Build deterministic ParsedTransaction objects with occurrence indices and dedup keys."""
    occurrence_counter: dict[tuple[str, str, str, int, int], int] = {}
    parsed_txs: list[ParsedTransaction] = []

    for iso_date, desc_raw, titular, monto, cuotas_pendientes, valor_cuota in raw_rows:
        sig = (iso_date, canonical_for_key(desc_raw), titular.lower(), monto, valor_cuota)
        occurrence_counter[sig] = occurrence_counter.get(sig, 0) + 1
        occ = occurrence_counter[sig]
        dedup_key = make_dedup_key(iso_date, desc_raw, titular, monto, valor_cuota, occ)
        parsed_txs.append(
            ParsedTransaction(
                purchase_date=iso_date,
                purchase_month=iso_date[:7],
                billing_cycle=billing_cycle,
                description_raw=desc_raw,
                description_clean=clean_description(desc_raw),
                titular_adicional=titular,
                monto=monto,
                cuotas_pendientes=cuotas_pendientes,
                valor_cuota=valor_cuota,
                occurrence_index=occ,
                dedup_key=dedup_key,
            )
        )
    return parsed_txs


def build_debit_transactions(
    raw_rows: list[tuple[str, str, int, int, int | None]],
) -> tuple[list[DebitTransaction], str]:
    """Build deterministic DebitTransaction objects and infer dominant billing_cycle."""
    occurrence_counter: dict[tuple[str, str, int, int], int] = {}
    transactions: list[DebitTransaction] = []

    for iso_date, desc_raw, monto, is_income, saldo in raw_rows:
        norm_monto = abs(int(monto or 0))
        norm_income = 1 if is_income else 0
        sig = (iso_date, canonical_for_key(desc_raw), norm_monto, norm_income)
        occurrence_counter[sig] = occurrence_counter.get(sig, 0) + 1
        occ = occurrence_counter[sig]
        tx_type = classify_debit_tx_type(desc_raw, norm_income)
        transactions.append(
            DebitTransaction(
                dedup_key=make_debit_dedup_key(iso_date, desc_raw, norm_monto, norm_income, occ),
                occurrence_index=occ,
                purchase_date=iso_date,
                purchase_month=iso_date[:7],
                billing_cycle=iso_date[:7],
                description_raw=desc_raw,
                description_clean=clean_description(desc_raw),
                monto=norm_monto,
                saldo=saldo,
                is_income=norm_income,
                tx_type=tx_type,
            )
        )

    billing_cycle = (
        Counter(t.purchase_month for t in transactions).most_common(1)[0][0]
        if transactions
        else datetime.now().strftime("%Y-%m")
    )
    return transactions, billing_cycle


def parse_credit_csv_rows(
    file_bytes: bytes | BinaryIO,
    *,
    required_header_groups: tuple[tuple[str, ...], ...],
    return_skipped: bool = False,
) -> tuple[str, str | None, str | None, str | None, str | None, list[tuple[str, str, str, int, int, int]]] | tuple[str, str | None, str | None, str | None, str | None, list[tuple[str, str, str, int, int, int]], int]:
    """Shared CSV table parser for Chilean credit card CSV statements."""
    text = decode_csv_text(file_bytes)
    preamble, headers, data_rows = extract_csv_table(text, required_header_groups)
    preamble_text = "\n".join(preamble)

    statement_date = extract_labeled_date(
        preamble_text,
        (
            r"Fecha\s+Estado\s+de\s+Cuenta",
            r"Fecha\s+de\s+Facturaci[oó]n",
            r"Fecha\s+Emisi[oó]n",
            r"Fecha\s+Cartola",
        ),
    )
    next_due_date = extract_labeled_date(
        preamble_text,
        (r"Fecha\s+(?:de\s+)?Vencimiento", r"Pagar\s+hasta"),
    )
    card_last4 = extract_card_last4(preamble_text)

    used_cols: set[int] = set()
    date_col = find_column_index(headers, ("fecha", "fecha compra", "fecha transaccion"), exclude=used_cols)
    if date_col is not None:
        used_cols.add(date_col)
    desc_col = find_column_index(headers, ("descripcion", "glosa", "comercio", "detalle"), exclude=used_cols)
    if desc_col is not None:
        used_cols.add(desc_col)
    moneda_col = find_column_index(headers, ("moneda", "divisa", "currency"), exclude=used_cols)
    if moneda_col is not None:
        used_cols.add(moneda_col)
    cuotas_col = find_column_index(headers, ("cuotas", "cuota"), exclude=used_cols)
    if cuotas_col is not None:
        used_cols.add(cuotas_col)
    valor_cuota_col = find_column_index(
        headers,
        ("valor cuota", "monto cuota", "monto facturado", "monto"),
        exclude=used_cols,
        exclude_usd=True,
    )
    if valor_cuota_col is not None:
        used_cols.add(valor_cuota_col)
    monto_total_col = find_column_index(
        headers,
        ("monto total", "monto operacion", "monto compra"),
        exclude=used_cols,
        exclude_usd=True,
    )
    if monto_total_col is not None:
        used_cols.add(monto_total_col)
    titular_col = find_column_index(headers, ("titular", "tarjeta"), exclude=used_cols)

    if valor_cuota_col is None and monto_total_col is None and any(is_usd_header(h) for h in headers):
        raise ParserError(
            "La cartola contiene únicamente montos en dólares (USD), "
            "los cuales no son soportados porque la aplicación opera en pesos chilenos (CLP)."
        )

    raw_rows: list[tuple[str, str, str, int, int, int]] = []
    skipped_usd_rows = 0
    for row in data_rows:
        if date_col is None or desc_col is None or date_col >= len(row) or desc_col >= len(row):
            continue
        date_str = row[date_col]
        desc_raw = " ".join(row[desc_col].split()).strip()
        if not desc_raw or desc_raw.upper().startswith(("TOTAL", "SUBTOTAL", "SALDO ANTERIOR")):
            continue
        iso_date = parse_chilean_date(date_str, reference_date=statement_date)
        if not iso_date:
            continue

        if moneda_col is not None and moneda_col < len(row) and is_foreign_currency_code(row[moneda_col]):
            skipped_usd_rows += 1
            continue

        raw_vc = row[valor_cuota_col] if valor_cuota_col is not None and valor_cuota_col < len(row) else None
        raw_mt = row[monto_total_col] if monto_total_col is not None and monto_total_col < len(row) else None
        if is_usd_amount(raw_vc) or is_usd_amount(raw_mt):
            skipped_usd_rows += 1
            continue

        cuota_str = row[cuotas_col] if cuotas_col is not None and cuotas_col < len(row) else ""
        _, total_cuotas, cuotas_pendientes = parse_installment_spec(cuota_str)

        vc_val = parse_clp_amount(raw_vc) if raw_vc is not None else None
        mt_val = parse_clp_amount(raw_mt) if raw_mt is not None else None
        monto_total, valor_cuota = resolve_credit_amounts(mt_val, vc_val, total_cuotas)
        if monto_total == 0 and valor_cuota == 0:
            continue

        titular = (
            row[titular_col].strip()
            if titular_col is not None and titular_col < len(row) and row[titular_col].strip()
            else "Titular"
        )
        if "adicional" in titular.lower():
            titular = "Adicional"
        else:
            titular = "Titular"

        raw_rows.append((iso_date, desc_raw, titular, monto_total, cuotas_pendientes, valor_cuota))

    raise_if_usd_only(raw_rows, skipped_usd_rows, preamble_text)

    billing_cycle = (
        statement_date[:7]
        if statement_date
        else (
            Counter(r[0][:7] for r in raw_rows).most_common(1)[0][0]
            if raw_rows
            else datetime.now().strftime("%Y-%m")
        )
    )
    if return_skipped:
        return preamble_text, statement_date, next_due_date, card_last4, billing_cycle, raw_rows, skipped_usd_rows
    return preamble_text, statement_date, next_due_date, card_last4, billing_cycle, raw_rows


def parse_debit_csv_rows(
    file_bytes: bytes | BinaryIO,
    *,
    required_header_groups: tuple[tuple[str, ...], ...],
    return_skipped: bool = False,
) -> tuple[str | None, str | None, int | None, list[tuple[str, str, int, int, int | None]]] | tuple[str | None, str | None, int | None, list[tuple[str, str, int, int, int | None]], int]:
    """Shared CSV table parser for Chilean checking/debit CSV statements (dual or signed)."""
    text = decode_csv_text(file_bytes)
    preamble, headers, data_rows = extract_csv_table(text, required_header_groups)
    preamble_text = "\n".join(preamble)

    statement_date = extract_labeled_date(
        preamble_text,
        (r"Fecha\s+Cartola", r"Fecha\s+Emisi[oó]n", r"Cartola\s+al", r"Fecha"),
    )
    account_number = extract_account_number(preamble_text)
    saldo_disponible = extract_saldo_disponible(preamble_text)

    used_cols: set[int] = set()
    date_col = find_column_index(headers, ("fecha", "fecha transaccion", "fecha movimiento"), exclude=used_cols)
    if date_col is not None:
        used_cols.add(date_col)
    desc_col = find_column_index(headers, ("descripcion", "glosa", "detalle", "movimiento"), exclude=used_cols)
    if desc_col is not None:
        used_cols.add(desc_col)
    moneda_col = find_column_index(headers, ("moneda", "divisa", "currency"), exclude=used_cols)
    if moneda_col is not None:
        used_cols.add(moneda_col)
    cargo_col = find_column_index(
        headers,
        ("cargos", "cargo", "cheques y cargos", "cheques"),
        exclude=used_cols,
        exclude_usd=True,
    )
    if cargo_col is not None:
        used_cols.add(cargo_col)
    abono_col = find_column_index(
        headers,
        ("abonos", "abono", "depositos y abonos", "depositos"),
        exclude=used_cols,
        exclude_usd=True,
    )
    if abono_col is not None:
        used_cols.add(abono_col)
    monto_col = find_column_index(headers, ("monto", "importe"), exclude=used_cols, exclude_usd=True)
    if monto_col is not None:
        used_cols.add(monto_col)
    saldo_col = find_column_index(
        headers,
        ("saldo", "saldo contable", "saldo disponible"),
        exclude=used_cols,
        exclude_usd=True,
    )

    if cargo_col is None and abono_col is None and monto_col is None and any(is_usd_header(h) for h in headers):
        raise ParserError(
            "La cartola contiene únicamente montos en dólares (USD), "
            "los cuales no son soportados porque la aplicación opera en pesos chilenos (CLP)."
        )

    raw_rows: list[tuple[str, str, int, int, int | None]] = []
    skipped_usd_rows = 0
    for row in data_rows:
        if date_col is None or desc_col is None or date_col >= len(row) or desc_col >= len(row):
            continue
        desc_raw = " ".join(row[desc_col].split()).strip()
        if not desc_raw or desc_raw.upper().startswith(("SALDO INICIAL", "SALDO FINAL", "TOTAL ")):
            continue
        iso_date = parse_chilean_date(row[date_col], reference_date=statement_date)
        if not iso_date:
            continue

        if moneda_col is not None and moneda_col < len(row) and is_foreign_currency_code(row[moneda_col]):
            skipped_usd_rows += 1
            continue

        raw_cargo = row[cargo_col] if cargo_col is not None and cargo_col < len(row) else None
        raw_abono = row[abono_col] if abono_col is not None and abono_col < len(row) else None
        raw_monto = row[monto_col] if monto_col is not None and monto_col < len(row) else None
        raw_saldo = row[saldo_col] if saldo_col is not None and saldo_col < len(row) else None
        if any(is_usd_amount(v) for v in (raw_cargo, raw_abono, raw_monto, raw_saldo)):
            skipped_usd_rows += 1
            continue

        cargo_val = parse_clp_amount(raw_cargo) if raw_cargo is not None else None
        abono_val = parse_clp_amount(raw_abono) if raw_abono is not None else None
        saldo_val = parse_clp_amount(raw_saldo) if raw_saldo is not None else None

        if cargo_col is not None or abono_col is not None:
            if abono_val is not None and abono_val > 0:
                is_income = 1
                monto = abs(abono_val)
            elif cargo_val is not None and abs(cargo_val) > 0:
                is_income = 0
                monto = abs(cargo_val)
            else:
                continue
        elif raw_monto is not None:
            signed_val = parse_clp_amount(raw_monto)
            if signed_val is None or signed_val == 0:
                continue
            is_income = 1 if signed_val > 0 else 0
            monto = abs(signed_val)
        else:
            continue

        raw_rows.append((iso_date, desc_raw, monto, is_income, saldo_val))

    raise_if_usd_only(raw_rows, skipped_usd_rows, preamble_text)

    if saldo_disponible is None and raw_rows:
        saldo_disponible = raw_rows[-1][4]

    if return_skipped:
        return statement_date, account_number, saldo_disponible, raw_rows, skipped_usd_rows
    return statement_date, account_number, saldo_disponible, raw_rows


_PDF_DATE_START_RE = re.compile(r"^(\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\b")
_PDF_CREDIT_INSTALLMENT_RE = re.compile(
    r"^(?P<date>\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\s+"
    r"(?P<desc>.+?)\s+"
    r"(?:(?P<monto_total>-?\$?\s*[\d\.\,]+)\s+)?"
    r"(?P<cuota>\d{1,2}\s*(?:/|de)\s*\d{1,2})\s+"
    r"(?P<valor_cuota>-?\$?\s*[\d\.\,]+)\s*$",
    re.IGNORECASE,
)
_PDF_CREDIT_SINGLE_RE = re.compile(
    r"^(?P<date>\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\s+"
    r"(?P<desc>.+?)\s+"
    r"(?P<monto>-?\(?\$?\s*[\d\.\,]+-?\)?)\s*$"
)
_PDF_DEBIT_DUAL_RE = re.compile(
    r"^(?P<date>\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\s+"
    r"(?P<desc>.+?)\s+"
    r"(?P<cargo>(?:-?\$?\s*[\d\.\,]+|-))\s+"
    r"(?P<abono>(?:-?\$?\s*[\d\.\,]+|-))\s+"
    r"(?P<saldo>-?\$?\s*[\d\.\,]+)\s*$"
)
_PDF_DEBIT_SIGNED_RE = re.compile(
    r"^(?P<date>\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\s+"
    r"(?P<desc>.+?)\s+"
    r"(?P<monto>-?\$?\s*[\d\.\,]+)\s+"
    r"(?P<saldo>-?\$?\s*[\d\.\,]+)\s*$"
)

_CREDIT_NOISE_PREFIXES = (
    "pagina ",
    "informese",
    "total operaciones",
    "total facturado",
    "total a pagar",
    "subtotal",
    "saldo anterior",
    "monto cancelado",
    "fecha ",
)
_DEBIT_NOISE_PREFIXES = (
    "pagina ",
    "informese",
    "saldo inicial",
    "saldo final",
    "total cargos",
    "total abonos",
    "fecha ",
)


def score_bank_statement(
    ctx: StatementContext,
    *,
    bank_id: str,
    account_type: str,
    supported_formats: tuple[str, ...],
    brand_markers: tuple[str, ...],
    filename_hints: tuple[str, ...],
    credit_markers: tuple[str, ...],
    debit_markers: tuple[str, ...],
) -> float:
    """Calibrated confidence scorer shared by Banco de Chile, Santander, and BCI parsers."""
    if ctx.file_format not in supported_formats or not ctx.text_preview:
        return 0.0
    if has_other_bank_brand(ctx.text_preview, bank_id):
        return 0.0

    header_upper = strip_accents(get_header_zone(ctx.text_preview, max_lines=15)).upper()
    full_upper = strip_accents(ctx.text_preview).upper()
    fname_lower = strip_accents(ctx.filename or "").lower()

    has_brand = any(strip_accents(m).upper() in header_upper for m in brand_markers)
    if not has_brand:
        has_brand = any(strip_accents(m).upper() in full_upper for m in brand_markers)

    has_credit = any(strip_accents(m).upper() in full_upper for m in credit_markers)
    has_debit = any(strip_accents(m).upper() in full_upper for m in debit_markers)
    has_debit_cols = (
        ("CARGO" in full_upper and "ABONO" in full_upper and "SALDO" in full_upper)
        or ("MONTO" in full_upper and "SALDO" in full_upper and "CUOTA" not in full_upper)
    )

    if account_type == "credit_cmr":
        if has_debit_cols and not has_credit:
            return 0.0
        if has_brand and has_credit:
            return 0.95
        if has_brand and ("FECHA" in full_upper and ("CUOTA" in full_upper or "VALOR" in full_upper)):
            return 0.85
        if any(h in fname_lower for h in filename_hints) and has_credit:
            return 0.75
        return 0.0

    # debit_checking
    if ("TARJETA DE CREDITO" in full_upper or "VALOR CUOTA" in full_upper) and not has_debit:
        return 0.0
    if has_brand and (has_debit or has_debit_cols):
        return 0.95
    if has_brand and "FECHA" in full_upper and "SALDO" in full_upper:
        return 0.85
    if any(h in fname_lower for h in filename_hints) and (has_debit or has_debit_cols):
        return 0.75
    return 0.0


def parse_credit_pdf_lines(
    lines: list[str],
    *,
    bank_id: str,
    parser_id: str,
    metadata_text: str | None = None,
    extra_noise_prefixes: tuple[str, ...] = (),
) -> ParsedStatement:
    """Parse credit card PDF text lines into a normalized ParsedStatement."""
    joined = metadata_text if metadata_text is not None else "\n".join(lines[:25])
    statement_date = extract_labeled_date(
        joined,
        (
            r"Fecha\s+Estado\s+de\s+Cuenta",
            r"Fecha\s+(?:de\s+)?Facturaci[oó]n",
            r"Fecha\s+Emisi[oó]n",
        ),
    )
    next_due_date = extract_labeled_date(
        joined,
        (r"Fecha\s+(?:de\s+)?Vencimiento", r"Pagar\s+hasta"),
    )
    card_last4 = extract_card_last4(joined)

    in_table = False
    in_usd_section = False
    skipped_usd_rows = 0
    titular = "Titular"
    pending: list[str] = []
    raw_rows: list[tuple[str, str, str, int, int, int]] = []
    noise_prefixes = tuple(strip_accents(p).lower() for p in (*_CREDIT_NOISE_PREFIXES, *extra_noise_prefixes))

    def _try_match_credit(text_line: str) -> bool:
        nonlocal skipped_usd_rows
        m_inst = _PDF_CREDIT_INSTALLMENT_RE.match(text_line)
        if m_inst:
            iso_date = parse_chilean_date(m_inst.group("date"), reference_date=statement_date)
            if not iso_date:
                return False
            desc_raw = " ".join(m_inst.group("desc").split()).strip()
            raw_mt = m_inst.group("monto_total")
            raw_vc = m_inst.group("valor_cuota")
            if (
                has_trailing_usd_marker(desc_raw, raw_mt)
                or has_trailing_usd_marker(desc_raw, raw_vc)
                or is_usd_amount(raw_mt)
                or is_usd_amount(raw_vc)
            ):
                skipped_usd_rows += 1
                return True
            _, total_cuotas, cuotas_pendientes = parse_installment_spec(m_inst.group("cuota"))
            mt_val = parse_clp_amount(raw_mt) if raw_mt else None
            vc_val = parse_clp_amount(raw_vc)
            monto_total, valor_cuota = resolve_credit_amounts(mt_val, vc_val, total_cuotas)
            raw_rows.append((iso_date, desc_raw, titular, monto_total, cuotas_pendientes, valor_cuota))
            return True

        m_single = _PDF_CREDIT_SINGLE_RE.match(text_line)
        if m_single:
            iso_date = parse_chilean_date(m_single.group("date"), reference_date=statement_date)
            if not iso_date:
                return False
            desc_raw = " ".join(m_single.group("desc").split()).strip()
            raw_monto = m_single.group("monto")
            if has_trailing_usd_marker(desc_raw, raw_monto) or is_usd_amount(raw_monto):
                skipped_usd_rows += 1
                return True
            monto_val = parse_clp_amount(raw_monto)
            if monto_val is None:
                return False
            raw_rows.append((iso_date, desc_raw, titular, monto_val, 0, monto_val))
            return True
        return False

    for line in lines:
        s = " ".join(line.split()).strip()
        if not s:
            continue
        s_ascii_upper = strip_accents(s).upper()

        if is_usd_section_header(s):
            in_usd_section = True
            pending.clear()
            if re.search(r"^FECHA\s+(?:DESCRIPCION|GLOSA|COMERCIO|DETALLE)\b", s_ascii_upper):
                in_table = True
            continue
        if is_clp_section_header(s):
            in_usd_section = False
            pending.clear()
            if re.search(r"^FECHA\s+(?:DESCRIPCION|GLOSA|COMERCIO|DETALLE)\b", s_ascii_upper):
                in_table = True
            continue

        if re.search(r"^FECHA\s+(?:DESCRIPCION|GLOSA|COMERCIO|DETALLE)\b", s_ascii_upper):
            in_table = True
            pending.clear()
            continue

        if "TARJETA ADICIONAL" in s_ascii_upper or "MOVIMIENTOS ADICIONAL" in s_ascii_upper:
            titular = "Adicional"
            pending.clear()
            continue
        if s_ascii_upper in {"TITULAR", "MOVIMIENTOS TITULAR"}:
            titular = "Titular"
            pending.clear()
            continue

        if not in_table:
            continue

        s_ascii_lower = strip_accents(s).lower()
        if any(s_ascii_lower.startswith(p) for p in noise_prefixes):
            continue

        if in_usd_section:
            if _PDF_DATE_START_RE.match(s):
                skipped_usd_rows += 1
            pending.clear()
            continue

        if _PDF_DATE_START_RE.match(s):
            pending = [s]
            if _try_match_credit(s):
                pending.clear()
        elif pending:
            pending.append(s)
            if _try_match_credit(" ".join(pending)):
                pending.clear()

    raise_if_usd_only(raw_rows, skipped_usd_rows, joined)

    billing_cycle = (
        statement_date[:7]
        if statement_date
        else (
            Counter(r[0][:7] for r in raw_rows).most_common(1)[0][0]
            if raw_rows
            else datetime.now().strftime("%Y-%m")
        )
    )
    transactions = build_credit_transactions(raw_rows, billing_cycle=billing_cycle)
    return ParsedStatement(
        statement_date=statement_date,
        next_billing_date=None,
        next_due_date=next_due_date,
        billing_cycle=billing_cycle,
        card_last4=card_last4,
        transactions=transactions,
        bank_id=bank_id,
        parser_id=parser_id,
        account_type="credit_cmr",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


def parse_debit_pdf_lines(
    lines: list[str],
    *,
    bank_id: str,
    parser_id: str,
    metadata_text: str | None = None,
    extra_noise_prefixes: tuple[str, ...] = (),
) -> DebitStatement:
    """Parse checking/debit PDF text lines into a normalized DebitStatement."""
    joined = metadata_text if metadata_text is not None else "\n".join(lines[:25])
    statement_date = extract_labeled_date(
        joined,
        (r"Fecha\s+Cartola", r"Fecha\s+Emisi[oó]n", r"Cartola\s+al", r"Per[ií]odo"),
    )
    account_number = extract_account_number(joined)
    saldo_disponible = extract_saldo_disponible(joined)

    in_table = False
    in_usd_section = False
    skipped_usd_rows = 0
    pending: list[str] = []
    raw_rows: list[tuple[str, str, int, int, int | None]] = []
    noise_prefixes = tuple(strip_accents(p).lower() for p in (*_DEBIT_NOISE_PREFIXES, *extra_noise_prefixes))

    def _try_match_debit(text_line: str) -> bool:
        nonlocal skipped_usd_rows
        m_dual = _PDF_DEBIT_DUAL_RE.match(text_line)
        if m_dual:
            iso_date = parse_chilean_date(m_dual.group("date"), reference_date=statement_date)
            if not iso_date:
                return False
            desc_raw = " ".join(m_dual.group("desc").split()).strip()
            raw_cargo = m_dual.group("cargo")
            raw_abono = m_dual.group("abono")
            raw_saldo = m_dual.group("saldo")
            if (
                has_trailing_usd_marker(desc_raw, raw_cargo)
                or has_trailing_usd_marker(desc_raw, raw_abono)
                or any(is_usd_amount(v) for v in (raw_cargo, raw_abono, raw_saldo))
            ):
                skipped_usd_rows += 1
                return True
            cargo_val = parse_clp_amount(raw_cargo)
            abono_val = parse_clp_amount(raw_abono)
            saldo_val = parse_clp_amount(raw_saldo)
            if abono_val is not None and abono_val > 0:
                is_income = 1
                monto = abs(abono_val)
            elif cargo_val is not None and abs(cargo_val) > 0:
                is_income = 0
                monto = abs(cargo_val)
            else:
                return False
            raw_rows.append((iso_date, desc_raw, monto, is_income, saldo_val))
            return True

        m_signed = _PDF_DEBIT_SIGNED_RE.match(text_line)
        if m_signed:
            iso_date = parse_chilean_date(m_signed.group("date"), reference_date=statement_date)
            if not iso_date:
                return False
            desc_raw = " ".join(m_signed.group("desc").split()).strip()
            raw_monto = m_signed.group("monto")
            raw_saldo = m_signed.group("saldo")
            if (
                has_trailing_usd_marker(desc_raw, raw_monto)
                or is_usd_amount(raw_monto)
                or is_usd_amount(raw_saldo)
            ):
                skipped_usd_rows += 1
                return True
            monto_val = parse_clp_amount(raw_monto)
            saldo_val = parse_clp_amount(raw_saldo)
            if monto_val is None or monto_val == 0:
                return False
            is_income = 1 if monto_val > 0 else 0
            raw_rows.append((iso_date, desc_raw, abs(monto_val), is_income, saldo_val))
            return True

        return False

    for line in lines:
        s = " ".join(line.split()).strip()
        if not s:
            continue
        s_ascii_upper = strip_accents(s).upper()

        if is_usd_section_header(s):
            in_usd_section = True
            pending.clear()
            if re.search(r"^FECHA\s+(?:DESCRIPCION|DETALLE|GLOSA)\b", s_ascii_upper):
                in_table = True
            continue
        if is_clp_section_header(s):
            in_usd_section = False
            pending.clear()
            if re.search(r"^FECHA\s+(?:DESCRIPCION|DETALLE|GLOSA)\b", s_ascii_upper):
                in_table = True
            continue

        if re.search(r"^FECHA\s+(?:DESCRIPCION|DETALLE|GLOSA)\b", s_ascii_upper):
            in_table = True
            pending.clear()
            continue

        if not in_table:
            continue

        s_ascii_lower = strip_accents(s).lower()
        if any(s_ascii_lower.startswith(p) for p in noise_prefixes):
            continue

        if in_usd_section:
            if _PDF_DATE_START_RE.match(s):
                skipped_usd_rows += 1
            pending.clear()
            continue

        if _PDF_DATE_START_RE.match(s):
            pending = [s]
            if _try_match_debit(s):
                pending.clear()
        elif pending:
            pending.append(s)
            if _try_match_debit(" ".join(pending)):
                pending.clear()

    raise_if_usd_only(raw_rows, skipped_usd_rows, joined)

    if saldo_disponible is None and raw_rows:
        saldo_disponible = raw_rows[-1][4]

    transactions, billing_cycle = build_debit_transactions(raw_rows)
    return DebitStatement(
        statement_date=statement_date,
        billing_cycle=billing_cycle,
        account_number=account_number,
        saldo_disponible=saldo_disponible,
        transactions=transactions,
        bank_id=bank_id,
        parser_id=parser_id,
        account_type="debit_checking",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )
