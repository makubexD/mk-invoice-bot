"""R-Q68: how a supplier's invoice difference is worded for the thread and the reply (``_difference``)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import records, screens_invoice
from invoicebot.modules.purchases.check import Gap, differences
from invoicebot.modules.purchases.texts_es import PURCHASES

_PRODUCT = 7
_NAME = "Gaseosa A 500 ml"
_CTX = cast(ModuleContext, SimpleNamespace(texts=PURCHASES.entries))
_REQUEST = cast(records.Request, SimpleNamespace(currency="PEN"))


@pytest.fixture(autouse=True)
def _product_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """The product's name comes from the catalog (the database); a fixed one stands in."""

    async def name(_ctx: Any, product_id: int) -> str:
        assert product_id == _PRODUCT
        return _NAME

    monkeypatch.setattr(screens_invoice, "product_name", name)


async def _said(*gaps: Gap) -> str:
    return await screens_invoice._difference(_CTX, _REQUEST, gaps)


def test_equal_totals_leave_nothing_to_word() -> None:
    """R-Q68: equal totals give no gap, so the comparison has no difference to show."""
    assert differences({}, [], (Decimal("100.00"), Decimal("100.00")), same_currency=True) == ()


async def test_a_total_difference_over_the_quoted_is_shown_as_the_money_of_the_total() -> None:
    """R-Q68: invoiced above quoted shows the excess in the request's currency, of "el total"."""
    (gap,) = differences({}, [], (Decimal("100.00"), Decimal("110.50")), same_currency=True)

    assert await _said(gap) == f"{money(Decimal('10.50'), 'PEN')} · el total"


async def test_a_total_difference_under_the_quoted_is_shown_negative() -> None:
    """R-Q68: invoiced below quoted shows the shortfall as a negative amount, of "el total"."""
    (gap,) = differences({}, [], (Decimal("100.00"), Decimal("90.00")), same_currency=True)

    assert await _said(gap) == f"{money(Decimal('-10.00'), 'PEN')} · el total"


async def test_a_cent_apart_is_still_a_difference() -> None:
    """R-Q68: there is no tolerance: totals one cent apart are reported."""
    (gap,) = differences({}, [], (Decimal("100.00"), Decimal("100.01")), same_currency=True)

    assert await _said(gap) == f"{money(Decimal('0.01'), 'PEN')} · el total"


async def test_a_missing_line_shows_the_quantities_and_the_product_name() -> None:
    """R-Q68: a product whose quantity is short shows bought → invoiced and the product's name."""
    gaps = differences(
        {_PRODUCT: Decimal(10)}, [(_PRODUCT, Decimal(8))], (Decimal(100), Decimal(90)), same_currency=True
    )

    assert await _said(*gaps) == f"{plain(Decimal(10))} → {plain(Decimal(8))} · {_NAME}"


async def test_a_product_absent_from_the_invoice_shows_zero_invoiced() -> None:
    """R-Q68: an ordered product with no invoice line is a difference to zero."""
    gaps = differences(
        {_PRODUCT: Decimal(10)}, [(_PRODUCT, Decimal(0))], (Decimal(1), Decimal(1)), same_currency=True
    )

    assert await _said(*gaps) == f"{plain(Decimal(10))} → {plain(Decimal(0))} · {_NAME}"


async def test_another_currency_shows_both_amounts_of_the_total() -> None:
    """R-Q68: an invoice in another currency shows the quoted and the invoiced amounts, of "el total"."""
    gap = Gap(None, Decimal(100), Decimal(27), "USD")

    assert await _said(gap) == f"{money(Decimal(100), 'PEN')} → {money(Decimal(27), 'USD')} · el total"


async def test_more_gaps_are_counted_after_the_first() -> None:
    """R-Q68: with three gaps the first is shown and the other two are counted by CP-540."""
    first = Gap(_PRODUCT, Decimal(10), Decimal(8))

    said = await _said(first, Gap(_PRODUCT, Decimal(5), Decimal(4)), Gap(_PRODUCT, Decimal(2), Decimal(1)))

    assert said == f"{plain(Decimal(10))} → {plain(Decimal(8))} · {_NAME} y 2 más"
