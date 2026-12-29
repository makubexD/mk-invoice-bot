"""Where an idle focus of the catalog module was and how to pick it up (R-K47)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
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

#: The steps that keep a record in the focus: what the record is, and the card that opens it.
_CUSTOMER = ("customer", "CA-586")
_SUPPLIER = ("supplier", "CA-587")
_PRODUCT = ("product", "CA-588")
#: The kind a customer or supplier card shows in ``catalog_parties``.
_PARTY_KIND = {"customer": "customer", "supplier": "vendor"}
RECORD_STEPS: dict[str, tuple[str, str]] = {
    "cus_card": _CUSTOMER,
    "cus_edit": _CUSTOMER,
    "cus_delete": _CUSTOMER,
    "sup_card": _SUPPLIER,
    "prod_card": _PRODUCT,
    "prod_merge_confirm": _PRODUCT,
    "price_list": _PRODUCT,
    "price_supplier": _PRODUCT,
    "price_fix_pick": _PRODUCT,
}


async def _name_of(conn: AsyncConnection[Any], card: str, record: int) -> str | None:
    """The name of the customer, supplier or product ``record`` is, or None when it is another kind or gone."""
    if card == "product":
        product = await products.get_product(conn, record)
        return None if product is None else product.name
    party = await parties.get_party(conn, record)
    return party.short_name if party is not None and party.kind == _PARTY_KIND[card] else None


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the customer, supplier or product the step is about and give the button that opens its card."""
    known = RECORD_STEPS.get(focus.step)
    record = focus.state.get("record")
    if known is None or not isinstance(record, int) or isinstance(record, bool):
        return None
    card, place = known
    name = await _name_of(conn, card, record)
    if name is None:
        return None
    return WayBack(
        texts[place].format(step=plain.place, name=name),
        plain.back,
        (button(ids.button_id(card, record=record), texts["CA-589"].format(name=name)),),
    )


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "catalogo"), _record)
