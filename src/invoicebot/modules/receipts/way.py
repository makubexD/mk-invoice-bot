"""Where an idle focus of the receipts module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "reason": "RC-047",
    "reject": "RC-048",
}
DEFAULT = "RC-046"
WAY_BACK = by_step(PLACES, DEFAULT, "reembolsos")
