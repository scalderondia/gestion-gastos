from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import BinaryIO

from app.parsers.base import (
    BaseStatementParser,
    DebitStatement,
    DebitTransaction,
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
    make_debit_dedup_key,
    parse_clp,
    to_iso_date,
)

DATE_RE = re.compile(r"^(\d{2}/\d{2}/\d{4})\b")
MONEY_RE = re.compile(r"^\$\s*[\d,\.]+$")
HEADER_NOISE = (
    "Cartola de Movimientos",
    "Cuenta Corriente",
    "Cuenta Vista",
    "Cuenta RUT",
    "Saldo Disponible",
    "Saldo Contable",
    "RUT:",
    "Infórmese",
    "Informese",
    "Página",
    "Pagina",
    "FECHA DESCRIPCIÓN",
    "FECHA DESCRIPCION",
    "Listado de movimientos",
    "www.cmfchile",
    "@",
)
ACCT_NUMBER_RE = re.compile(r"(\d[\d\s]{6,})", re.IGNORECASE)
STATEMENT_DATE_ES = re.compile(
    r"(\d{1,2})\s+de\s+(\w+)\s+de\s+(\d{4})", re.IGNORECASE
)

ROW_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+"        # fecha
    r"(.+?)\s+"                         # descripción
    r"(?:(-?\$\s*[\d,\.]+)|-)"            # cargo ($ o -$ o -)
    r"\s+"
    r"(?:(-?\$\s*[\d,\.]+)|-)"            # abono ($ o -$ o -)
    r"\s+"
    r"(-?\$\s*[\d,\.]+)"                # saldo
    r"\s*$"
)
SALDO_DISP_RE = re.compile(r"Saldo\s+Disponible\s+(-?\$\s*[\d,\.]+)", re.IGNORECASE)


def _is_noise(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    for h in HEADER_NOISE:
        if s.lower().startswith(h.lower()):
            return True
    return False


def _guess_tx_type(desc: str, is_income: int) -> str:
    u = desc.upper()
    if is_income:
        if any(k in u for k in ("REMUNERACION", "SUELDO", "SALARIO")):
            return "ingreso"
        if "SUBSIDIO" in u:
            return "ingreso"
        return "ingreso"
    if "PAGO TARJETA CMR" in u or "PAGO TARJETA" in u:
        return "pago_tarjeta"
    if any(k in u for k in ("TRANSF. PARA", "TRANSF PARA", "TRANSFERENCIA PARA")):
        return "transferencia"
    return "gasto"


def parse_falabella_debit_lines(
    all_lines: list[str],
    first_text: str | None = None,
) -> DebitStatement:
    """Parsea líneas de texto extraídas de una cartola de débito Banco Falabella."""
    header_text = first_text if first_text is not None else "\n".join(all_lines[:15])

    statement_date: str | None = None
    m_date = STATEMENT_DATE_ES.search(header_text)
    if m_date:
        day, month_es, year = int(m_date.group(1)), m_date.group(2).lower(), int(m_date.group(3))
        mnum = SPANISH_MONTHS.get(month_es)
        if mnum:
            statement_date = f"{year:04d}-{mnum:02d}-{day:02d}"

    billing_cycle = statement_date[:7] if statement_date else datetime.now().strftime("%Y-%m")

    account_number: str | None = None
    for line in all_lines[:8]:
        m_acct = re.search(r"\b((?:\d\s+)?\d{3}\s+\d{6}\s+\d)\b", line)
        if m_acct:
            account_number = re.sub(r"\s+", "", m_acct.group(1))
            break

    saldo_disponible: int | None = None
    m_sdisp = SALDO_DISP_RE.search(header_text)
    if m_sdisp:
        saldo_disponible = parse_clp(m_sdisp.group(1))

    in_table = False
    in_usd_section = False
    skipped_usd_rows = 0
    raw_rows: list[tuple[str, str, int, int, int]] = []  # date, desc, monto, is_income, saldo
    pending: list[str] = []

    for line in all_lines:
        s = " ".join(line.split()).strip()
        if not s:
            continue
        if is_usd_section_header(s):
            in_usd_section = True
            pending.clear()
            if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N", s, re.IGNORECASE):
                in_table = True
            continue
        if is_clp_section_header(s):
            in_usd_section = False
            pending.clear()
            if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N", s, re.IGNORECASE):
                in_table = True
            continue
        if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N", s, re.IGNORECASE):
            in_table = True
            pending.clear()
            continue
        if not in_table or _is_noise(s):
            continue
        if in_usd_section:
            if DATE_RE.match(s) or ROW_RE.match(s):
                skipped_usd_rows += 1
            pending.clear()
            continue

        m = ROW_RE.match(s)
        if m:
            date_str, desc, cargo_str, abono_str, saldo_str = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
            if (
                has_trailing_usd_marker(desc, cargo_str)
                or has_trailing_usd_marker(desc, abono_str)
                or any(is_usd_amount(v) for v in (cargo_str, abono_str, saldo_str))
            ):
                skipped_usd_rows += 1
                pending.clear()
                continue
            iso = to_iso_date(date_str)
            is_income = 1 if abono_str and abono_str != "-" else 0
            monto = abs(parse_clp(abono_str if is_income else cargo_str))
            raw_rows.append((iso, clean_description(desc), monto, is_income, parse_clp(saldo_str)))
            pending.clear()
        else:
            if DATE_RE.match(s):
                pending = [s]
            elif pending:
                pending.append(s)
                combined = " ".join(pending)
                m2 = ROW_RE.match(combined)
                if m2:
                    date_str, desc, cargo_str, abono_str, saldo_str = m2.group(1), m2.group(2), m2.group(3), m2.group(4), m2.group(5)
                    if (
                        has_trailing_usd_marker(desc, cargo_str)
                        or has_trailing_usd_marker(desc, abono_str)
                        or any(is_usd_amount(v) for v in (cargo_str, abono_str, saldo_str))
                    ):
                        skipped_usd_rows += 1
                        pending.clear()
                        continue
                    iso = to_iso_date(date_str)
                    is_income = 1 if abono_str and abono_str != "-" else 0
                    monto = abs(parse_clp(abono_str if is_income else cargo_str))
                    raw_rows.append((iso, clean_description(desc), monto, is_income, parse_clp(saldo_str)))
                    pending.clear()

    raise_if_usd_only(raw_rows, skipped_usd_rows, header_text)

    if saldo_disponible is None and raw_rows:
        saldo_disponible = raw_rows[0][4]

    if raw_rows:
        month_counts = Counter(r[0][:7] for r in raw_rows)
        billing_cycle = month_counts.most_common(1)[0][0]

    occ_counter: dict[tuple, int] = {}
    transactions: list[DebitTransaction] = []
    for iso, desc, monto, is_income, saldo in raw_rows:
        norm_monto = abs(int(monto or 0))
        norm_income = 1 if is_income else 0
        sig = (iso, canonical_for_key(desc), norm_monto, norm_income)
        occ_counter[sig] = occ_counter.get(sig, 0) + 1
        occ = occ_counter[sig]
        tx_type = _guess_tx_type(desc, norm_income)
        transactions.append(DebitTransaction(
            dedup_key=make_debit_dedup_key(iso, desc, norm_monto, norm_income, occ),
            occurrence_index=occ,
            purchase_date=iso,
            purchase_month=iso[:7],
            billing_cycle=iso[:7],
            description_raw=desc,
            description_clean=clean_description(desc),
            monto=norm_monto,
            saldo=saldo,
            is_income=norm_income,
            tx_type=tx_type,
        ))

    return DebitStatement(
        statement_date=statement_date,
        billing_cycle=billing_cycle,
        account_number=account_number,
        saldo_disponible=saldo_disponible,
        transactions=transactions,
        bank_id="falabella",
        parser_id="falabella_debit_checking",
        account_type="debit_checking",
        skipped_foreign_currency_rows=skipped_usd_rows,
    )


class FalabellaDebitParser(BaseStatementParser):
    """Statement parser plugin for Banco Falabella Cuenta Corriente/Vista debit PDFs."""

    parser_id = "falabella_debit_checking"
    bank_id = "falabella"
    bank_name = "Banco Falabella"
    account_type = "debit_checking"
    supported_formats = ("pdf",)
    priority = 10

    def can_parse(self, ctx: StatementContext) -> float:
        if ctx.file_format != "pdf" or not ctx.text_preview:
            return 0.0
        if has_other_bank_brand(ctx.text_preview, self.bank_id):
            return 0.0

        txt = ctx.text_preview.upper()
        has_brand = "BANCO FALABELLA" in txt or "FALABELLA" in txt
        has_acct_title = any(
            m in txt for m in ("CARTOLA DE MOVIMIENTOS", "CUENTA CORRIENTE", "CUENTA VISTA")
        )
        has_cols = "CARGO" in txt and "ABONO" in txt

        if has_brand and has_acct_title and has_cols:
            return 0.95
        if has_acct_title and has_cols and "CUOTAS PENDIENTES" not in txt:
            return 0.85
        if has_cols and "SALDO" in txt and "CUOTAS PENDIENTES" not in txt:
            return 0.70
        return 0.0

    def parse(
        self,
        file_bytes: bytes | BinaryIO,
        password: str | None = None,
        *,
        filename: str | None = None,
    ) -> DebitStatement:
        all_lines, first_text = extract_pdf_lines(file_bytes, password=password)
        return parse_falabella_debit_lines(all_lines, first_text=first_text)


def parse_falabella_debit_pdf(file_bytes: bytes | BinaryIO, password: str | None = None) -> DebitStatement:
    """Convenience wrapper preserving the legacy function signature."""
    return FalabellaDebitParser().parse(file_bytes, password=password)
