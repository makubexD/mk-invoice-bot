"""Where an idle focus of the receipts module was and how to pick it up (R-K47, E-D880)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts.approval import REJECT_STEP
from invoicebot.modules.receipts.screens import REASON_STEP, TABLE, document_of

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    REASON_STEP: "RC-047",
    REJECT_STEP: "RC-048",
}
DEFAULT = "RC-046"
#: The press that asks a step's question again: the sender's "¿La pagaste tú?", the admin's card.
_PRESS = {REASON_STEP: "askpaid", REJECT_STEP: "card"}


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the claim's document and give the press that asks again; a gone claim keeps the table."""
    claim_id = number_in(str(focus.state.get("claim", "")))
    if claim_id is None or focus.step not in _PRESS:
        return None
    claim = await claims.peek(conn, claim_id)
    if claim is None:
        return None
    return WayBack(
        texts["RC-050"].format(step=plain.place, documento=document_of(claim)),
        plain.back,
        (TABLE.button(_PRESS[focus.step], texts["RC-051"], claim.id),),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "reembolsos"), _record)
