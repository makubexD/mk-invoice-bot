"""Where an idle focus of the bank module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.bank import ids

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    ids.WAITING: "BA-521",
}
DEFAULT = "BA-520"


async def _record(
    _conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """While the bank waits for statements, one button shows what is still missing (R-K47).

    The step keeps no month (the gaps are read from Drive at each press), so the place is the table's.
    """
    if focus.step != ids.WAITING:
        return None
    return WayBack(plain.place, plain.back, (Button(id=ids.BACK, title=texts["BA-522"]),))


WAY_BACK = with_record(by_step(PLACES, DEFAULT, None), _record)
