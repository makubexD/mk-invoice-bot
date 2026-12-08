"""Reads the products and quantities a person types, one per line (R-Q25).

``sales`` and ``purchases`` both read them, and neither imports the other (R-Q20).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

#: The most lines one record takes: the rows the proforma template has (R-Q25).
LINE_ROWS: Final = 30
#: A longer line is not a product and its quantity.
LINE_MAX: Final = 200

_QUANTITY_FIRST: Final = re.compile(r"([0-9][0-9.,]*)\s+(\S.*)")
_QUANTITY_LAST: Final = re.compile(r"(.*\S)\s+[x×]\s*([0-9][0-9.,]*)", re.IGNORECASE)
_GROUPED: Final = re.compile(r"[1-9][0-9]{0,2}(,[0-9]{3})+(\.[0-9]*)?")
# At most 4 decimals, as the quantity column holds it.
_NUMBER: Final = re.compile(r"[0-9]{1,8}(\.[0-9]{1,4})?")


@dataclass(frozen=True)
class TypedLine:
    """One product as typed, with its quantity."""

    quantity: Decimal
    product: str


@dataclass(frozen=True)
class TypedLines:
    """What a message held; ``over`` counts the lines past the cap, which are not read."""

    lines: tuple[TypedLine, ...]
    unread: tuple[str, ...]
    over: int = 0


def parse(text: str) -> TypedLines:
    """Read each non-empty line as ``<quantity> <product>`` or ``<product> x <quantity>``.

    A line that starts with a number takes it as the quantity, so "200 caja x 12" is 200 of
    "caja x 12". The comma only groups thousands.
    """
    written = [line.strip() for line in text.splitlines() if line.strip()]
    lines: list[TypedLine] = []
    unread: list[str] = []
    for line in written[:LINE_ROWS]:
        typed = _read(line) if len(line) <= LINE_MAX else None
        if typed is None:
            unread.append(line[:LINE_MAX])
        else:
            lines.append(typed)
    return TypedLines(tuple(lines), tuple(unread), max(len(written) - LINE_ROWS, 0))


def _read(line: str) -> TypedLine | None:
    if first := _QUANTITY_FIRST.fullmatch(line):
        written, product = first.groups()
    elif last := _QUANTITY_LAST.fullmatch(line):
        product, written = last.groups()
    else:
        return None
    if not (quantity := number(written)):
        return None
    return TypedLine(quantity, product)


def number(text: str) -> Decimal | None:
    """The number typed, or None when it is not one: below 10^8, at most 4 decimals."""
    if _GROUPED.fullmatch(text):
        text = text.replace(",", "")
    return Decimal(text) if _NUMBER.fullmatch(text) else None
