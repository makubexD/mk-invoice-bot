"""Where an idle focus of the sales module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.sales import records
from invoicebot.modules.sales.screens import button

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "attach": "VE-547",
}
DEFAULT = "VE-546"


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the quotation the step is about and give the button that opens its card (E-D879)."""
    quote_id = number_in(str(focus.state.get("quote", "")))
    quote = None if quote_id is None else await records.get_quote(conn, quote_id)
    if quote is None:
        return None
    return WayBack(
        texts["VE-548"].format(step=plain.place, number=quote.number),
        plain.back,
        (button("open", texts["VE-549"].format(number=quote.number)[:BUTTONS_LABEL_MAX_CHARS], quote.id),),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "ventas"), _record)
