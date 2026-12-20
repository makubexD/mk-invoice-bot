"""A stranger's words as a chat may show them (R-I5): one line, no links, no formatting, cut."""

from __future__ import annotations

import re

#: A longer header or text is not scanned past this.
_READ_MAX = 2000
_LINK = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.)\S*", re.IGNORECASE)
#: What WhatsApp or Telegram would format or turn into a link, mention or command.
#: A slash or a dot becomes a look-alike, so "S/ 10" and "a.pdf" still read; the other dots link too.
_ACTIVE = str.maketrans({**dict.fromkeys("*~`_@", " "), "/": "∕", **dict.fromkeys(".。．｡", "․")})
#: An address keeps its ``_`` and ``@``, and its dots as look-alikes; it is matched raw, only shown changed.
_ADDRESS = str.maketrans({**dict.fromkeys("*~`#$&'{|}^", " "), "/": "∕", **dict.fromkeys(".。．｡", "․")})
_ADDRESS_MAX = 64
#: The longest address mail accepts: a screen that shows where mail goes cuts nothing.
ADDRESS_WHOLE = 254
#: A domain (``evil.com``, ``a.pe/x``) with no scheme, which a client may link all the same.
_DOMAIN = re.compile(
    r"\w[\w-]*(?:[.。．｡][\w-]+)*[.。．｡](?:com|net|org|edu|gov|info|biz|app|dev|xyz|top|site|online|shop|link|me|tv|"
    r"io|co|pe|us|es|mx|ar|br|cl|cn|ru|uk|de|fr|ly|cc|ws|to)(?![\w-])",
    re.IGNORECASE,
)


def line(text: str, limit: int, *, strip_links: bool = True) -> str:
    """Return ``text`` safe to show on one line, at most ``limit`` characters.

    A file name keeps its link-like text (``strip_links=False``): the look-alike dots and slashes already
    make it unclickable, and stripping would leave an attachment called ``www.x.com_F001-1.pdf`` nameless.
    """
    unlinked = _LINK.sub(" ", text[:_READ_MAX]) if strip_links else text[:_READ_MAX]
    # Line breaks, controls and direction overrides are not printable; an emoji may count double.
    printable = "".join(c if c.isprintable() and c <= "￿" else " " for c in unlinked)
    return _cut(" ".join(printable.translate(_ACTIVE).split()), limit)


def file_name(text: str, limit: int) -> str:
    """Like ``line``, but a long name is cut in the middle, so its type still shows."""
    # A comma would read as the separator of the stored list of names (screens_link._pdf_name).
    whole = line(text, _READ_MAX, strip_links=False).replace(",", "‚")
    tail = 8
    return whole if len(whole) <= limit else f"{whole[: limit - tail - 1].rstrip()}…{whole[-tail:]}"


def has_link(text: str) -> bool:
    """Whether ``text`` holds a web address, a domain or a mail address a chat may turn into a link."""
    head = text[:_READ_MAX]
    return bool(_LINK.search(head) or _DOMAIN.search(head) or "@" in head)


def address(text: str, limit: int = _ADDRESS_MAX) -> str:
    """Return a mail address as a chat may show it, at most ``limit`` characters, keeping its end.

    A long one loses its local part first, so the domain that says who sent it stays.
    """
    shown = text.translate(_ADDRESS)
    local, at, domain = shown.rpartition("@")
    if len(shown) <= limit or not at:
        return _cut(shown, limit)
    kept = limit - len(domain) - 2
    return f"{local[:kept]}…@{domain}" if kept > 0 else f"…{shown[1 - limit :]}"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"
