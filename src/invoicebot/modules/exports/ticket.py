"""Reads the weighbridge ticket's cargo weight (R-E21). Pure.

The ticket's "Peso Neto" is what the container holds. A value too small to be a load, or two that
disagree, is not taken: the person types it.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

#: A load read from a ticket is between these; below them it is a tare or a misread.
READ_MIN_KG = 5_000
#: No container carries more.
MAX_KG = 40_000

_NET = re.compile(
    r"PESO[ \t]*NETO[^0-9\n]{0,30}"
    r"(?P<whole>[0-9]{1,3}(?:[,. ][0-9]{3})+|[0-9]+)(?P<cents>[.,][0-9]{1,2})?(?![0-9])"
    r"[ \t]*(?P<unit>[A-Z]*)"
)
_KILOS = frozenset({"", "KG", "KGS", "KILOS"})


def _kilos(whole: str, cents: str | None) -> Decimal:
    digits = re.sub(r"[,. ]", "", whole)
    return Decimal(f"{digits}.{cents[1:]}" if cents else digits)


def net_weight(text: str) -> Decimal | None:
    """The cargo weight in kg the ticket's text shows, or None when it must be asked."""
    found = {_kilos(m["whole"], m["cents"]) for m in _NET.finditer(text.upper()) if m["unit"] in _KILOS}
    if len(found) != 1:
        return None
    kg = found.pop()
    return kg if READ_MIN_KG <= kg <= MAX_KG else None


def typed_weight(text: str) -> Decimal | None:
    """A weight a person typed, with or without thousand separators and "kg", or None.

    The same floor as a read one: "18.5" is tonnes, not kilos, and is asked again.
    """
    found = re.fullmatch(
        r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,6})(\.[0-9]{1,2})?(?: ?kg)?",
        unicodedata.normalize("NFKC", text).strip().lower(),
    )
    if found is None:
        return None
    kg = Decimal(found[1].replace(",", "") + (found[2] or ""))
    return kg if READ_MIN_KG <= kg <= MAX_KG else None
