"""The typed lines of a quotation."""

from decimal import Decimal

import pytest

from invoicebot.kernel import typed_lines as lines
from invoicebot.kernel.typed_lines import LINE_ROWS


@pytest.mark.parametrize(
    ("text", "quantity", "product"),
    [
        ("200 gaseosa 500", "200", "gaseosa 500"),
        ("gaseosa 500 x 200", "200", "gaseosa 500"),
        ("gaseosa 500 X200", "200", "gaseosa 500"),
        ("1,200 caja", "1200", "caja"),
        ("2.5 saco", "2.5", "saco"),
        ("200 caja x 12", "200", "caja x 12"),
    ],
)
def test_line_is_read_in_both_forms(text: str, quantity: str, product: str) -> None:
    """R-Q25: the quantity first, or the product, ``x`` and the quantity."""
    assert lines.parse(text) == lines.TypedLines((lines.TypedLine(Decimal(quantity), product),), ())


@pytest.mark.parametrize(
    "text", ["gaseosa", "0 gaseosa", "gaseosa x 0", "200", "1,20 caja", "999999999 caja"]
)
def test_line_without_a_positive_quantity_and_a_product_is_unread(text: str) -> None:
    """R-Q25: a line that cannot be read is returned as typed, not guessed."""
    assert lines.parse(text) == lines.TypedLines((), (text,))


def test_empty_lines_are_skipped() -> None:
    """R-Q25: one product per line; blank lines mean nothing."""
    typed = lines.parse("\n 200 gaseosa \n\n  \nagua\n")
    assert [line.product for line in typed.lines] == ["gaseosa"]
    assert typed.unread == ("agua",)


def test_lines_past_the_cap_are_counted_not_read() -> None:
    """R-Q25: a message holds no more lines than the proforma does."""
    typed = lines.parse("\n".join(["1 caja"] * (LINE_ROWS + 2)))
    assert len(typed.lines) == LINE_ROWS
    assert typed.over == 2


def test_too_long_a_line_is_unread_and_cut() -> None:
    """R-Q25: a line over the cap is not read, and comes back no longer than the cap."""
    typed = lines.parse("1 " + "a" * lines.LINE_MAX)
    assert typed.lines == ()
    assert len(typed.unread[0]) == lines.LINE_MAX
