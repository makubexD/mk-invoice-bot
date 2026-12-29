"""Where an idle focus of the expenses module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.screens import button

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "invtotal": "GA-716",
}
DEFAULT = "GA-715"


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the expense the step is about and give the button that opens its card (R-K47)."""
    expense_id = focus.state.get("expense_id")
    expense = await expenses.get(conn, expense_id) if isinstance(expense_id, int) else None
    if expense is None:
        return None
    return WayBack(
        texts["GA-717"].format(step=plain.place, number=expense.number),
        plain.back,
        (
            button(
                "card", texts["GA-718"].format(number=expense.number)[:BUTTONS_LABEL_MAX_CHARS], expense.id
            ),
        ),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "gastos"), _record)
