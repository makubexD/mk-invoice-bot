"""Where an idle focus of the exports module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "file": "EM-621",
}
DEFAULT = "EM-620"
WAY_BACK = by_step(PLACES, DEFAULT, "embarques")
