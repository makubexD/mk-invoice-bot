"""Where an idle focus of the results module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.results.screens import button
from invoicebot.modules.sales import api as sales_api

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "rate": "RS-531",
}
DEFAULT = "RS-530"


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the quotation the rate is asked for and give the button that opens its result (E-D879)."""
    if focus.step != "rate":
        return None
    quote_id = number_in(str(focus.state.get("quote", "")))
    found = [] if quote_id is None else await sales_api.figures.sold(conn, [quote_id])
    if not found:
        return None
    number = found[0].number
    return WayBack(
        texts["RS-532"].format(number=number),
        plain.back,
        (button("card", texts["RS-533"].format(number=number)[:BUTTONS_LABEL_MAX_CHARS], quote_id),),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "resultados"), _record)
