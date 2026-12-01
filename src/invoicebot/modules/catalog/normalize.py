"""The description normaliser: a product description becomes a merge key and its parts (R-C13).

The words it knows (unit aliases, pack words, filler) come from a YAML dictionary.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Final

import yaml

_DECIMAL_COMMA: Final = re.compile(r"(?<=[0-9]),(?=[0-9])")
_APOSTROPHES: Final = re.compile("['‘’]")
_LOOSE_POINT: Final = re.compile(r"(?<![0-9])\.|\.(?![0-9])")
_OTHER_CHARACTER: Final = re.compile(r"[^A-Z0-9.]")
_DIGIT_LETTER_EDGE: Final = re.compile(r"(?<=[0-9])(?=[A-Z])|(?<=[A-Z])(?=[0-9])")
_QUANTITY: Final = re.compile(r"[0-9]+(\.[0-9]+)?")
_INTEGER: Final = re.compile(r"[0-9]+")
_PACK_MARK: Final = "X"
_LITRES_BELOW: Final = Decimal(20)


@dataclass(frozen=True)
class Dictionary:
    """The normaliser's words; ``units`` maps each unit alias to its unit."""

    units: Mapping[str, str]
    pack_words: frozenset[str]
    filler: frozenset[str]


@dataclass(frozen=True)
class MergeKey:
    """A normalised description: the merge ``key`` and the parts it is built from."""

    key: str
    tokens: tuple[str, ...]
    size: str | None
    pack: int | None


def load_dictionary(path: Path | None) -> Dictionary:
    """Read the dictionary at ``path``, or the one that ships with the module.

    Raises:
        ValueError: a key is missing or does not hold a list; the message names the file.
    """
    source = path or resources.files("invoicebot.modules.catalog").joinpath("dictionary.yaml")
    document = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("units"), dict):
        raise ValueError(f"{source}: 'units' must map each unit to a list of its aliases")
    units = {
        alias: str(unit)
        for unit, aliases in document["units"].items()
        for alias in _words(aliases, "units", str(source))
    }
    return Dictionary(
        units=units,
        pack_words=frozenset(_words(document.get("pack_words"), "pack_words", str(source))),
        filler=frozenset(_words(document.get("filler"), "filler", str(source))),
    )


def _words(value: object, name: str, source: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{source}: '{name}' must be a list")
    return [str(word) for word in value]


def fold(text: str) -> str:
    """Return ``text`` without accents and case.

    Search does not use it: it folds both sides in SQL, with ``catalog_fold``.
    """
    return _strip_marks(text).casefold()


def _strip_marks(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def normalize(raw: str, dictionary: Dictionary) -> MergeKey:
    """Return the merge key of the description ``raw`` (R-C13)."""
    words = _clean(raw).split()
    brand: set[str] = set()
    size: str | None = None
    pack: int | None = None
    position = 0
    while position < len(words):
        if size is None and (found_size := _size_at(words, position, dictionary)):
            size = found_size
            position += 2
        elif pack is None and (found_pack := _pack_at(words, position, dictionary)) is not None:
            pack = found_pack
            position += 2
        else:
            word = words[position]
            if word not in dictionary.pack_words and word not in dictionary.filler:
                brand.add(word)
            position += 1
    tokens = tuple(sorted(brand))
    pack_part = None if pack is None else f"{_PACK_MARK}{pack}"
    key = " ".join(part for part in (*tokens, size, pack_part) if part)
    return MergeKey(key=key, tokens=tokens, size=size, pack=pack)


def _clean(raw: str) -> str:
    """Upper-case ``raw`` and leave only words and numbers; the order of the steps matters."""
    text = _strip_marks(raw).upper()
    text = _DECIMAL_COMMA.sub(".", text)
    text = _APOSTROPHES.sub("", text)
    text = _LOOSE_POINT.sub(" ", text)
    text = _OTHER_CHARACTER.sub(" ", text)
    return _DIGIT_LETTER_EDGE.sub(" ", text)


def _size_at(words: list[str], position: int, dictionary: Dictionary) -> str | None:
    """Return the size written at ``position`` (a quantity and a unit alias), if there is one."""
    pair = words[position : position + 2]
    if len(pair) < 2 or not _QUANTITY.fullmatch(pair[0]) or pair[1] not in dictionary.units:
        return None
    quantity, unit = pair[0], dictionary.units[pair[1]]
    if unit == "ML" and Decimal(quantity) < _LITRES_BELOW:
        unit = "L"
    if "." in quantity:
        quantity = quantity.rstrip("0").rstrip(".")
    return f"{quantity} {unit}"


def _pack_at(words: list[str], position: int, dictionary: Dictionary) -> int | None:
    """Return the pack written at ``position`` (``X`` and an integer with no unit), if any."""
    group = words[position : position + 3]
    if len(group) < 2 or group[0] != _PACK_MARK or not _INTEGER.fullmatch(group[1]):
        return None
    if len(group) == 3 and group[2] in dictionary.units:
        return None
    return int(group[1])
