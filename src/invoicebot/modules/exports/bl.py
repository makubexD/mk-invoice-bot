"""Compares a bill of lading draft with the operation: ``✓``, ``✗`` or ``?`` (R-E27). Pure.

A fact is ``✗`` only when the draft states another value where this one belongs; else it is ``?``.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from invoicebot.kernel.amounts import plain
from invoicebot.modules.exports import checks

# Numbers as a draft prints them: 1,500.25 (English), 1.500,25 or 1.500 (Spanish dot thousands: a dot and
# shortcut: a decimal comma with no thousands dot (24500,000 or 12,5) is still unread, and an English "2.500 KG"
# reads as 2500; a draft printing sub-ton kilos with three decimals would need a real sample to tell them apart.
# exactly three digits after a 1-3 digit head with no leading zero), and plain 12.5 or 1.5 (dot decimals).
_NUMBER = (
    r"(?<![A-Z0-9.,])(?:[1-9][0-9]{0,2}(?:\.[0-9]{3})+(?:,[0-9]+)?"
    r"|[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?)(?![0-9])"
)
_DOT_THOUSANDS = re.compile(r"[1-9][0-9]{0,2}(?:\.[0-9]{3})+(?:,[0-9]+)?")
_CASES = re.compile(rf"({_NUMBER}) ?(?:CASES?|BOXES|BOX|CARTONS?|CTNS|CAJAS?)\b")
_PALLETS = re.compile(rf"({_NUMBER}) ?(?:PALLETS?|PALETS?|PALETAS?|PLTS?)\b")
_KILOS = re.compile(rf"({_NUMBER}) ?(?:KGS?|KGM|KILOS?)\b")
_GROSS = re.compile(rf"(?:GROSS WEIGHT|CARGO WEIGHT|PESO BRUTO)[^0-9\n]{{0,20}}({_NUMBER})")
_TARE = re.compile(rf"\b(?:TARE|TARA)\b[^0-9\n]{{0,20}}({_NUMBER})")
#: Words before a weight that make it something other than the cargo's.
_NOT_CARGO = re.compile(r"\b(?:TARE|TARA|NET|NETO|VGM)\b")
#: Weights closer than this are the same: a draft may round the kilos.
_ROUNDING_KG = Decimal(1)
_DIGITS = frozenset("0123456789")
#: How many rows above or below its description a line's cases may be written.
_NEAR_ROWS = 2


@dataclass(frozen=True, slots=True)
class Line:
    """One line of the agreed proforma as the draft should repeat it."""

    text: str
    cases: Decimal


@dataclass(frozen=True, slots=True)
class Wanted:
    """What the draft must say; a fact that was never noted is not checked.

    ``codes`` are the container and the seals by unit column.
    """

    consignee: str
    loading_port: str
    destination_port: str | None
    codes: dict[str, str]
    lines: tuple[Line, ...]
    pallets: int | None
    weight_kg: Decimal | None
    tare_kg: Decimal | None


def _words(text: str) -> str:
    """``text`` as upper case words with no accents or dots, padded to search for whole words."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return f" {' '.join(re.findall(r'[A-Z0-9]+', bare.upper().replace('.', '')))} "


def _number(text: str) -> Decimal:
    if _DOT_THOUSANDS.fullmatch(text):
        return Decimal(text.replace(".", "").replace(",", "."))
    return Decimal(text.replace(",", ""))


def _counts(pattern: re.Pattern[str], text: str) -> list[Decimal]:
    return [_number(found) for found in pattern.findall(text)]


def _check(field: str, wanted: Decimal, same: bool, other: Decimal | None) -> checks.Check:
    if same:
        return checks.Check(field, plain(wanted), "✓")
    found = None if other is None else plain(other)
    return checks.Check(field, plain(wanted), "?" if other is None else "✗", found)


def _named(wanted: Wanted, text: str) -> Iterator[checks.Check]:
    """A name or a port has no shape of its own, so it is never ``✗``."""
    words = _words(text)
    for field in ("consignee", "loading_port", "destination_port"):
        value = getattr(wanted, field)
        if value:
            yield checks.Check(field, value, "✓" if _words(value) in words else "?")


def _pallets(pallets: int, rows: Sequence[str]) -> checks.Check:
    found = _counts(_PALLETS, "\n".join(rows))
    wanted = Decimal(pallets)
    return _check("pallets", wanted, wanted in found, next(iter(found), None))


def _cases(total: Decimal, rows: Sequence[str]) -> checks.Check:
    """The total is wrong when a "total" row, or the only count there is, says otherwise."""
    found = _counts(_CASES, "\n".join(rows))
    stated = _counts(_CASES, "\n".join(row for row in rows if "TOTAL" in row))
    other = next(iter(stated or (found if len(found) == 1 else [])), None)
    return _check("cases", total, total in found, other)


def _described(lines: Sequence[Line], rows: Sequence[str]) -> list[set[int]]:
    """The rows each line's description is on, allowing it to wrap onto the next row.

    A row that also holds a longer description of another line belongs to that one.
    """
    names = [set(_words(line.text).split()) for line in lines]
    words = [set(_words(row).split()) for row in rows]
    held = []
    for name in names:
        alone = {i for i, row in enumerate(words) if name and name <= row}
        wrapped = {i for i in range(len(words) - 1) if name and name <= words[i] | words[i + 1]}
        held.append(alone or wrapped)
    return [
        {
            i
            for i in at
            if not any(other > name and i in theirs for other, theirs in zip(names, held, strict=True))
        }
        for name, at in zip(names, held, strict=True)
    ]


def _line(field: str, cases: Decimal, at: set[int], rows: Sequence[str]) -> checks.Check:
    """The counts nearest to the description decide."""
    for distance in range(_NEAR_ROWS + 1):
        near = {i + step for i in at for step in (-distance, distance)}
        found = [n for i in sorted(near) if 0 <= i < len(rows) for n in _counts(_CASES, rows[i])]
        if found:
            return _check(field, cases, cases in found, found[0])
    return _check(field, cases, False, None)


def _cargo_weights(rows: Sequence[str]) -> list[Decimal]:
    found = []
    for row in rows:
        digits = [at for at, char in enumerate(row) if char in _DIGITS]  # a row is cut once, not per weight
        for match in _KILOS.finditer(row):
            before = bisect_left(digits, match.start())
            label = row[(digits[before - 1] + 1 if before else 0) : match.start()]
            if not _NOT_CARGO.search(label):
                found.append(_number(match[1]))
        found += _counts(_GROSS, row)
    return found


def _weights(wanted: Wanted, rows: Sequence[str]) -> Iterator[checks.Check]:
    def same(read: Decimal, expected: Decimal) -> bool:
        return abs(read - expected) < _ROUNDING_KG

    if (weight := wanted.weight_kg) is not None:
        found = _cargo_weights(rows)
        # The largest is the one to show: the others may be a single line's.
        ok = any(same(read, weight) for read in found)
        yield _check("weight", weight, ok, max(found, default=None))
    if (tare := wanted.tare_kg) is not None:
        labelled = _counts(_TARE, "\n".join(rows))
        ok = any(same(read, tare) for read in labelled or _counts(_KILOS, "\n".join(rows)))
        yield _check("tare", tare, ok, next(iter(labelled), None))


def draft_arg(operation_id: int, held: Mapping[str, Any]) -> str:
    """The argument of every button about the compared draft, for as long as it says the same.

    A new file or a changed seal gives another one, so an older button approves nothing (R-E29).
    """
    return f"{operation_id}_{held['file']}_{held.get('reseals', 0)}"


def compare(text: str, wanted: Wanted) -> list[checks.Check]:
    """Check the draft's ``text``; the proforma's lines are ``line_1``, ``line_2`` and so on."""
    text = unicodedata.normalize("NFKC", text)  # full-width digits and letters become the ASCII ones
    rows = text.upper().splitlines()
    found = [*_named(wanted, text), *checks.compare(text, wanted.codes)]
    if wanted.pallets is not None:
        found.append(_pallets(wanted.pallets, rows))
    found.append(_cases(sum((line.cases for line in wanted.lines), Decimal(0)), rows))
    places = _described(wanted.lines, rows)
    for position, (line, at) in enumerate(zip(wanted.lines, places, strict=True), start=1):
        found.append(_line(f"line_{position}", line.cases, at, rows))
    return [*found, *_weights(wanted, rows)]
