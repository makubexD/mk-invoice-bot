"""The cost, suggested price and margin of a quotation."""

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import pricing
from invoicebot.modules.sales.records import Line

DAY = date(2027, 2, 1)
IGV = Decimal(18)


def _price(
    amount: str, currency: str = "PEN", *, includes_igv: bool = False, supplier: str = "Proveedor Uno"
) -> catalog_api.CostPrice:
    return catalog_api.CostPrice(supplier, Decimal(amount), currency, DAY, includes_igv)


def _cost(
    *prices: catalog_api.CostPrice, factor: int = 1, rates: dict[date, Decimal] | None = None
) -> pricing.LineCost | None:
    return pricing.line_cost(catalog_api.CostPrices(factor, prices), IGV, rates or {})


@pytest.mark.parametrize(("includes_igv", "cost"), [(False, "11.80"), (True, "10")])
def test_cost_is_without_igv(includes_igv: bool, cost: str) -> None:
    """R-Q26: a price that includes IGV is brought down to without it."""
    found = _cost(_price("11.80", includes_igv=includes_igv))

    assert found == pricing.LineCost(Decimal(cost), "Proveedor Uno")


def test_cost_is_per_export_unit() -> None:
    """R-Q26: the price times the product's factor."""
    found = _cost(_price("2.50"), factor=12)

    assert found is not None
    assert found.cost_pen == Decimal(30)


def test_a_dollar_price_takes_the_rate_of_its_date() -> None:
    """R-Q26: converted with that date's rate; without it there is no cost."""
    found = _cost(_price("10", "USD"), rates={DAY: Decimal("3.75")})

    assert found is not None
    assert found.cost_pen == Decimal("37.5")
    assert _cost(_price("10", "USD")) is None
    assert _cost(_price("10", "EUR"), rates={DAY: Decimal("3.75")}) is None


def test_the_cheaper_of_two_suppliers_is_the_cost() -> None:
    """R-Q26: two prices of the newest date, compared in soles."""
    found = _cost(
        _price("35"),
        _price("9", "USD", supplier="Proveedor Dos"),
        rates={DAY: Decimal("3.75")},
    )

    assert found == pricing.LineCost(Decimal("33.75"), "Proveedor Dos")


def test_no_price_is_no_cost() -> None:
    """R-Q26: a product never bought has none."""
    assert _cost() is None


@pytest.mark.parametrize(
    ("rate", "price"), [(Decimal("3.5"), "3.14"), (None, "11.00"), (Decimal("3.75"), "2.93")]
)
def test_the_suggested_price_adds_the_margin_and_converts(rate: Decimal | None, price: str) -> None:
    """R-Q27: cost x (1 + margin) / rate, 2 decimals; soles take no rate."""
    assert pricing.suggested(Decimal(10), Decimal(10), rate) == Decimal(price)


def test_the_suggested_price_rounds_half_up() -> None:
    """R-Q27: a half cent goes up."""
    assert pricing.suggested(Decimal("1.005"), Decimal(0), None) == Decimal("1.01")


def test_the_margin_leaves_out_a_line_without_a_cost() -> None:
    """R-Q27: the margin shown compares only the lines that have a cost."""
    lines = [
        Line("Gaseosa", Decimal(10), price=Decimal("4"), cost_pen=Decimal("10")),
        Line("Agua", Decimal(5), price=Decimal("100")),
    ]

    assert pricing.summary(lines, Decimal("3.5")) == pricing.Summary(Decimal("100.00"), Decimal("40.00"))


def test_no_line_with_a_cost_is_no_summary() -> None:
    """R-Q27: nothing to compare with (VE-026)."""
    lines = [Line("Agua", Decimal(5), price=Decimal(2))]

    assert pricing.summary(lines, None) == pricing.Summary(None, None)
