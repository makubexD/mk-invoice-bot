"""Where an idle focus of the purchases module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.screens import button

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "paymail": "CP-543",
    "price_date": "CP-544",
    "newcategory": "CP-545",
    "newlines": "CP-546",
    "date": "CP-547",
    "saving": "CP-548",
}
DEFAULT = "CP-542"


def _request_id(state: Mapping[str, Any]) -> int | None:
    """The request a step keeps: ``request``, or the first number of ``key`` (payment mail) or ``arg``."""
    kept = state.get("request", str(state.get("key", state.get("arg", ""))).partition("_")[0])
    return number_in(str(kept))


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the request the step is about and give the button that opens its card (R-K47)."""
    request_id = _request_id(focus.state)
    request = None if request_id is None else await records.get_request(conn, request_id)
    if request is None:
        return None
    return WayBack(
        texts["CP-550"].format(step=plain.place, number=request.number),
        plain.back,
        (
            button(
                "card", texts["CP-551"].format(number=request.number)[:BUTTONS_LABEL_MAX_CHARS], request.id
            ),
        ),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "compras"), _record)
