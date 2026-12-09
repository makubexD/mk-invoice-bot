"""A stranger's words as a chat may show them (R-I5): one line, no links, no formatting, cut."""

from __future__ import annotations

import re

#: A longer header or text is not scanned past this.
_READ_MAX = 2000
_LINK = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.)\S*", re.IGNORECASE)
#: What WhatsApp or Telegram would format or turn into a link, mention or command.
_ACTIVE = str.maketrans({**dict.fromkeys("*~`_/@", " "), ".": "․"})


def line(text: str, limit: int) -> str:
    """Return ``text`` safe to show on one line, at most ``limit`` characters."""
    unlinked = _LINK.sub(" ", text[:_READ_MAX])
    # Line breaks, controls and direction overrides are not printable; an emoji may count double.
    printable = "".join(c if c.isprintable() and c <= "￿" else " " for c in unlinked)
    shown = " ".join(printable.translate(_ACTIVE).split())
    return shown if len(shown) <= limit else f"{shown[: limit - 1].rstrip()}…"
