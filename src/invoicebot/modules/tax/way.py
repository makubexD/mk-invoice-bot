"""Where an idle focus of the tax module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "tax_file": "IM-521",
    "tax_amount": "IM-522",
    "tax_refund": "IM-523",
}
DEFAULT = "IM-520"
WAY_BACK = by_step(PLACES, DEFAULT, "impuestos")
