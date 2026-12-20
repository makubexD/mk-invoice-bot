"""Reads the ``Label: value`` lines of the unit data (R-E13). Pure; the text is untrusted.

The labels are the parser's vocabulary, so they are not editable texts: what the bot shows can be pasted back.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from decimal import Decimal

from invoicebot.kernel.shown import has_link
from invoicebot.ruc import is_valid_ruc

type Value = str | Decimal | None

#: Each fact in the order it is shown: its label, then the other labels it is read by. ``mtc`` and the two
#: ``tuc_`` are not unit columns: they are only remembered (R-E14).
_FIELDS: Mapping[str, tuple[str, ...]] = {
    "dam": ("DAM", "dua", "nro dam"),
    "container": ("Contenedor", "container", "nro contenedor", "cntr"),
    "tare_kg": ("Tara", "tara kg", "peso tara"),
    "carrier_name": ("Transportista", "transporte", "empresa de transporte"),
    "carrier_ruc": ("RUC transportista", "ruc del transportista", "ruc transporte"),
    "mtc": ("MTC", "registro mtc"),
    "driver_name": ("Conductor", "chofer", "nombre conductor"),
    "driver_dni": ("DNI", "dni conductor", "dni chofer"),
    "driver_licence": ("Licencia", "brevete", "licencia de conducir"),
    "plate_tractor": ("Placa", "placa tracto", "tracto", "placas", "tractor", "placa tractor"),
    "tuc_tractor": ("TUC", "tuc tracto"),
    "plate_trailer": ("Carreta", "placa carreta", "semirremolque", "remolque", "placa remolque"),
    "tuc_trailer": ("TUC carreta", "tuc semirremolque"),
    "seal_customs": ("Precinto aduana", "precinto de aduana", "precinto aduanas", "precinto aduanero"),
    "seal_line": ("Precinto línea", "precinto de linea", "precinto", "precinto naviera", "precinto naviero"),
    "seal_extra": ("Precinto adicional", "otro precinto"),
    "terminal_name": ("Terminal", "terminal portuario", "deposito"),
    "terminal_ruc": ("RUC terminal", "ruc del terminal"),
    "terminal_address": ("Dirección terminal", "direccion del terminal", "direccion"),
}
#: The facts that are remembered and never saved on the unit.
EXTRAS = ("mtc", "tuc_tractor", "tuc_trailer")

_LINES_MAX = 60
_TEXT_MAX = 60
_ADDRESS_MAX = 120

_CONTAINER = re.compile(r"[A-Z]{3}[UJZ][0-9]{7}")
# a letter in the first three, as the guide check wants (checks._PLATE)
_PLATE = re.compile(r"((?=[0-9]{0,2}[A-Z])[A-Z0-9]{3})-?([0-9]{3})")
# shortcut: customs office, year, regime and number; the spec gives no sample of a DAM.
_DAM = re.compile(r"([0-9]{3})[- ]?(20[0-9]{2})[- ]?([0-9]{2})[- ]?([0-9]{1,6})")
#: ``3.800`` is 3800 kg to a Peruvian, 3.8 to another: it is not read, it is asked.
_KG = re.compile(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,5})(\.[0-9]{1,2})?(?: ?kgs?)?", re.IGNORECASE)


#: The "N°", "Nº" or "No." a label may start with; the mark is not part of the name.
_NUMBER_MARK = re.compile(r"^n(?:o|ro)?(?:\.\s*|\s+)(?=\S)", re.IGNORECASE)


#: Words that carry no name in a label: "Contenedor N°", "Número de contenedor", "Placa del tracto".
_LABEL_FILLER = frozenset({"n", "no", "nro", "num", "numero", "#", "de", "del", "la"})


def _words(label: str) -> str:
    """``label`` as it is compared: no accents, capitals, dots, bullets or bold marks."""
    marked = label.replace("°", " ").replace("º", " ")  # "N° Contenedor", "Nº DAM"
    plain = unicodedata.normalize("NFKD", marked).encode("ascii", "ignore").decode()
    unmarked = _NUMBER_MARK.sub("", " ".join(plain.casefold().split()))
    words = unmarked.replace(".", "").strip(" \t*_-•").split()
    return " ".join(word for word in words if word not in _LABEL_FILLER)


_BY_LABEL = {_words(label): name for name, labels in _FIELDS.items() for label in labels}


_BLANK_MARKS = " \t-–—"  # what line() shows for a missing fact, pasted back


def label(name: str) -> str:
    """The label a fact is shown with."""
    return _FIELDS[name][0]


def line(name: str, value: object) -> str:
    """The fact as shown: its label and value, "—" when there is none."""
    if isinstance(value, Decimal):
        value = f"{value.normalize():f} kg"
    return f"{label(name)}: {value or '—'}"


def names() -> tuple[str, ...]:
    """Every fact, in the order it is shown."""
    return tuple(_FIELDS)


def code(text: str) -> str:
    """A code without spaces or hyphens, in capitals."""
    return text.replace(" ", "").replace("-", "").upper()


def _container(text: str) -> str | None:
    found = code(text)
    return found if _CONTAINER.fullmatch(found) else None


def _ruc(text: str) -> str | None:
    found = code(text)
    return found if is_valid_ruc(found) else None


def _plate(text: str) -> str | None:
    found = _PLATE.fullmatch(text.replace(" ", "").upper())
    return f"{found[1]}-{found[2]}" if found else None


def _dam(text: str) -> str | None:
    found = _DAM.fullmatch(text)
    return f"{found[1]}-{found[2]}-{found[3]}-{found[4]:0>6}" if found else None


#: An empty container weighs more than this; below it a figure is tonnes or a typo ("Tara: 38").
TARE_MIN_KG = 1_000


def _kg(text: str) -> Decimal | None:
    found = _KG.fullmatch(text)
    if found is None:
        return None
    weight = Decimal(found[1].replace(",", "") + (found[2] or ""))
    return weight if TARE_MIN_KG <= weight < 100_000 else None


#: What a typed seal may start with: "Precintos: 123456", "Seal 123456", "Nuevo precinto: 123456".
_SEAL_LABEL = re.compile(r"^(?:(?:precintos?|seals?|sellos?)(?:[\s:.#]+|$))+", re.IGNORECASE)
#: The words that only introduce typed seals.
_SEAL_LABELS = frozenset(
    {"n", "no", "nro", "nr", "precinto", "precintos", "seal", "seals", "sello", "sellos"}
)


#: The hyphens a keyboard or a copied document may give where a plain one is meant.
DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-"))


def _seal_body(text: str) -> str:
    """A typed seal without what introduces it: a label, a colon's lead-in or a "N°"; compatibility forms
    (full-width, superscript, "№") become plain."""
    plain = unicodedata.normalize("NFKC", text.replace("\u00b0", " ").replace("\u00ba", " ")).translate(
        DASHES
    )
    head, colon, tail = plain.partition(":")
    lead_in = colon and tail.strip() and not any(ch.isdigit() for ch in head)
    body = " ".join((tail if lead_in else plain).split())
    return _NUMBER_MARK.sub("", _SEAL_LABEL.sub("", _NUMBER_MARK.sub("", body)))


_MANY_SEALS = re.compile(r"[/,;]|\s(?:y|and)\s", re.IGNORECASE)


def _seal(text: str) -> str | None:
    """A seal as ASCII capitals, without a leading label or "N°": compatibility forms (full-width,
    superscript) become plain; other non-ASCII text is refused, never kept."""
    body = _seal_body(text)
    plain = body.rstrip(" .!?")  # a sentence's closing mark is no part of the seal
    one = _MANY_SEALS.search(plain + " ") is None  # two seals are two facts, never one value
    kept = one and any(ch.isdigit() for ch in plain) and plain.isascii() and ":" not in plain
    kept = kept and not has_link(text)
    return _plain(plain.upper()) if kept else None


def _plain(text: str) -> str | None:
    """A short text with no link: a stranger's mail fills these, so what is shown is what is saved."""
    return text if len(text) <= _TEXT_MAX and not has_link(text) else None


def _driver_id(text: str) -> str | None:
    """A DNI or foreign-card number: 8 to 12 letters and digits, one a digit ("pendiente" is no number)."""
    found = code(text)
    return found if re.fullmatch(r"[A-Z0-9]{8,12}", found) and any(c.isdigit() for c in found) else None


def _licence(text: str) -> str | None:
    """A driver's licence: a letter and its digits ("no tiene" is no licence)."""
    found = code(text)
    return found if re.fullmatch(r"[A-Z]-?[0-9]{6,9}", found) else None


def _with_digit(text: str) -> str | None:
    """A permit number: it has a digit ("no tiene", "pendiente" are no number)."""
    return _plain(text) if any(c.isdigit() for c in text) else None


_READERS: Mapping[str, Callable[[str], Value]] = {
    "dam": _dam,
    "container": _container,
    "tare_kg": _kg,
    "carrier_ruc": _ruc,
    "driver_dni": _driver_id,
    "driver_licence": _licence,
    "mtc": _with_digit,
    "tuc_tractor": _with_digit,
    "tuc_trailer": _with_digit,
    "seal_customs": _seal,
    "seal_line": _seal,
    "seal_extra": _seal,
    "plate_tractor": _plate,
    "plate_trailer": _plate,
    "terminal_ruc": _ruc,
    "terminal_address": lambda text: text if len(text) <= _ADDRESS_MAX and not has_link(text) else None,
}


#: The facts made of digits and codes: full-width forms are read as plain ones.
_CODES = frozenset(
    {"dam", "container", "tare_kg", "carrier_ruc", "terminal_ruc", "driver_dni", "driver_licence"}
    | {"plate_tractor", "plate_trailer"}
)


def read(name: str, value: str) -> Value:
    """``value`` as the fact ``name`` is kept, or None when it fails that fact's check or is only dashes."""
    if name in _CODES:
        value = unicodedata.normalize("NFKC", value).translate(DASHES)
    if not value.strip(_BLANK_MARKS):
        return None
    return _READERS.get(name, _plain)(value)


def parse(text: str) -> dict[str, Value]:
    """The facts the lines of ``text`` name; None for a value that fails its check.

    Unknown lines and empty values are ignored, and a repeated label keeps the last. A bare "RUC" belongs to
    the terminal once a terminal line was read, else to the carrier.
    """
    found: dict[str, Value] = {}
    for line in text.splitlines()[:_LINES_MAX]:
        before, colon, after = line.replace("\uff1a", ":").partition(":")  # a full-width colon
        value = " ".join(after.strip(" \t*_").split())
        if not colon or not value:
            continue
        words = _words(before)
        if words == "ruc":
            name = "terminal_ruc" if "terminal_name" in found else "carrier_ruc"
        elif (name := _BY_LABEL.get(words, "")) == "":
            continue
        found[name] = read(name, value)
    return found


#: Words that join two typed seals, not seals themselves.
_SEAL_JOINERS = frozenset({"y", "and"})


def _label_word(token: str) -> bool:
    """Whether ``token`` only introduces seals ("Precintos:", "N°") or is only dashes."""
    bare = unicodedata.normalize("NFKC", token).translate(DASHES).strip(":.#\u00b0\u00ba").casefold()
    return not bare.strip("-") or bare in _SEAL_LABELS


def read_seals(text: str) -> dict[str, Value]:
    """Typed seals: customs, line and perhaps a third, apart by spaces, "/", "-", "," or "y"/"and".

    A label before them ("Precintos: 123456 / 654321", "Seal No. 123456 654321") is not a seal.
    """
    tokens = [part for part in re.split(r"[,/;\s]+", text) if part and part.lower() not in _SEAL_JOINERS]
    parts = [token for token in tokens if token.translate(DASHES).strip("-")]
    while parts and _label_word(parts[0]):
        parts.pop(0)
    names = ("seal_customs", "seal_line", "seal_extra")
    if not 2 <= len(parts) <= len(names):
        return {}
    found = {name: read(name, part) for name, part in zip(names, parts, strict=False)}
    return {} if None in found.values() else found
