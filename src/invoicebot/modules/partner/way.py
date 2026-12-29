"""Where an idle focus of the partner module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "partner_build_line": "PD-141",
    "partner_markup_line": "PD-142",
    "partner_markup_total": "PD-143",
}
DEFAULT = "PD-136"
WAY_BACK = by_step(PLACES, DEFAULT, "colaborador")
