"""Where an idle focus of the tax module was and how to pick it up (R-K47, E-D880)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.tax import records
from invoicebot.modules.tax.screens import button, month_key, month_label
from invoicebot.modules.tax.screens_files import AMOUNT_STEP, FILE_STEP
from invoicebot.modules.tax.screens_refunds import REFUND_STEP

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    FILE_STEP: "IM-521",
    AMOUNT_STEP: "IM-522",
    REFUND_STEP: "IM-523",
}
DEFAULT = "IM-520"
#: The kinds of file a month waits for, each reopened by the press that asks for it.
_MONTH_KINDS = frozenset({"guide", "proof"})


def _int(state: Mapping[str, Any], key: str) -> int | None:
    """A whole number the focus keeps, or None (a bool is not one)."""
    value = state.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _press(conn: AsyncConnection[Any], focus: Focus, key: str) -> tuple[str, str] | None:
    """The screen and argument that ask the step's question again, or None when it has no record."""
    if focus.step == AMOUNT_STEP:
        return "amount", key
    if focus.step == REFUND_STEP:
        return "newrefundmonth", key
    if focus.step != FILE_STEP:
        return None
    kind = focus.state.get("kind")
    if kind in _MONTH_KINDS:
        return "filekind", f"{key}_{kind}"
    refund_id = _int(focus.state, "refund_id")
    if kind != "refund" or refund_id is None or await records.get_refund(conn, refund_id) is None:
        return None
    return "refundattach", str(refund_id)


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the month the step is about and give the press that asks for its file or amount again."""
    year, month = _int(focus.state, "year"), _int(focus.state, "month")
    if year is None or month is None or not 1 <= month <= 12:
        return None
    found = await _press(conn, focus, month_key(year, month))
    if found is None:
        return None
    screen, arg = found
    label = month_label(month)
    return WayBack(
        texts["IM-524"].format(step=plain.place, month=label.lower(), year=year),
        plain.back,
        (button(screen, texts["IM-525"].format(month=label)[:BUTTONS_LABEL_MAX_CHARS], arg),),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "impuestos"), _record)
