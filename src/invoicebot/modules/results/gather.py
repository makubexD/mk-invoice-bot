"""Read what each container's result is computed from (R-W9 to R-W13). Reads only."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import embarque_lookup
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.results import rates
from invoicebot.modules.results.amounts import Container
from invoicebot.modules.sales import api as sales_api


async def containers(conn: AsyncConnection[Any], sold: Sequence[sales_api.figures.Sold]) -> list[Container]:
    """The records of each accepted quotation in ``sold``, in the same order."""
    quote_ids = [one.quote_id for one in sold]
    shipped = await embarque_lookup.shipped(conn, quote_ids)
    typed = await rates.kept(conn, quote_ids)
    goods_gastos = await purchases_api.figures.supplier_expenses(conn)
    found = []
    for one in sold:
        embarque = shipped.get(one.quote_id)
        bought = await purchases_api.figures.bought(conn, one.number)
        gastos = await expenses_api.containers.of_container(conn, one.quote_id, goods_gastos)
        found.append(
            Container(
                sold=one,
                invoiced=None if embarque is None else embarque.invoiced,
                goods=tuple(bought),
                gastos=tuple(gastos),
                kept_rate=typed.get(one.quote_id),
            )
        )
    return found
