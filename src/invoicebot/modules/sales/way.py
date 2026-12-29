"""Where an idle focus of the sales module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "attach": "VE-547",
}
DEFAULT = "VE-546"
WAY_BACK = by_step(PLACES, DEFAULT, "ventas")
