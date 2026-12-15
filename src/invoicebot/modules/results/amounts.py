"""The arithmetic of a container's result and a month's sum (R-W9 to R-W15, R-W17). No I/O."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.sales import api as sales_api

SOLES = "PEN"
_DOLLARS = "USD"
_CENTS = Decimal("0.01")
_TENTHS = Decimal("0.1")
_WHOLE = Decimal(1)


class Missing(Enum):
    """What keeps a result provisional, in the order the screen names it (R-W14)."""

    EXPORT_INVOICE = "export_invoice"
    SUPPLIER_INVOICE = "supplier_invoice"
    PURCHASE = "purchase"
    GASTOS = "gastos"


@dataclass(frozen=True)
class Container:
    """What one container's records say, each amount in its own currency.

    ``invoiced`` is the embarque's export invoices less credit notes, in the quotation's currency,
    None until they are read. ``kept_rate`` is the rate the owner typed for this container.
    """

    sold: sales_api.figures.Sold
    invoiced: Decimal | None = None
    goods: tuple[purchases_api.figures.Bought, ...] = ()
    gastos: tuple[expenses_api.containers.Gasto, ...] = ()
    kept_rate: Decimal | None = None


@dataclass(frozen=True)
class Result:
    """One container's result.

    ``sale`` and ``written_off`` are in the quotation's currency, every ``*_soles`` field and
    ``result`` in soles. ``rate`` is None when nothing needed converting; ``margin`` and
    ``collected`` (percentages) are None for a sale of zero.
    """

    sale: Decimal
    written_off: Decimal
    rate: Decimal | None
    sale_soles: Decimal
    written_off_soles: Decimal
    goods_soles: Decimal
    igv_soles: Decimal
    gastos_soles: Decimal
    result: Decimal
    margin: Decimal | None
    collected: Decimal | None
    missing: tuple[Missing, ...]


@dataclass(frozen=True)
class RateNeeded:
    """No result until the owner types the soles for one unit of ``currency`` (R-W13)."""

    currency: str


@dataclass(frozen=True)
class Unconvertible:
    """No result: ``currency`` is not the one the container's single rate converts (E-D466)."""

    currency: str


Outcome = Result | RateNeeded | Unconvertible


@dataclass(frozen=True)
class Month:
    """A month in soles (R-W17).

    ``left_out`` names the containers with no result; ``foreign_gastos`` are the gastos with no
    container that are not in soles. Neither is in any total.
    """

    counted: tuple[str, ...]
    sales: Decimal
    result: Decimal
    margin: Decimal | None
    gastos: tuple[expenses_api.containers.Spent, ...]
    gastos_total: Decimal
    left: Decimal
    igv: Decimal
    left_out: tuple[str, ...]
    foreign_gastos: tuple[expenses_api.containers.Spent, ...]


def in_soles(amount: Decimal, currency: str, rate: Decimal | None) -> Decimal:
    """``amount`` in soles, to the cent.

    Raises:
        ValueError: ``currency`` is not soles and there is no rate.
    """
    if currency == SOLES:
        return amount
    if rate is None:
        raise ValueError(f"no rate to convert {currency}")
    return (amount * rate).quantize(_CENTS, rounding=ROUND_HALF_UP)


def _percent(part: Decimal, whole: Decimal, step: Decimal) -> Decimal | None:
    if whole == 0:
        return None
    # Adding zero turns a "-0.0" (a result a few cents under zero) into "0.0".
    return (part * 100 / whole).quantize(step, rounding=ROUND_HALF_UP) + 0


def _foreign(container: Container) -> set[str]:
    """The currencies other than soles that this result has to convert."""
    used = {container.sold.currency}
    used.update(bought.currency for bought in container.goods if bought.net is not None)
    for gasto in container.gastos:
        used.update(currency for currency, amount in gasto.paid.items() if amount != 0)
    return used - {SOLES}


def _missing(container: Container) -> tuple[Missing, ...]:
    goods = container.goods
    lacks = {
        Missing.EXPORT_INVOICE: container.invoiced is None,
        Missing.SUPPLIER_INVOICE: any(b.net is not None and b.invoice is None for b in goods),
        Missing.PURCHASE: not goods or any(b.net is None for b in goods),
        Missing.GASTOS: not container.gastos,
    }
    return tuple(what for what, lacking in lacks.items() if lacking)


def _compute(container: Container, rate: Decimal | None) -> Result:
    sold = container.sold
    sale = sold.total if container.invoiced is None else container.invoiced
    written_off = max(sale - sold.received, Decimal(0)) if sold.closed else Decimal(0)
    sale_soles = in_soles(sale, sold.currency, rate)
    written_off_soles = in_soles(written_off, sold.currency, rate)
    goods_soles = igv_soles = gastos_soles = Decimal(0)
    for bought in container.goods:
        if bought.net is None or bought.gross is None:
            continue
        net = in_soles(bought.net, bought.currency, rate)
        goods_soles += net
        igv_soles += in_soles(bought.gross, bought.currency, rate) - net
    for gasto in container.gastos:
        for currency, amount in gasto.paid.items():
            if amount != 0:
                gastos_soles += in_soles(amount, currency, rate)
    result = sale_soles - written_off_soles - goods_soles - gastos_soles
    return Result(
        sale=sale,
        written_off=written_off,
        rate=rate,
        sale_soles=sale_soles,
        written_off_soles=written_off_soles,
        goods_soles=goods_soles,
        igv_soles=igv_soles,
        gastos_soles=gastos_soles,
        result=result,
        margin=_percent(result, sale_soles, _TENTHS),
        collected=_percent(sold.received, sale, _WHOLE),
        missing=_missing(container),
    )


def container_result(container: Container) -> Outcome:
    """The container's result, or why there is none yet.

    The one rate is the quotation's currency in soles (dollars for a quotation in soles): the
    quotation's own, else the one the owner typed.
    """
    sold = container.sold
    converted = _DOLLARS if sold.currency == SOLES else sold.currency
    foreign = _foreign(container)
    if others := sorted(foreign - {converted}):
        return Unconvertible(others[0])
    if not foreign:
        return _compute(container, None)
    rate = sold.rate if sold.rate is not None else container.kept_rate
    return RateNeeded(converted) if rate is None else _compute(container, rate)


def month_sum(
    containers: Sequence[tuple[str, Outcome]], loose: Iterable[expenses_api.containers.Spent]
) -> Month:
    """The month of the containers loaded in it and of the gastos with no container."""
    counted = [(number, found) for number, found in containers if isinstance(found, Result)]
    spent = tuple(loose)
    gastos = tuple(one for one in spent if one.currency == SOLES)
    gastos_total = sum((one.amount for one in gastos), Decimal(0))
    sales = sum((found.sale_soles for _, found in counted), Decimal(0))
    result = sum((found.result for _, found in counted), Decimal(0))
    return Month(
        counted=tuple(number for number, _ in counted),
        sales=sales,
        result=result,
        margin=_percent(result, sales, _TENTHS),
        gastos=gastos,
        gastos_total=gastos_total,
        left=result - gastos_total,
        igv=sum((found.igv_soles for _, found in counted), Decimal(0)),
        left_out=tuple(number for number, found in containers if not isinstance(found, Result)),
        foreign_gastos=tuple(one for one in spent if one.currency != SOLES),
    )
