"""R-G8, R-G10, R-G14, R-G15, R-G17, R-G22: numbers, folder names, concepts, dates and money texts."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from invoicebot.modules.expenses.names import (
    InvoiceState,
    ParsedConcept,
    clean_label,
    clean_short_name,
    concept,
    date_text,
    doc_text,
    folder_name,
    has_oversized_prefix,
    invoice_file_name,
    money,
    month_of,
    nn_prefix,
    nn_text,
    number_query,
    number_text,
    parse_concept,
    parse_date_text,
    payment_state,
    proof_file_name,
    short_name_of,
)

TODAY = date(2026, 11, 30)


@pytest.mark.parametrize(("nn", "text"), [(7, "07"), (14, "14"), (100, "100")])
def test_nn_text_has_two_digits_or_three_past_99(nn: int, text: str) -> None:
    """R-G8: the payee number is padded to two digits."""
    assert nn_text(nn) == text


def test_number_text_names_the_year_month_and_number() -> None:
    """R-G10: the expense number reads G-year-month-n."""
    assert number_text(2026, 11, 14) == "G-2026-11-14"
    assert number_text(2026, 11, 1) == "G-2026-11-01"
    assert number_text(2026, 11, 100) == "G-2026-11-100"


def test_folder_name_cleans_the_short_name() -> None:
    """R-G8: slashes become dashes, spaces collapse and the ends are trimmed; control characters go."""
    assert folder_name(14, "  Grifo  Sur/Norte ") == "14_Grifo Sur-Norte"
    assert folder_name(3, "A\\B\x00\tC") == "03_A-BC"


def test_short_name_of_is_the_part_after_the_first_underscore() -> None:
    """R-G8: the folder name's tail is the short name, even when it holds underscores."""
    assert short_name_of("14_Grifo Sur") == "Grifo Sur"
    assert short_name_of("14_Grifo_Sur") == "Grifo_Sur"


@pytest.mark.parametrize(("name", "expected"), [("03_Otro", 3), ("7_x", 7), ("Otro", None), ("1234_x", None)])
def test_nn_prefix_reads_one_to_three_digits(name: str, expected: int | None) -> None:
    """R-G8: hand-made folders may use one digit; four digits or none is not a number."""
    assert nn_prefix(name) == expected


@pytest.mark.parametrize(
    ("state", "doc", "expected"),
    [
        ("missing", None, "(14_Grifo Sur) -- FACTURA PENDIENTE"),
        ("filed", "F001-123", "(14_Grifo Sur) -- F001-123"),
        ("not_applicable", None, "(14_Grifo Sur) -- SIN FACTURA"),
    ],
)
def test_concept_follows_the_invoice_state(state: InvoiceState, doc: str | None, expected: str) -> None:
    """R-G15: the book concept names the document, or says it is pending or not applicable."""
    assert concept("14_Grifo Sur", state, doc) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(14_GRIFO SUR) -- f001 - 123", ParsedConcept(14, "GRIFO SUR", "F001-123")),
        ("(3_Peaje) ", ParsedConcept(3, "Peaje", None)),
        ("(3_Peaje) -- ", ParsedConcept(3, "Peaje", None)),
        ("ITF", None),
    ],
)
def test_parse_concept_reads_the_parts_back(text: str, expected: ParsedConcept | None) -> None:
    """R-G17: the document loses its spaces and is capitalised; a text that is no concept gives None."""
    assert parse_concept(text) == expected


def test_date_text_pads_day_and_month() -> None:
    """R-G17: dates read dd/mm/yyyy."""
    assert date_text(date(2026, 11, 4)) == "04/11/2026"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("4/11/2026", date(2026, 11, 4)), ("04/11/2026", date(2026, 11, 4)), ("31/02/2026", None), ("x", None)],
)
def test_parse_date_text_reads_real_dates_only(text: str, expected: date | None) -> None:
    """R-G17: d/m/yyyy and dd/mm/yyyy parse; an impossible date does not."""
    assert parse_date_text(text) == expected


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [(Decimal(1200), "PEN", "S/ 1,200.00"), (Decimal("12.5"), "USD", "USD 12.50")],
)
def test_money_has_the_symbol_thousands_and_two_decimals(
    amount: Decimal, currency: str, expected: str
) -> None:
    """Spec §4: S/ for soles, USD for dollars, two decimals."""
    assert money(amount, currency) == expected


def test_document_and_file_names() -> None:
    """R-G14: the document number joins serie and number; the files carry their kind and number."""
    assert doc_text("F001", "123") == "F001-123"
    assert invoice_file_name("Factura", "F001-123") == "Factura_F001-123.pdf"
    assert invoice_file_name("Boleta", "B001-9") == "Boleta_B001-9.pdf"
    assert proof_file_name(1, "jpg") == "Pago_01.jpg"


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        (None, "pagado S/ 1,200.00"),
        (Decimal(1500), "pago parcial"),
        (Decimal(1200), "pagado"),
        (Decimal(1000), "pagado de más"),
    ],
)
def test_payment_state_compares_the_payments_with_the_invoice(total: Decimal | None, expected: str) -> None:
    """R-G14: no invoice total names the amount; otherwise below, equal or above the total."""
    assert payment_state(Decimal(1200), "PEN", total) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("G-2026-11-14", (2026, 11, 14)),
        ("2026-11-14", (2026, 11, 14)),
        ("11-14", (2026, 11, 14)),
        ("14", (2026, 11, 14)),
        ("2025-13-01", None),
        ("0", None),
        ("Grifo", None),
    ],
)
def test_number_query_fills_the_year_and_month_it_is_not_given(
    text: str, expected: tuple[int, int, int] | None
) -> None:
    """R-G22: an expense number typed in full or short; anything else is not a number."""
    assert number_query(text, TODAY) == expected


def test_month_of_uses_the_local_month() -> None:
    """E-D007: 03:00 UTC on 1 December is still November in Lima."""
    assert month_of(datetime(2026, 12, 1, 3, 0, tzinfo=UTC), ZoneInfo("America/Lima")) == (2026, 11)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Grifo\x00 Sur ", "Grifo Sur"),
        ("a" * 50, "a" * 40),
        ("(x)", None),
        ("", None),
        ("  \x01 ", None),
    ],
)
def test_clean_short_name(text: str, expected: str | None) -> None:
    """R-G17, D10: control characters and spaces cleaned, 40 characters at most, no parentheses."""
    assert clean_short_name(text) == expected


def test_clean_label_cuts_to_twenty_characters() -> None:
    """D10: a label is at most 20 characters."""
    assert len(clean_label("guía de remisión larga 2026")) == 20
    assert clean_label("guía de remisión larga 2026") == "guía de remisión lar"


@pytest.mark.parametrize(
    ("name", "expected"), [("1000_B", True), ("999_B", False), ("01_A", False), ("x", False)]
)
def test_has_oversized_prefix(name: str, expected: bool) -> None:
    """R-G8: four or more digits before the underscore is never a payee number."""
    assert has_oversized_prefix(name) is expected
