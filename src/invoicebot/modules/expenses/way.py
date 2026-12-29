"""Where an idle focus of the expenses module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "invtotal": "GA-716",
}
DEFAULT = "GA-715"
WAY_BACK = by_step(PLACES, DEFAULT, "gastos")
