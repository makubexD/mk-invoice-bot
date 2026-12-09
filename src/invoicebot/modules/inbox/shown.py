"""A stranger's words as a chat may show them (R-I5): one line, no links, no formatting, cut."""

from __future__ import annotations

import re

#: A longer header or text is not scanned past this.
_READ_MAX = 2000
_LINK = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.)\S*", re.IGNORECASE)
#: What WhatsApp or Telegram would format or turn into a link, mention or command.
#: A slash or a dot becomes a look-alike, so "S/ 10" and "a.pdf" still read; the other dots link too.
_ACTIVE = str.maketrans({**dict.fromkeys("*~`_@", " "), "/": "∕", **dict.fromkeys(".。．｡", "․")})
#: An address keeps its ``_``, ``@`` and dots; it is matched raw and only shown changed.
_ADDRESS = str.maketrans({**dict.fromkeys("*~`", " "), "/": "∕"})
_ADDRESS_MAX = 64


def line(text: str, limit: int) -> str:
    """Return ``text`` safe to show on one line, at most ``limit`` characters."""
    unlinked = _LINK.sub(" ", text[:_READ_MAX])
    # Line breaks, controls and direction overrides are not printable; an emoji may count double.
    printable = "".join(c if c.isprintable() and c <= "￿" else " " for c in unlinked)
    return _cut(" ".join(printable.translate(_ACTIVE).split()), limit)


def file_name(text: str, limit: int) -> str:
    """Like ``line``, but a long name is cut in the middle, so its type still shows."""
    whole = line(text, _READ_MAX)
    tail = 8
    return whole if len(whole) <= limit else f"{whole[: limit - tail - 1].rstrip()}…{whole[-tail:]}"


def address(text: str) -> str:
    """Return a mail address as a chat may show it."""
    return _cut(text.translate(_ADDRESS), _ADDRESS_MAX)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"
