"""Where an idle focus of the partner module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "partner_build_line": "PD-141",
    "partner_markup_line": "PD-142",
    "partner_markup_total": "PD-143",
    "partner_owner_new_name": "PD-144",
    "partner_owner_rename": "PD-145",
    "partner_owner_note": "PD-146",
    "partner_owner_rate": "PD-147",
}
DEFAULT = "PD-136"
WAY_BACK = by_step(PLACES, DEFAULT, "colaborador")
