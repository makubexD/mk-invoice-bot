"""Reads the number a button id carries; one home for the bound (a database id never has more digits)."""

from __future__ import annotations

from typing import Final

_ID_DIGITS: Final = 18  # a bigger number is no database id: it would overflow a bigint column


def number_in(text: str) -> int | None:
    """The whole number ``text`` holds, or None when it is not ASCII digits or has more than 18.

    A button id comes from the channel, so a stale or forged one answers as stale, never as a database error.
    """
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= _ID_DIGITS else None
