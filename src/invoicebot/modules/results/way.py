"""Where an idle focus of the results module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "rate": "RS-531",
}
DEFAULT = "RS-530"
WAY_BACK = by_step(PLACES, DEFAULT, "resultados")
