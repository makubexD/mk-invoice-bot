"""Where an idle focus of the exports module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.exports import records
from invoicebot.modules.exports.screens import button

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "file": "EM-621",
}
DEFAULT = "EM-620"


def _operation_id(state: Mapping[str, Any]) -> int | None:
    """The shipment a step keeps: ``operation``, or the first number of the send steps' ``arg``."""
    kept = state.get("operation") or str(state.get("arg", "")).partition("_")[0]
    return number_in(str(kept))


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the shipment the step is about and give the button that opens its card (E-D879)."""
    operation_id = _operation_id(focus.state)
    operation = None if operation_id is None else await records.get_operation(conn, operation_id)
    if operation is None:
        return None
    return WayBack(
        texts["EM-622"].format(step=plain.place, number=operation.number),
        plain.back,
        (
            button(
                "open",
                texts["EM-623"].format(number=operation.number)[:BUTTONS_LABEL_MAX_CHARS],
                operation.id,
            ),
        ),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "embarques"), _record)
