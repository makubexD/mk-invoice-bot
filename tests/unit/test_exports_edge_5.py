"""R-E34, R-E13, R-E7: edge cases of what a forwarder mail and typed answers say (review 5). No database."""

from __future__ import annotations

from datetime import date, time

import pytest

from invoicebot.modules.exports import mail_in, mail_text, unit
from invoicebot.modules.exports.screens_close import _sailing
from invoicebot.modules.exports.screens_load import load_day, load_time


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Sin canal rojo, pero inspección mañana", True),
        ("Sin novedad, hay inspección mañana", True),
        ("Sin canal rojo", False),
        ("No hay inspección", False),
        ("No hubo inspección, aforo físico ni canal rojo", False),
        ("No se programó inspección, ni aforo físico", False),
    ],
)
def test_a_denial_ends_at_the_comma(text: str, found: bool) -> None:
    """R-E34: a "sin" before a comma does not deny an inspection announced after it."""
    assert mail_text.inspection(text) is found


@pytest.mark.parametrize("text", ["", "   ", "\r\n\r\n", "Loading on 12/12 at 7pm", "carga ٣/١٢ 😀"])
def test_loading_reads_nothing_from_empty_or_foreign_text(text: str) -> None:
    """R-E34: no day in a Spanish phrase means no offer, and nothing raises."""
    assert mail_text.loading(text) is None


def test_loading_midnight_is_an_hour_not_a_missing_one() -> None:
    """R-E34: "12 am" is 00:00, which a mail's offer must still carry."""
    found = mail_text.loading("carga 12/12 12 am")
    assert found is not None
    assert found.hour == time(0, 0)
    assert found.hour is not None


def test_loading_with_windows_line_ends_and_a_quoted_older_message() -> None:
    """R-E34: CRLF text is read, and the older message below the lead line is not."""
    new = mail_text.latest("Cargamos el 12/12\r\nEl lun, Juan escribió:\r\nCargamos el 01/01")
    assert mail_text.loading(new) == mail_text.Loading(12, 12, None)


def test_latest_of_a_huge_mail_is_capped() -> None:
    """R-E34: a mail of endless lines and endless line length is cut, not read whole."""
    kept = mail_text.latest(("x" * 5_000 + "\n") * 5_000)
    assert len(kept.splitlines()) <= 200
    assert all(len(line) <= 300 for line in kept.splitlines())


@pytest.mark.parametrize("text", ["", "\n\n", "Contenedor:", ": : :", "💥" * 100, "Contenedor: ​"])
def test_unit_facts_of_empty_or_odd_text_assign_no_truck(text: str) -> None:
    """R-E34: nothing, emoji or a label with no value is no truck."""
    assert mail_text.unit_facts(text) == {}


def test_unit_parse_ignores_unknown_labels_in_another_language() -> None:
    """R-E13: English labels are not the parser's vocabulary and are left alone."""
    assert unit.parse("Container: X\nDriver: Y\nSeal: Z") == {"container": None}


def test_a_repeated_label_keeps_the_last_even_when_it_fails() -> None:
    """R-E13: the last Contenedor wins, so a later bad one is None, not the earlier good one."""
    assert unit.parse("Contenedor: ABCU1234567\nContenedor: basura") == {"container": None}


@pytest.mark.parametrize("text", ["", " ", "A1", "A1 B2 C3 D4", "A1 y", "y y", "/ /", "😀 😀 😀 😀"])
def test_seals_outside_two_or_three_are_not_seals(text: str) -> None:
    """R-E13: one, none or four-plus seals read as nothing."""
    assert unit.read_seals(text) == {}


def test_two_seals_with_a_connector_and_empty_parts() -> None:
    """R-E13: "y", commas and doubled separators do not make parts."""
    assert unit.read_seals("A1 y B2") == {"seal_customs": "A1", "seal_line": "B2"}
    assert unit.read_seals("A1,, B2") == {"seal_customs": "A1", "seal_line": "B2"}


def test_an_oversized_seal_is_refused() -> None:
    """R-E13: a seal over the text limit fails the whole answer."""
    assert unit.read_seals("A1 " + "9" * 61) == {}


@pytest.mark.parametrize("text", ["0", "100000", "-5", "1e3", "3.800", "9" * 40, "٣٨٠٠"])
def test_a_tare_outside_the_rules_is_none(text: str) -> None:
    """R-E13: zero, a ton count, a dotted thousand, exponent or non-ASCII digits are not read."""
    assert unit.read("tare_kg", text) is None


@pytest.mark.parametrize("text", ["1/1", "٣/١٢"])
def test_load_day_reads_any_digit_form_without_raising(text: str) -> None:
    """R-E7: other scripts' digits give the day they mean."""
    assert load_day(text, date(2026, 12, 15)) is not None


@pytest.mark.parametrize("text", ["", " ", "0/0", "32/1", "1/13", "29/2x", "1/1/2027", "12-12", "doce"])
def test_load_day_refuses_what_is_not_a_day(text: str) -> None:
    """R-E7: only dd/mm is a day."""
    assert load_day(text, date(2026, 12, 15)) is None


def test_load_day_crosses_new_year_both_ways() -> None:
    """R-E7: January's day in late December is next year; late December's in early January is last year's."""
    assert load_day("2/1", date(2026, 12, 28)) == date(2027, 1, 2)
    assert load_day("28/12", date(2027, 1, 3)) == date(2026, 12, 28)


@pytest.mark.parametrize("text", ["", "24", "7:60", "19:", "7:5", "a", "7pm", "-1"])
def test_load_time_refuses_what_is_not_an_hour(text: str) -> None:
    """R-E7: only h, hh, h:mm are hours."""
    assert load_time(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "15/12",
        "15/12\nMSC\n",
        "15/12\nMSC\n20/12\nextra",
        "20/12\nMSC\n15/12",
        "15/12\n" + "N" * 61 + "\n20/12",
        "15/12\nbuque\nfecha",
    ],
)
def test_sailing_needs_three_lines_in_order(text: str) -> None:
    """R-E7: date, vessel and arrival; an arrival before the sailing or a long vessel is refused."""
    assert _sailing(text, date(2026, 12, 15)) == "EM-060"


def test_sailing_ignores_blank_lines_and_crlf() -> None:
    """R-E7: blank lines between do not count as lines."""
    got = _sailing("15/12\r\n\r\nMSC 😀\r\n\r\n20/12\r\n", date(2026, 12, 15))
    assert isinstance(got, dict)
    assert got["vessel"] == "MSC 😀"


@pytest.mark.parametrize(
    ("text", "booking"),
    [
        ("Booking: ABC1234567", "ABC1234567"),
        ("booking nro. 123456", "123456"),
        ("Booking Nº 240512345", "240512345"),
        ("BOOKING ABCDEFGH", None),
        ("booking 123", None),
        ("booking " + "A1" * 30, None),
        ("", None),
    ],
)
def test_a_named_booking_needs_digits_and_a_bound(text: str, booking: str | None) -> None:
    """R-E31: a word after "booking" is a number only with four digits and a sane length."""
    assert mail_in._booking_in(text) == booking


@pytest.mark.parametrize(
    ("text", "booking", "found"),
    [
        ("Ref ABC12345.", "ABC12345", True),
        ("ABC12345X", "ABC12345", False),
        ("abc12345", "ABC12345", True),
        ("ABC1", "ABC1", False),
        ("", "ABC12345", False),
        ("Ref ABC/12345.", "ABC/12345", True),
        ("Ref ABC12345.", "ABC/12345", True),
        ("Ref MAEU12345678.", "MAEU 12345678", True),
        ("Ref MAEU-12345678.", "MAEU12345678", True),
        ("Ref MAEU 1234-5678.", "maeu-12345678", True),
        ("Ref XMAEU12345678", "MAEU 12345678", False),
        ("Ref A B", "A-B", False),
    ],
)
def test_a_booking_is_mentioned_only_as_a_whole_token(text: str, booking: str, found: bool) -> None:
    """R-E31: a short number or one inside a longer token links nothing."""
    assert mail_in._mentions(text, booking) is found
