"""R-E25: totals read or typed fit the cents column, and the pure readers survive hostile text."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.kernel.files import FileText
from invoicebot.modules.exports import bl, invoice, mail_text, packing, ticket, unit

_TOTAL_COLUMN_LIMIT = Decimal(10**10)


@pytest.mark.parametrize(
    "typed", ["9999999999.999", "9999999999.995", "0.001", "0.004", "1" * 40, "-1E+30", "-5"]
)
def test_a_typed_total_that_the_column_cannot_hold_is_refused(typed: str) -> None:
    """R-E25: rounded to cents it would overflow numeric(12,2) or be nothing at all."""
    assert invoice.typed_total(typed) is None


@pytest.mark.parametrize(
    ("typed", "total"), [("9999999999.99", "9999999999.99"), ("0.005", "0.01"), ("3,000.123", "3000.12")]
)
def test_a_typed_total_is_kept_in_cents(typed: str, total: str) -> None:
    """R-E25: what is saved is what the column keeps."""
    assert invoice.typed_total(typed) == Decimal(total)


@pytest.mark.parametrize("text", ["IMPORTE TOTAL 9999999999.999", "IMPORTE TOTAL " + "9" * 40])
def test_a_total_read_that_the_column_cannot_hold_is_not_a_total(text: str) -> None:
    """R-E25: a number read from a text that rounds past the column is no total."""
    assert invoice.total_read(FileText(text)) is None


@pytest.mark.parametrize("stated", [Decimal("-1E+30"), Decimal("-9999999999.999"), Decimal("1E+30")])
def test_a_stated_total_outside_the_column_either_way_is_not_a_total(stated: Decimal) -> None:
    """R-E25: a huge or hugely negative total of an XML is no total, and does not raise."""
    assert invoice.total_read(FileText("x", stated_total=stated)) is None


def test_a_total_read_is_kept_in_cents() -> None:
    """R-E25: three decimals in the text become two."""
    assert invoice.total_read(FileText("IMPORTE TOTAL 3000.126")) == Decimal("3000.13")


_HOSTILE = [
    "",
    "\n" * 500,
    "x" * 100_000,
    "9" * 5_000,
    "1,000," * 2_000,
    "PESO NETO " + "9" * 3_000,
    "BOOKING " + "A1-" * 1_000,
    "KG " * 5_000,
    "٣٤٥ ١٢/٣ ＢＯＯＫＩＮＧ ＡＢＣ１２３４５",
    "\x00\x01‮﻿" * 50,
    "Contenedor: " + "ñ" * 1_000,
]


@pytest.mark.parametrize("text", _HOSTILE)
def test_the_pure_readers_never_raise_on_hostile_text(text: str) -> None:
    """R-E13, R-E21, R-E34: whatever a mail, a file or a message holds, a reader answers or gives None."""
    unit.parse(text)
    unit.read_seals(text)
    ticket.net_weight(text)
    ticket.typed_weight(text)
    packing.typed_net_weight(text)
    mail_text.latest(text)
    mail_text.loading(text)
    mail_text.unit_facts(text)
    mail_text.inspection(text)
    mail_text.document_kind(text)
    invoice.number_read(FileText(text))
    invoice.total_read(FileText(text))
    invoice.typed_total(text)
    bl.compare(
        text,
        bl.Wanted(
            "A B", "CALLAO", None, {"seal_line": "AB1234"}, (bl.Line("Agua", Decimal(5)),), 2, None, None
        ),
    )
