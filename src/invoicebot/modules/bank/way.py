"""Where an idle focus of the bank module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "esperando_estados": "BA-521",
    "ban_confirm": "BA-522",
}
DEFAULT = "BA-520"
WAY_BACK = by_step(PLACES, DEFAULT, None)
