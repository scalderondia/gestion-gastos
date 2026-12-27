from __future__ import annotations

import pytest
from app.utils import (
    parse_clp,
    to_iso_date,
    clean_description,
    canonical_for_key,
    make_dedup_key,
    make_debit_dedup_key,
    SPANISH_MONTHS,
)


def test_parse_clp():
    assert parse_clp("$11.320") == 11320
    assert parse_clp("-$2.424.930") == -2424930
    assert parse_clp("$4.398") == 4398
    assert parse_clp("1.300.000") == 1300000
    assert parse_clp("- 15.000") == -15000
    assert parse_clp("$0") == 0
    assert parse_clp(None) == 0
    assert parse_clp("invalid") == 0


def test_to_iso_date():
    assert to_iso_date("28/11/2026") == "2026-11-28"
    assert to_iso_date("01/01/2025") == "2025-01-01"
    import pytest
    with pytest.raises(ValueError):
        to_iso_date("invalid-date")


def test_clean_description():
    assert clean_description("  COMPRA UBER*   ") == "UBER*"
    assert clean_description("COMPRA JUMBO COSTANERA CENTER") == "JUMBO COSTANERA CENTER"
    assert clean_description("PAGO AUTOMATICO 12-12") == "PAGO AUTOMATICO 12-12"
    assert clean_description("") == ""
    assert clean_description(None) == ""


def test_canonical_for_key():
    assert canonical_for_key("  Uber *  Eats  ") == "UBER * EATS"
    assert canonical_for_key("") == ""
    assert canonical_for_key(None) == ""


def test_make_dedup_key():
    key1 = make_dedup_key("2026-11-27", "COMPRA UBER*", "Titular", 4398, 4398, 0)
    key2 = make_dedup_key("2026-11-27", "COMPRA UBER*", "Titular", 4398, 4398, 0)
    assert key1 == key2
    assert len(key1) == 32

    key_with_cc = make_dedup_key("2026-11-27", "COMPRA UBER*", "Titular", 4398, 4398, 0, credit_card_id=2)
    assert key_with_cc != key1


def test_make_debit_dedup_key():
    key1 = make_debit_dedup_key("2026-11-27", "TRANSFERENCIA", 10000, 1, 0)
    key2 = make_debit_dedup_key("2026-11-27", "TRANSFERENCIA", 10000, 1, 0)
    assert key1 == key2
    assert key1.startswith("deb_")
    assert len(key1) == 32  # "deb_" (4) + 28 chars hex = 32


def test_spanish_months():
    assert SPANISH_MONTHS["enero"] == 1
    assert SPANISH_MONTHS["diciembre"] == 12
    assert SPANISH_MONTHS["december"] == 12


def test_make_debit_dedup_key_normalizes_amount_sign():
    key_pos = make_debit_dedup_key("2026-12-01", "PAGO", 15000, 0, 1)
    key_neg = make_debit_dedup_key("2026-12-01", "PAGO", -15000, 0, 1)
    assert key_pos == key_neg
