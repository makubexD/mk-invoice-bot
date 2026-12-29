"""Where an idle focus of the catalog module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.catalog import ids, parties, products
from invoicebot.modules.catalog.view import button

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "cus_edit": "CA-580",
    "cus_delete": "CA-581",
    "prod_merge_confirm": "CA-582",
    "price_list": "CA-583",
    "price_supplier": "CA-584",
    "price_fix_pick": "CA-585",
}
DEFAULT = "CA-579"

#: The card each step that keeps a record opens: ``customer``, ``supplier`` or ``product``.
RECORD_STEPS: dict[str, str] = {
    "cus_card": "customer",
    "cus_edit": "customer",
    "cus_delete": "customer",
    "sup_card": "supplier",
    "prod_card": "product",
    "prod_merge_confirm": "product",
    "price_list": "product",
    "price_supplier": "product",
    "price_fix_pick": "product",
}


async def _name_of(conn: AsyncConnection[Any], card: str, record: int) -> str | None:
    """The name of the customer, supplier or product ``record`` is; None when gone or of another kind."""
    if card == "product":
        product = await products.live_product(conn, record)  # the card follows merges (R-C16)
        return None if product is None else product.name
    party = await parties.get_party(conn, record)
    return party.short_name if party is not None and party.kind == card else None


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the customer, supplier or product the step is about and give the button that opens its card."""
    card = RECORD_STEPS.get(focus.step)
    record = focus.state.get("record")
    if card is None or not isinstance(record, int) or isinstance(record, bool):
        return None
    name = await _name_of(conn, card, record)
    if name is None:
        return None
    return WayBack(
        texts["CA-586"].format(step=plain.place, name=name),
        plain.back,
        (button(ids.button_id(card, record=record), texts["CA-587"].format(name=name)),),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "catalogo"), _record)
