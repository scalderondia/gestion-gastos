from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO

import pdfplumber

DATE_RE = re.compile(r"^(\d{2}/\d{2}/\d{4})\b")
MONEY_RE = re.compile(r"^-?\$[\d\.]+$")
TRAILING_ROW_RE = re.compile(
    r"^(?P<desc>.+?)\s+(?P<titular>Titular|Adicional)\s+(?P<monto>-?\$[\d\.]+)\s+(?P<cuotas>\d+)\s+(?P<valor_cuota>-?\$[\d\.]+)\s*$"
)
NEXT_BILLING_RE = re.compile(r"Pr[oó]xima\s+Facturaci[oó]n\s+(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
BILLING_PERIOD_RE = re.compile(
    r"Per[ií]odo\s+de\s+Facturaci[oó]n\s+(\d{2}/\d{2}/\d{4})\s+al\s+(\d{2}/\d{2}/\d{4})",
    re.IGNORECASE,
)
ANULADO_PREFIX_RE = re.compile(r"^ANULADO\s*/", re.IGNORECASE)
NEXT_DUE_RE = re.compile(r"Pr[oó]ximo\s+Vencimiento\s+(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
CARD_RE = re.compile(r"N[uú]mero\s+de\s+tarjeta\s+([\*Xx\s]*\d+)", re.IGNORECASE)

SPANISH_MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}
SPANISH_DATE_RE = re.compile(
    r"(\d{1,2})\s+de\s+([a-záéíóú]+)\s+de\s+(\d{4})",
    re.IGNORECASE,
)

HEADER_NOISE_PREFIXES = (
    "Detalle de Movimientos",
    "Tarjeta CMR",
    "Listado de movimientos",
    "FECHA DESCRIPCIÓN",
    "FECHA DESCRIPCION",
    "Página ",
    "Pagina ",
    "Infórmese sobre",
    "Informese sobre",
    "App Banco Falabella",
    "600 390 6200",
    "Bancofalabella.cl",
    "Número de tarjeta",
    "Próxima Facturación",
    "Próximo Vencimiento",
    "RUT:",
)


@dataclass
class ParsedTransaction:
    purchase_date: str         # YYYY-MM-DD
    purchase_month: str        # YYYY-MM
    billing_cycle: str         # YYYY-MM
    description_raw: str
    description_clean: str
    titular_adicional: str
    monto: int
    cuotas_pendientes: int
    valor_cuota: int
    occurrence_index: int
    dedup_key: str


@dataclass
class ParsedStatement:
    statement_date: str | None
    next_billing_date: str | None
    next_due_date: str | None
    billing_cycle: str
    card_last4: str | None
    transactions: list[ParsedTransaction]


def parse_clp(amount_str: str) -> int:
    cleaned = amount_str.replace("$", "").replace(".", "").replace(",", "").strip()
    return int(cleaned)


def to_iso_date(dd_mm_yyyy: str) -> str:
    dt = datetime.strptime(dd_mm_yyyy.strip(), "%d/%m/%Y")
    return dt.strftime("%Y-%m-%d")


def clean_description(desc: str) -> str:
    text = " ".join(desc.split()).strip()
    if text.upper().startswith("COMPRA "):
        text = text[7:].strip()
    return text


def canonical_for_key(desc: str) -> str:
    return " ".join(desc.upper().split()).strip()


def make_dedup_key(
    purchase_date: str,
    description_raw: str,
    titular_adicional: str,
    monto: int,
    valor_cuota: int,
    occurrence_index: int,
    credit_card_id: int | None = None,
) -> str:
    parts = [
        purchase_date,
        canonical_for_key(description_raw),
        titular_adicional.strip().lower(),
        str(monto),
        str(valor_cuota),
        str(occurrence_index),
    ]
    if credit_card_id is not None:
        parts.append(f"cc:{credit_card_id}")
    base = "|".join(parts)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:32]


def _extract_metadata(
    full_text: str,
) -> tuple[str | None, str | None, str | None, str | None, str | None]:
    statement_date = None
    m_stmt = SPANISH_DATE_RE.search(" ".join(full_text.splitlines()[:12]))
    if m_stmt:
        day, month_name, year = int(m_stmt.group(1)), m_stmt.group(2).lower(), int(m_stmt.group(3))
        month_num = SPANISH_MONTHS.get(month_name)
        if month_num:
            statement_date = f"{year:04d}-{month_num:02d}-{day:02d}"

    period_start = None
    next_billing_date = None
    m_bill = NEXT_BILLING_RE.search(full_text)
    if m_bill:
        next_billing_date = to_iso_date(m_bill.group(1))
    else:
        m_period = BILLING_PERIOD_RE.search(full_text)
        if m_period:
            period_start = to_iso_date(m_period.group(1))
            next_billing_date = to_iso_date(m_period.group(2))

    next_due_date = None
    m_due = NEXT_DUE_RE.search(full_text)
    if m_due:
        next_due_date = to_iso_date(m_due.group(1))

    card_last4 = None
    m_card = CARD_RE.search(full_text)
    if m_card:
        card_last4 = m_card.group(1).strip()[-4:]

    return statement_date, period_start, next_billing_date, next_due_date, card_last4


def _is_noise_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    for prefix in HEADER_NOISE_PREFIXES:
        if s.lower().startswith(prefix.lower()):
            return True
    return False


def parse_falabella_lines(lines: list[str], metadata_text: str | None = None) -> ParsedStatement:
    """Parsea líneas de texto extraídas de un PDF CMR Falabella (soporta descripciones multilínea)."""
    joined = metadata_text if metadata_text is not None else "\n".join(lines)
    statement_date, period_start, next_billing_date, next_due_date, card_last4 = _extract_metadata(joined)

    if next_billing_date:
        default_cycle = next_billing_date[:7]
    elif statement_date:
        default_cycle = statement_date[:7]
    else:
        default_cycle = datetime.now().strftime("%Y-%m")

    # Filtrar contenido dentro de la tabla de movimientos (después de FECHA DESCRIPCIÓN)
    raw_rows: list[tuple[str, str, str, int, int, int]] = []
    pending_lines: list[str] = []
    in_table = False

    for line in lines:
        s = " ".join(line.split()).strip()
        if not s:
            continue
        if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N\b", s, re.IGNORECASE):
            in_table = True
            pending_lines.clear()
            continue
        if not in_table:
            continue
        if _is_noise_line(s):
            continue

        # Caso 1: La línea empieza con DD/MM/YYYY
        m_date = DATE_RE.match(s)
        if m_date:
            # Si había algo pendiente sin resolver, se descarta para no contaminar
            pending_lines = [s]
            rest = s[m_date.end():].strip()
            m_full = TRAILING_ROW_RE.match(rest)
            if m_full:
                iso_date = to_iso_date(m_date.group(1))
                desc_raw = " ".join(m_full.group("desc").split())
                raw_rows.append((
                    iso_date,
                    desc_raw,
                    m_full.group("titular"),
                    parse_clp(m_full.group("monto")),
                    int(m_full.group("cuotas")),
                    parse_clp(m_full.group("valor_cuota")),
                ))
                pending_lines.clear()
            continue

        # Caso 2: Continuación de descripción multilínea (ej. "CESANTIA 75562 Titular $1947 0 $1947")
        if pending_lines:
            pending_lines.append(s)
            combined = " ".join(pending_lines)
            m_date2 = DATE_RE.match(combined)
            if m_date2:
                rest = combined[m_date2.end():].strip()
                m_full = TRAILING_ROW_RE.match(rest)
                if m_full:
                    iso_date = to_iso_date(m_date2.group(1))
                    desc_raw = " ".join(m_full.group("desc").split())
                    raw_rows.append((
                        iso_date,
                        desc_raw,
                        m_full.group("titular"),
                        parse_clp(m_full.group("monto")),
                        int(m_full.group("cuotas")),
                        parse_clp(m_full.group("valor_cuota")),
                    ))
                    pending_lines.clear()

    # Omitir líneas anuladas (ej. "ANULADO / COMPRA ..." que Falabella lista con monto positivo al cuotificar)
    raw_rows = [r for r in raw_rows if not ANULADO_PREFIX_RE.match(r[1])]

    # Respaldo contra bug de Falabella: al descargar meses anteriores facturados, el encabezado suele
    # mantener el "Periodo de Facturación" del último mes (ej. 30/09 al 29/10) aunque todos los
    # movimientos del PDF sean de septiembre o antes. Si ninguna compra cae en/después de period_start,
    # deducimos el billing_cycle desde la fecha máxima real de los movimientos del documento.
    if period_start and raw_rows:
        date_candidates = [r[0] for r in raw_rows if r[4] == 0] or [r[0] for r in raw_rows]
        max_tx_date = max(date_candidates)
        if max_tx_date < period_start:
            default_cycle = max_tx_date[:7]
            next_billing_date = None

    # Asignar índice de ocurrencia dentro del mismo documento para compras idénticas el mismo día
    occurrence_counter: dict[tuple[str, str, str, int, int], int] = {}
    parsed_txs: list[ParsedTransaction] = []

    for iso_date, desc_raw, titular, monto, cuotas, valor_cuota in raw_rows:
        sig = (iso_date, canonical_for_key(desc_raw), titular.lower(), monto, valor_cuota)
        occurrence_counter[sig] = occurrence_counter.get(sig, 0) + 1
        occ = occurrence_counter[sig]

        dedup_key = make_dedup_key(iso_date, desc_raw, titular, monto, valor_cuota, occ)
        parsed_txs.append(
            ParsedTransaction(
                purchase_date=iso_date,
                purchase_month=iso_date[:7],
                billing_cycle=default_cycle,
                description_raw=desc_raw,
                description_clean=clean_description(desc_raw),
                titular_adicional=titular,
                monto=monto,
                cuotas_pendientes=cuotas,
                valor_cuota=valor_cuota,
                occurrence_index=occ,
                dedup_key=dedup_key,
            )
        )

    return ParsedStatement(
        statement_date=statement_date,
        next_billing_date=next_billing_date,
        next_due_date=next_due_date,
        billing_cycle=default_cycle,
        card_last4=card_last4,
        transactions=parsed_txs,
    )


def parse_falabella_pdf(file_bytes: bytes | BinaryIO, password: str | None = None) -> ParsedStatement:
    stream = io.BytesIO(file_bytes) if isinstance(file_bytes, (bytes, bytearray)) else file_bytes
    all_lines: list[str] = []
    first_page_text = ""

    with pdfplumber.open(stream, password=password or "") as pdf:
        for idx, page in enumerate(pdf.pages):
            txt = page.extract_text(layout=False) or ""
            if idx == 0:
                first_page_text = txt
            all_lines.extend(txt.splitlines())

    return parse_falabella_lines(all_lines, metadata_text=first_page_text)
