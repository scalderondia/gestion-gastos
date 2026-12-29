from __future__ import annotations

import re
from datetime import datetime
from typing import BinaryIO

from app.parsers.base import (
    BaseStatementParser,
    ParsedStatement,
    ParsedTransaction,
    StatementContext,
    extract_pdf_lines,
)
from app.parsers.common import (
    has_other_bank_brand,
    has_trailing_usd_marker,
    is_clp_section_header,
    is_usd_amount,
    is_usd_section_header,
    raise_if_usd_only,
)
from app.utils import (
    SPANISH_MONTHS,
    canonical_for_key,
    clean_description,
    make_dedup_key,
    parse_clp,
    to_iso_date,
)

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
    in_usd_section = False
    skipped_usd_rows = 0

    for line in lines:
        s = " ".join(line.split()).strip()
        if not s:
            continue
        if is_usd_section_header(s):
            in_usd_section = True
            pending_lines.clear()
            if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N\b", s, re.IGNORECASE):
                in_table = True
            continue
        if is_clp_section_header(s):
            in_usd_section = False
            pending_lines.clear()
            if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N\b", s, re.IGNORECASE):
                in_table = True
            continue
        if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N\b", s, re.IGNORECASE):
            in_table = True
            pending_lines.clear()
            continue
        if not in_table:
            continue
        if _is_noise_line(s):
            continue
        if in_usd_section:
            if DATE_RE.match(s) or TRAILING_ROW_RE.match(s):
                skipped_usd_rows += 1
            pending_lines.clear()
            continue

        # Caso 1: La línea empieza con DD/MM/YYYY
        m_date = DATE_RE.match(s)
        if m_date:
            pending_lines = [s]
            rest = s[m_date.end():].strip()
            m_full = TRAILING_ROW_RE.match(rest)
            if m_full:
                desc_raw = " ".join(m_full.group("desc").split())
                if (
                    has_trailing_usd_marker(desc_raw, m_full.group("monto"))
                    or has_trailing_usd_marker(desc_raw, m_full.group("valor_cuota"))
                    or is_usd_amount(m_full.group("monto"))
                    or is_usd_amount(m_full.group("valor_cuota"))
                ):
                    skipped_usd_rows += 1
                    pending_lines.clear()
                    continue
                iso_date = to_iso_date(m_date.group(1))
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

        # Caso 2: Continuación de descripción multilínea
        if pending_lines:
            pending_lines.append(s)
            combined = " ".join(pending_lines)
            m_date2 = DATE_RE.match(combined)
            if m_date2:
                rest = combined[m_date2.end():].strip()
                m_full = TRAILING_ROW_RE.match(rest)
                if m_full:
                    desc_raw = " ".join(m_full.group("desc").split())
                    if (
                        has_trailing_usd_marker(desc_raw, m_full.group("monto"))
                        or has_trailing_usd_marker(desc_raw, m_full.group("valor_cuota"))
                        or is_usd_amount(m_full.group("monto"))
                        or is_usd_amount(m_full.group("valor_cuota"))
                    ):
                        skipped_usd_rows += 1
                        pending_lines.clear()
                        continue
                    iso_date = to_iso_date(m_date2.group(1))
                    raw_rows.append((
                        iso_date,
                        desc_raw,
                        m_full.group("titular"),
                        parse_clp(m_full.group("monto")),
                        int(m_full.group("cuotas")),
                        parse_clp(m_full.group("valor_cuota")),
                    ))
                    pending_lines.clear()

    # Omitir líneas anuladas
    raw_rows = [r for r in raw_rows if not ANULADO_PREFIX_RE.match(r[1])]
    raise_if_usd_only(raw_rows, skipped_usd_rows, joined)

    if period_start and raw_rows:
        date_candidates = [r[0] for r in raw_rows if r[4] == 0] or [r[0] for r in raw_rows]
        max_tx_date = max(date_candidates)
        if max_tx_date < period_start:
            default_cycle = max_tx_date[:7]
            next_billing_date = None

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
        bank_id="falabella",
        parser_id="falabella_cmr_credit",
        account_type="credit_cmr",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


class FalabellaCMRParser(BaseStatementParser):
    """Statement parser plugin for Banco Falabella CMR credit card PDFs."""

    parser_id = "falabella_cmr_credit"
    bank_id = "falabella"
    bank_name = "Banco Falabella"
    account_type = "credit_cmr"
    supported_formats = ("pdf",)
    priority = 10

    def can_parse(self, ctx: StatementContext) -> float:
        if ctx.file_format != "pdf" or not ctx.text_preview:
            return 0.0
        if has_other_bank_brand(ctx.text_preview, self.bank_id):
            return 0.0

        txt = ctx.text_preview.upper()
        if "CARGO" in txt and "ABONO" in txt and "SALDO" in txt and "CUOTAS PENDIENTES" not in txt:
            return 0.0

        has_brand = any(
            m in txt for m in ("TARJETA CMR", "BANCO FALABELLA", "BANCOFALABELLA.CL")
        )
        has_credit_markers = any(
            m in txt
            for m in (
                "CUOTAS PENDIENTES",
                "VALOR CUOTA",
                "PRÓXIMA FACTURACIÓN",
                "PROXIMA FACTURACION",
                "PERÍODO DE FACTURACIÓN",
                "PERIODO DE FACTURACION",
                "TITULAR/ADICIONAL",
            )
        )

        if has_brand and has_credit_markers:
            return 0.95
        if "TARJETA CMR" in txt or ("CUOTAS PENDIENTES" in txt and "VALOR CUOTA" in txt):
            return 0.80
        if "TITULAR" in txt and "ADICIONAL" in txt and "FACTURACI" in txt:
            return 0.60
        return 0.0

    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> ParsedStatement:
        all_lines, first_page_text = extract_pdf_lines(file_bytes, password=password)
        return parse_falabella_lines(all_lines, metadata_text=first_page_text)


def parse_falabella_pdf(file_bytes: bytes | BinaryIO, password: str | None = None) -> ParsedStatement:
    """Convenience wrapper preserving the legacy function signature."""
    return FalabellaCMRParser().parse(file_bytes, password=password)
