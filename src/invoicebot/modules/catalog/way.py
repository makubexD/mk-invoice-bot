"""Where an idle focus of the catalog module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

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
WAY_BACK = by_step(PLACES, DEFAULT, "catalogo")
