"""Edge review 12: typed and mailed input read the way people write it."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.expenses import month_check, names, reading
from invoicebot.modules.exports import bl, mail_in


@pytest.mark.parametrize(
    "text",
    [
        "Booking Confirmation MAEU1234567",
        "Booking confirmation: MAEU1234567",
        "Re: booking for MAEU1234567",
        "Booking Nº MAEU1234567",
        "booking: maeu1234567",
    ],
)
def test_booking_after_filler_words(text: str) -> None:
    assert mail_in._booking_in(text) == "MAEU1234567"


def test_booking_confirmation_alone_is_no_booking() -> None:
    assert mail_in._booking_in("Booking confirmation attached") is None


@pytest.mark.parametrize("text", ["PESO BRUTO: 18.450,00 KG", "GROSS WEIGHT 18.450 KGS", "18.450 KG"])
def test_european_weight_is_not_read_as_decimals(text: str) -> None:
    assert bl._cargo_weights([text]) == []


@pytest.mark.parametrize(
    ("text", "kg"),
    [("GROSS WEIGHT 18,450.00 KGS", 18450), ("PESO BRUTO: 18450 KG", 18450), ("0.450 KG", Decimal("0.45"))],
)
def test_plain_weights_still_read(text: str, kg: Decimal | int) -> None:
    assert set(bl._cargo_weights([text])) == {Decimal(kg)}


def test_label_keeps_words_apart_across_a_line_break() -> None:
    assert names.clean_label("Guía\nde remisión") == "Guía de remisión"
    assert names.clean_label("Guía\r\nremisión") == "Guía remisión"
    assert names.clean_label("a\tb") == "a b"
    assert names.clean_label("a​b") == "ab"
    assert names.clean_label("\n\n") == ""


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("Factura_F001-123.pdf", ("factura", "F001-123")),
        ("F001-123_scan.pdf", ("factura", "F001-123")),
        ("XF001-1.pdf", None),
        ("F001-1234567890.pdf", None),
    ],
)
def test_document_number_next_to_an_underscore(name: str, found: tuple[str, str] | None) -> None:
    got = reading.doc_from_name(name)
    assert got == found


def test_pending_word_inside_a_payee_name_stays() -> None:
    assert month_check._key("14_Pendientes del Sur") == (14, "pendientes del sur")
    assert month_check._key("14_Grifo -- FACTURA PENDIENTE") == (14, "grifo")


def test_pending_trim_is_anchored_to_the_whole_word() -> None:
    assert month_check._key("14_Club Independiente") == (14, "club independiente")
    assert month_check._key("14_Grifo (PENDIENTE)") == (14, "grifo")
