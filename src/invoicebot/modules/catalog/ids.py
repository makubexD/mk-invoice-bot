"""The catalog's button ids: ``cat_<screen>[_<action>][_<id>]``."""

from __future__ import annotations

import re
from typing import Final

PREFIX: Final = "cat_"
#: The screen an unknown press or focus step opens.
HOME: Final = "home"
#: The Menú command that opens the home (R-C1).
COMMAND: Final = "catalogo"
#: The area the module belongs to; it also heads its screens (R-C1).
AREA: Final = "catalogo"
#: Admin's menu, the home's "Volver". A literal: the catalog may not import admin, and admin
#: answers any unknown ``ad_`` id with its menu.
ADMIN_MENU: Final = "ad_menu"
#: Telegram's callback_data cap, the tightest of the channels'.
MAX_BYTES: Final = 64

# No underscore: it separates the parts, and the first one ends the screen's name.
_WORD = re.compile(r"[a-z0-9]+")


def button_id(screen: str, action: str | None = None, record: int | None = None) -> str:
    """Return the id of a button that opens ``screen``, with an action and a record id if given.

    Raises:
        ValueError: a part is not a lowercase word, or the id is over Telegram's cap.
    """
    words = [screen] if action is None else [screen, action]
    if not all(_WORD.fullmatch(word) for word in words):
        raise ValueError(f"button id parts must be lowercase words: {words}")
    parts = words if record is None else [*words, str(record)]
    built = PREFIX + "_".join(parts)
    if len(built.encode()) > MAX_BYTES:
        raise ValueError(f"button id over {MAX_BYTES} bytes: {built}")
    return built


#: How other modules open the catalog (admin's "Catálogo" row).
OPEN: Final = button_id("open")
HOME_BUTTON: Final = button_id(HOME)
#: The two choices under "No tengo …" (CA-013); both read the typed text from the focus draft.
CREATE_PRODUCT: Final = button_id("create")
SEARCH_SIMILAR: Final = button_id("similar")


def parse(pressed: str) -> tuple[str, str]:
    """Split a pressed id into its screen and the rest (``<action>_<id>``, either part or empty)."""
    screen, _, arg = pressed.removeprefix(PREFIX).partition("_")
    return screen, arg
