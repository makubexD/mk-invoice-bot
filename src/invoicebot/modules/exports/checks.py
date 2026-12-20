"""Compares what a document says with what was noted: ``✓``, ``✗`` or ``?`` (R-E16). Pure."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from invoicebot.modules.exports.unit import DASHES, code

Mark = Literal["✓", "✗", "?"]
#: A document's number as a person may type it.
DOC_NUMBER = re.compile(r"[A-Z0-9][A-Z0-9 -]{2,19}")

#: A series holds a digit, so a four-letter word before a number ("guia 345") is no series.
_SERIE_NUMBER = re.compile(r"((?=[A-Z]{0,3}[0-9])[A-Z0-9]{4})(?: ?- ?| )([0-9]{1,8})")


def doc_number(text: str) -> str | None:
    """A typed document number as ``SERIE-NUMBER`` (``f001 - 12`` is ``F001-12``), or None when it is not one.

    One spelling, so the same document typed and read is one document (R-E24, R-E25).
    """
    spaced = " ".join(unicodedata.normalize("NFKC", text).translate(DASHES).upper().split())
    spaced = spaced.rstrip(" .")  # a sentence's full stop is no part of the number
    if DOC_NUMBER.fullmatch(spaced) is None or not any(ch.isdigit() for ch in spaced):
        return None
    found = _SERIE_NUMBER.fullmatch(spaced)
    if found:
        return f"{found[1]}-{found[2]}"
    return None if " " in spaced else spaced  # words around a number are not the number


_PLATE = r"(?=[0-9]{0,2}[A-Z])[A-Z0-9]{3}-[0-9]{3}"
#: What another value of the same fact looks like in a document, by unit column.
_SHAPES = {
    "container": r"[A-Z]{3}[UJZ][ -]?[0-9]{6}[ -]?[0-9]",
    "dam": r"[0-9]{3}[ -]?20[0-9]{2}[ -]?[0-9]{2}[ -]?[0-9]{6}",
    "plate_tractor": _PLATE,
    "plate_trailer": _PLATE,
    "driver_licence": r"[A-Z]-?[0-9]{8}",
}
#: A seal this long with letters and digits has a shape of its own.
_SEAL_SHAPE_MIN = 5
#: What a seal label introduces: "Precinto aduanero N° 123456 / 654321", "Seal No: 123456".
_SEAL_WORDS = (
    r"\(S\)|DE|DEL|ADUANA|ADUANAS|ADUANERO|L[IÍ]NEA|NAVIERA|ADICIONAL|SEGURIDAD|SUNAT|CONTENEDOR|Y"
    r"|N\.?[°O]|N[UÚ]MERO|NRO|NOS|NR|NUMBER"
)
_SEAL_VALUE = r"[A-Z0-9]+(?:-[A-Z0-9]+)*"
_SEAL_LABELLED = re.compile(
    r"(?<![A-Z])(?:PRECINTOS?|SEALS?)(?![A-Z])"
    rf"(?:[ \t]*(?:(?:{_SEAL_WORDS})(?![A-Z])\.?|[1-3](?=[ \t]*[:.])))*"
    r"[ \t]*(?:[:.#][ \t]*)?(?:\n[ \t]*)*"  # no two runs of blanks side by side: they backtrack
    rf"({_SEAL_VALUE}(?:[ \t]*(?:[/,-]|Y(?![A-Z0-9]))[ \t]*{_SEAL_VALUE}){{0,3}})"
)

_GUIDE = re.compile(r"(?<![A-Z0-9])(EG[0-9]{2}|T[0-9]{3}) ?- ?(?:N[°º] ?)?([0-9]{1,8})(?![0-9])")


@dataclass(frozen=True, slots=True)
class Check:
    """One noted value against a document; ``found`` is the other value when ``mark`` is ``✗``."""

    field: str
    expected: str
    mark: Mark
    found: str | None = None


def _whole(pattern: str) -> str:
    return f"(?<![A-Z0-9])(?:{pattern})(?![A-Z0-9])"


def _own_shape(value: str) -> bool:
    """Whether a value of letters and digits is long enough to be told apart anywhere."""
    mixed = any(c.isalpha() for c in value) and any(c.isdigit() for c in value)
    return mixed and len(value) >= _SEAL_SHAPE_MIN


def _shape(field: str, value: str) -> str | None:
    if field in _SHAPES:
        return _SHAPES[field]
    seal = field.startswith("seal_") and any(c.isdigit() for c in value)
    if not seal and not _own_shape(value):
        return None
    runs = re.findall(r"[A-Z]+|[0-9]+", value)
    return "".join(f"[A-Z]{{{len(r)}}}" if r.isalpha() else f"[0-9]{{{len(r)}}}" for r in runs)


def _searched(field: str, value: str, upper: str) -> str:
    """Where another value of ``field`` may be: anywhere when it has a shape of its own.

    A seal of digits only, or a very short one, looks like a date or a quantity, so it counts only
    after a seal label.
    """
    if not field.startswith("seal_") or _own_shape(value):
        return upper
    plain = unicodedata.normalize("NFKC", upper).upper().replace("\r", "")
    return " | ".join(found[1] for found in _SEAL_LABELLED.finditer(plain))


def compare(text: str, expected: Mapping[str, str]) -> list[Check]:
    """Check each noted value, by unit column, against ``text``; spaces and hyphens do not count.

    A value noted for another column is never taken as the different one: the two plates of a guide.
    """
    upper = text.upper()
    noted = {code(value) for value in expected.values()}
    checked = []
    for field, value in expected.items():
        wanted = code(value)
        if wanted and re.search(_whole("[ -]?".join(map(re.escape, wanted))), upper):
            checked.append(Check(field, value, "✓"))
            continue
        shape = _shape(field, wanted)
        area = "" if shape is None else _searched(field, wanted, upper)
        seen = () if shape is None else (m[0] for m in re.finditer(_whole(shape), area))
        other = next((found for found in seen if code(found) not in noted), None)
        checked.append(Check(field, value, "?" if other is None else "✗", other))
    return checked


def guide_number(text: str) -> str | None:
    """The number of a "guía de remisión" in ``text``, as ``EG07-00000012``, or None."""
    found = _GUIDE.search(text.upper())
    return f"{found[1]}-{int(found[2]):08}" if found else None
