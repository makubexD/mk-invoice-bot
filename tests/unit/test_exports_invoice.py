"""The export invoice against the agreed proforma (R-E24). Synthetic data only."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from invoicebot.kernel.files import FileText, InvoiceLine
from invoicebot.modules.exports import invoice

_WANTED = invoice.Wanted(
    tax_id="12-3456789",
    currency="USD",
    total=Decimal("3000.00"),
    lines=(
        invoice.Line(Decimal(400), Decimal("1000.00")),
        invoice.Line(Decimal(800), Decimal("2000.00")),
    ),
)
_XML = FileText(
    "",
    doc="E001-12",
    buyer="12-3456789",
    stated_total=Decimal("3000.00"),
    stated_currency="USD",
    lines=(
        InvoiceLine("Agua", Decimal(800), Decimal("2000.00")),
        InvoiceLine("Gaseosa", Decimal(400), Decimal("1000.00")),
    ),
)
_ROWS = "400.00 CAJA AGUA 625ML 2.50 1,000.00\n800.00 CAJA GASEOSA 2.50 2,000.00"
_HEAD = "FACTURA ELECTRONICA E001-12\nID 12-3456789\nTipo de Moneda : DOLAR AMERICANO"
_PDF = f"{_HEAD}\n{_ROWS}\nImporte Total : $3,000.00"


@pytest.mark.parametrize("read", [_XML, FileText(_PDF)], ids=["xml", "pdf"])
def test_an_invoice_like_the_proforma_is_all_right(read: FileText) -> None:
    """R-E24: tax id, currency, total and each line, in any order."""
    result = invoice.check(read, _WANTED)

    assert result.ok
    assert invoice.number_read(read) == "E001-12"
    assert invoice.total_read(read) == Decimal("3000.00")


def test_two_lines_merged_into_one_are_wrong() -> None:
    """R-E24: the lines are one per proforma line."""
    merged = f"{_HEAD}\n1,200.00 CAJA BEBIDAS 2.50 3,000.00\nImporte Total : $3,000.00"
    one = replace(_XML, lines=(InvoiceLine("Bebidas", Decimal(1200), Decimal("3000.00")),))

    assert invoice.check(FileText(merged), _WANTED).lines == ("✗", "✗")
    result = invoice.check(one, _WANTED)
    assert (result.lines, result.count, result.ok) == (("✗", "✗"), 1, False)


def test_an_extra_line_in_the_xml_is_wrong() -> None:
    """R-E24: from XML the line count is checked too."""
    extra = replace(_XML, lines=(*_XML.lines, InvoiceLine("Flete", Decimal(1), Decimal("0.00"))))

    result = invoice.check(extra, _WANTED)

    assert (result.lines, result.count, result.ok) == (("✓", "✓"), 3, False)


@pytest.mark.parametrize(
    "read",
    [
        replace(_XML, stated_currency="EUR"),
        FileText(_PDF.replace("DOLAR AMERICANO", "SOLES")),
    ],
    ids=["xml", "pdf"],
)
def test_another_currency_is_wrong(read: FileText) -> None:
    """R-E24: the currency is the proforma's."""
    assert invoice.check(read, _WANTED).currency == "✗"


def test_another_total_and_buyer_are_wrong() -> None:
    """R-E24: the XML names the buyer and the total."""
    result = invoice.check(replace(_XML, buyer="99", stated_total=Decimal("2999.00")), _WANTED)

    assert (result.tax_id, result.total) == ("✗", "✗")


def test_a_photo_that_reads_nothing_is_unknown() -> None:
    """R-E24: ``?`` everywhere, no number."""
    result = invoice.check(FileText(""), _WANTED)

    assert (result.tax_id, result.currency, result.total, result.lines) == ("?", "?", "?", ("?", "?"))
    assert not result.ok
    assert invoice.number_read(FileText("")) is None


def test_equal_lines_need_a_row_each() -> None:
    """R-E24: one row never answers two proforma lines."""
    twice = replace(_WANTED, lines=(_WANTED.lines[0], _WANTED.lines[0]))

    assert invoice.check(FileText(_PDF), twice).lines == ("✓", "✗")


def test_a_number_too_large_for_a_total_is_none() -> None:
    """R-E24: what a text says is untrusted."""
    assert invoice.total_read(FileText("IMPORTE TOTAL 99999999999999")) is None
