"""Where an idle focus of the purchases module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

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
WAY_BACK = by_step(PLACES, DEFAULT, "compras")
