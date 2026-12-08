"""The money of a container's result and of a month (specs/erp/results)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.results import amounts
from invoicebot.modules.results.amounts import Container, Missing, Result
from invoicebot.modules.sales import api as sales_api

D = Decimal


def _sold(total: str, received: str = "0", **changes: object) -> sales_api.figures.Sold:
    sold = sales_api.figures.Sold(1, "RK-2026-013", "Cliente", "USD", D(total), D("3.40"), D(received), False)
    return replace(sold, **changes)


def _bought(
    net: str | None, gross: str | None, invoice: str | None = "F001-120", currency: str = "PEN"
) -> purchases_api.figures.Bought:
    return purchases_api.figures.Bought(
        "Proveedor", currency, invoice, None if net is None else D(net), None if gross is None else D(gross)
    )


def _gasto(amount: str, currency: str = "PEN") -> expenses_api.containers.Gasto:
    return expenses_api.containers.Gasto(
        1, "G-2026-12-04", "Transportista", "Transporte", {currency: D(amount)}, False
    )


def _rs001() -> Container:
    return Container(
        sold=_sold("15400", "10780"),
        invoiced=D("15400"),
        goods=(_bought("44000", "51920"),),
        gastos=(_gasto("1180"), _gasto("590"), _gasto("350", "USD")),
    )


def _result(container: Container) -> Result:
    found = amounts.container_result(container)
    assert isinstance(found, Result)
    return found


def test_a_final_container_has_its_result_margin_and_igv() -> None:
    """R-W11 to R-W15: the numbers of RS-001."""
    found = _result(_rs001())

    assert (found.sale_soles, found.goods_soles, found.gastos_soles) == (D("52360"), D("44000"), D("2960"))
    assert (found.result, found.margin, found.igv_soles) == (D("5400"), D("10.3"), D("7920"))
    assert (found.collected, found.rate, found.missing) == (D("70"), D("3.40"), ())


def test_a_container_without_invoices_or_gastos_is_provisional() -> None:
    """R-W9, R-W14: the numbers of RS-002, from the proforma and the order."""
    found = _result(Container(sold=_sold("12000"), goods=(_bought("36000", "42480", None),)))

    assert (found.sale_soles, found.result, found.margin) == (D("40800"), D("4800"), D("11.8"))
    assert found.missing == (Missing.EXPORT_INVOICE, Missing.SUPPLIER_INVOICE, Missing.GASTOS)


@pytest.mark.parametrize("goods", [(), (_bought(None, None, None),)])
def test_no_confirmed_order_is_a_missing_purchase(
    goods: tuple[purchases_api.figures.Bought, ...],
) -> None:
    """R-W14: no purchase, or a request with no order, is named and adds nothing."""
    found = _result(replace(_rs001(), goods=goods))

    assert (found.goods_soles, found.missing) == (D(0), (Missing.PURCHASE,))


def test_a_balance_closed_with_a_note_is_taken_off() -> None:
    """R-W10: the numbers of RS-007."""
    found = _result(
        Container(
            sold=_sold("14000", "13960", closed=True),
            invoiced=D("14000"),
            goods=(_bought("42400", "50032"),),
            gastos=(_gasto("2772"),),
        )
    )

    assert (found.written_off, found.written_off_soles) == (D("40"), D("136"))
    assert (found.result, found.margin, found.igv_soles) == (D("2292"), D("4.8"), D("7632"))


def test_the_export_invoices_replace_the_proforma() -> None:
    """R-W9: once read, the invoices less credit notes are the sale."""
    found = _result(replace(_rs001(), invoiced=D("15000")))

    assert (found.sale, found.sale_soles) == (D("15000"), D("51000"))


def test_a_closed_balance_a_credit_note_already_took_off_is_not_taken_twice() -> None:
    """R-W10: the invoices equal what was received, so nothing is left to write off."""
    sold = _sold("14000", "13960", closed=True)

    assert _result(Container(sold=sold, invoiced=D("13960"))).written_off == D(0)


@pytest.mark.parametrize(
    "container",
    [
        replace(_rs001(), sold=_sold("15400", rate=None)),
        Container(sold=_sold("50000", currency="PEN", rate=None), gastos=(_gasto("10", "USD"),)),
    ],
)
def test_a_dollar_amount_with_no_rate_asks_for_one(container: Container) -> None:
    """R-W13: a dollar sale or a dollar cost cannot be converted without a rate."""
    assert amounts.container_result(container) == amounts.RateNeeded("USD")


def test_the_typed_rate_is_used_when_the_quotation_has_none() -> None:
    """R-W13: the owner's rate converts the sale and the dollar costs."""
    found = _result(replace(_rs001(), sold=_sold("15400", rate=None), kept_rate=D("3.50")))

    assert (found.rate, found.sale_soles, found.gastos_soles) == (D("3.50"), D("53900"), D("2995"))


def test_soles_sale_and_soles_costs_need_no_rate() -> None:
    """R-W13: nothing to convert; a dollar gasto refunded in full does not change that."""
    container = Container(
        sold=_sold("50000", currency="PEN", rate=None),
        goods=(_bought("44000", "51920"),),
        gastos=(_gasto("1000"), _gasto("0", "USD")),
    )

    found = _result(container)

    assert (found.rate, found.result) == (None, D("5000"))


def test_a_second_foreign_currency_has_no_result() -> None:
    """E-D466: a euro rate never converts a dollar gasto."""
    container = Container(sold=_sold("10000", currency="EUR", rate=D("3.9")), gastos=(_gasto("1", "USD"),))

    assert amounts.container_result(container) == amounts.Unconvertible("USD")


def test_a_zero_sale_has_no_margin() -> None:
    """R-W15: the margin is over the sale, so a sale of zero has none."""
    found = _result(Container(sold=_sold("0", currency="PEN", rate=None), gastos=(_gasto("10"),)))

    assert (found.result, found.margin, found.collected) == (D("-10"), None, None)


def test_the_month_sums_its_containers_and_gastos() -> None:
    """R-W17: containers with no rate and dollar gastos are named and left out."""
    no_rate = amounts.container_result(replace(_rs001(), sold=_sold("15400", rate=None)))
    taxes = expenses_api.containers.Spent("Impuestos", "PEN", D("1590"))
    accounting = expenses_api.containers.Spent("Contabilidad", "PEN", D("600"))
    software = expenses_api.containers.Spent("Servicios", "USD", D("20"))

    month = amounts.month_sum(
        [("RK-2026-013", _result(_rs001())), ("RK-2026-014", no_rate)], [taxes, software, accounting]
    )

    assert (month.counted, month.left_out) == (("RK-2026-013",), ("RK-2026-014",))
    assert (month.sales, month.result, month.margin) == (D("52360"), D("5400"), D("10.3"))
    assert (month.gastos, month.gastos_total, month.left) == ((taxes, accounting), D("2190"), D("3210"))
    assert (month.igv, month.foreign_gastos) == (D("7920"), (software,))


def test_an_empty_month_is_all_zero() -> None:
    """R-W17: no containers and no gastos give zeros and no margin."""
    month = amounts.month_sum([], [])

    assert (month.sales, month.left, month.margin, month.counted) == (D(0), D(0), None, ())
