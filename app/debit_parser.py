from __future__ import annotations

import hashlib
import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO

import pdfplumber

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
SPANISH_MONTHS = {
    "enero": 1, "january": 1, "febrero": 2, "february": 2, "marzo": 3, "march": 3,
    "abril": 4, "april": 4, "mayo": 5, "may": 5, "junio": 6, "june": 6,
    "julio": 7, "july": 7, "agosto": 8, "august": 8, "septiembre": 9, "setiembre": 9, "september": 9,
    "octubre": 10, "october": 10, "noviembre": 11, "november": 11, "diciembre": 12, "december": 12,
}

# Columnas: FECHA | DESCRIPCIÓN | CARGO | ABONO | SALDO
# Cargo = egreso (pago), Abono = ingreso (recepción)
# En el PDF ambos pueden aparecer como "$ X,XXX" o "- " cuando no aplica
ROW_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+"        # fecha
    r"(.+?)\s+"                         # descripción
    r"(?:(\$\s*[\d,\.]+)|-)"            # cargo ($ o -)
    r"\s+"
    r"(?:(\$\s*[\d,\.]+)|-)"            # abono ($ o -)
    r"\s+"
    r"(-?\$\s*[\d,\.]+)"                # saldo
    r"\s*$"
)
SALDO_DISP_RE = re.compile(r"Saldo\s+Disponible\s+(-?\$\s*[\d,\.]+)", re.IGNORECASE)


def _parse_clp(s: str | None) -> int:
    if not s:
        return 0
    neg = s.strip().startswith("-")
    val = int(re.sub(r"[\$\s\.,\-]", "", s.strip()) or "0")
    return -val if neg else val


def _to_iso(dd_mm_yyyy: str) -> str:
    return datetime.strptime(dd_mm_yyyy.strip(), "%d/%m/%Y").strftime("%Y-%m-%d")


def _clean(desc: str) -> str:
    return " ".join(desc.split()).strip()


def _make_key(date: str, desc: str, monto: int, is_income: int, occ: int) -> str:
    base = "|".join([date, " ".join(desc.upper().split()), str(monto), str(is_income), str(occ)])
    return "deb_" + hashlib.sha256(base.encode()).hexdigest()[:28]


@dataclass
class DebitTransaction:
    dedup_key: str
    occurrence_index: int
    purchase_date: str
    purchase_month: str
    billing_cycle: str
    description_raw: str
    description_clean: str
    monto: int
    saldo: int | None
    is_income: int              # 1 = abono, 0 = cargo
    tx_type: str                # gasto | ingreso | pago_tarjeta | transferencia


@dataclass
class DebitStatement:
    statement_date: str | None
    billing_cycle: str
    account_number: str | None
    saldo_disponible: int | None
    transactions: list[DebitTransaction]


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


def parse_falabella_debit_pdf(file_bytes: bytes | BinaryIO, password: str | None = None) -> DebitStatement:
    stream = io.BytesIO(file_bytes) if isinstance(file_bytes, (bytes, bytearray)) else file_bytes

    all_lines: list[str] = []
    first_text = ""
    with pdfplumber.open(stream, password=password or "") as pdf:
        for idx, page in enumerate(pdf.pages):
            txt = page.extract_text(layout=False) or ""
            if idx == 0:
                first_text = txt
            all_lines.extend(txt.splitlines())

    # Metadata
    statement_date: str | None = None
    m_date = STATEMENT_DATE_ES.search(first_text)
    if m_date:
        day, month_es, year = int(m_date.group(1)), m_date.group(2).lower(), int(m_date.group(3))
        mnum = SPANISH_MONTHS.get(month_es)
        if mnum:
            statement_date = f"{year:04d}-{mnum:02d}-{day:02d}"

    billing_cycle = statement_date[:7] if statement_date else datetime.now().strftime("%Y-%m")

    account_number: str | None = None
    for line in all_lines[:8]:
        m_acct = re.search(r"(\d{3}\s\d{6}\s\d)", line)
        if m_acct:
            account_number = m_acct.group(1).replace(" ", "")
            break

    saldo_disponible: int | None = None
    m_sdisp = SALDO_DISP_RE.search(first_text)
    if m_sdisp:
        saldo_disponible = _parse_clp(m_sdisp.group(1))

    # Parse rows
    in_table = False
    raw_rows: list[tuple[str, str, int, int, int]] = []  # date, desc, monto, is_income, saldo
    pending: list[str] = []

    for line in all_lines:
        s = " ".join(line.split()).strip()
        if not s:
            continue
        if re.search(r"^FECHA\s+DESCRIPCI[ÓO]N", s, re.IGNORECASE):
            in_table = True
            pending.clear()
            continue
        if not in_table or _is_noise(s):
            continue

        m = ROW_RE.match(s)
        if m:
            date_str, desc, cargo_str, abono_str, saldo_str = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
            iso = _to_iso(date_str)
            is_income = 1 if abono_str else 0
            monto = _parse_clp(abono_str if is_income else cargo_str)
            raw_rows.append((iso, _clean(desc), monto, is_income, _parse_clp(saldo_str)))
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
                    iso = _to_iso(date_str)
                    is_income = 1 if abono_str else 0
                    monto = _parse_clp(abono_str if is_income else cargo_str)
                    raw_rows.append((iso, _clean(desc), monto, is_income, _parse_clp(saldo_str)))
                    pending.clear()

    if saldo_disponible is None and raw_rows:
        saldo_disponible = raw_rows[0][4]

    # Si se descargó hoy una cartola de un mes anterior, usar el mes mayoritario de los movimientos
    if raw_rows:
        month_counts = Counter(r[0][:7] for r in raw_rows)
        billing_cycle = month_counts.most_common(1)[0][0]

    # Assign occurrence indices
    occ_counter: dict[tuple, int] = {}
    transactions: list[DebitTransaction] = []
    for iso, desc, monto, is_income, saldo in raw_rows:
        sig = (iso, desc.upper(), monto, is_income)
        occ_counter[sig] = occ_counter.get(sig, 0) + 1
        occ = occ_counter[sig]
        tx_type = _guess_tx_type(desc, is_income)
        transactions.append(DebitTransaction(
            dedup_key=_make_key(iso, desc, monto, is_income, occ),
            occurrence_index=occ,
            purchase_date=iso,
            purchase_month=iso[:7],
            billing_cycle=iso[:7],
            description_raw=desc,
            description_clean=desc,
            monto=monto,
            saldo=saldo,
            is_income=is_income,
            tx_type=tx_type,
        ))

    return DebitStatement(
        statement_date=statement_date,
        billing_cycle=billing_cycle,
        account_number=account_number,
        saldo_disponible=saldo_disponible,
        transactions=transactions,
    )
