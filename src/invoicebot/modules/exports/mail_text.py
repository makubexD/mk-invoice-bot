"""Reads what the forwarder's mail says: the loading day, the unit and an inspection (R-E34). Pure.

Everything is untrusted and only ever offered. Only the new part of a reply is read: an older message
quoted below it says what is no longer true.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import time

from invoicebot.modules.exports import unit

_LINES_MAX = 200
_LINE_MAX = 300
#: Where an older message starts: a reply's lead line, a separator or Outlook's own.
_OLDER = re.compile(
    r"(?:escribio|wrote)\s*:$|^-{2,}\s*(?:original message|mensaje original|forwarded message|"
    r"mensaje reenviado)|^_{10,}$"
)
#: Outlook's quoted header: a sender line with a date line close under it.
_FROM = re.compile(r"^\*?(?:de|from)\s*:")
_SENT = re.compile(r"^\*?(?:enviado(?: el)?|sent|fecha|date)\s*:")
_HEADER_LINES = 3

_LOADING = re.compile(
    r"\b(?:carga|cargan|cargamos|cargar|cargara|cargaremos|cargue|carguio|llenado|llenar)\b"
)
#: A cargo cut-off or a sailing line names its own date, not the loading day.
_NOT_LOADING = re.compile(r"\b(?:cierre|corte|cut ?-?off|zarpe|etd|eta)\b")
_MONTHS = {
    "ene": 1,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "set": 9,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dic": 12,
}
_DATE = re.compile(
    r"(?<![\d/.:-])(?P<day>\d{1,2})(?:"
    r"/(?P<month>\d{1,2})(?:/(?:\d{4}|\d{2}))?(?![\d/])"
    r"|\s*(?:de\s+|-\s*)?(?P<name>enero|ene|febrero|feb|marzo|mar|abril|abr|mayo|may|junio|jun|julio|jul|"
    r"agosto|ago|setiembre|septiembre|sept|set|sep|octubre|oct|noviembre|nov|diciembre|dic)\b)"
)
#: A time range starts at its first hour: "de 8 a 10 am" is 08:00.
_RANGE = re.compile(
    r"\b(?:de|desde|entre)(?P<las>\s+las)?\s+(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?"
    r"(?:\s*-\s*|\s+(?:[ay]|hasta)(?(las)(?:\s+las)?)\s+)"
)
#: En and em dashes, which mail programs type for "-" and which the ASCII fold would drop.
_DASHES = str.maketrans("\u2013\u2014", "--")
_HOUR = re.compile(
    r"(?<![\d/:.])(?:"
    r"(?P<h12>\d{1,2})(?::(?P<m12>\d{2}))?\s*(?P<half>[ap])\.?\s?m\b"
    r"|(?P<h24>\d{1,2})(?::(?P<m24>\d{2}))?\s*(?:hrs?|h)\b"
    r"|(?P<hh>\d{1,2}):(?P<mm>\d{2})(?!\d)"
    r"|(?P<hours>\d{2})\s*horas\b)"
)
_INSPECTION = re.compile(r"\b(?:inspeccion\w*|aforo fisico|canal rojo)\b")
#: A denial stops at the clause: "sin novedad, hay inspeccion" announces one.
_CLAUSE = re.compile(r"[,;]|\.(?=\s)")
_NO_INSPECTION = re.compile(r"\b(?:sin|no|ni)\b[^.;]{0,30}\b(?:inspeccion\w*|aforo|canal rojo)\b")
#: A form's answer ("Inspección: NO"): only when the line ends or the next label follows it, as
#: "no, recién el lunes" announces one.
_ANSWERED_NO = re.compile(
    r"\b(?:inspeccion\w*|aforo(?: fisico)?|canal rojo)(?:\s+\w+)?\s*[:?-]"
    r"\s*(?:no(?:\s+(?:aplica|hay|tiene))?|ninguna|n/a)"
    r"(?=\s*\.?\s*$|\s*[.,;]\s*(?:inspeccion|aforo|canal rojo))"
)

#: A document's own words, in the order they are tried: a BL names its booking, a DAM its BL.
_DOCUMENTS = (
    ("dam", re.compile(r"declaracion aduanera de mercancias")),
    ("ticket", re.compile(r"ticket de (?:pesaje|balanza)|\bpeso neto\b")),
    ("bl", re.compile(r"\bbill of lading\b")),
    ("booking", re.compile(r"booking confirmation|booking note|confirmacion de (?:booking|reserva)")),
)
_DRAFT = re.compile(r"\b(?:draft|borrador)\b")

#: The facts that say a truck was assigned; a signature's RUC and address say nothing of one.
_TRUCK = frozenset(
    {
        "container",
        "tare_kg",
        "driver_name",
        "driver_dni",
        "driver_licence",
        "plate_tractor",
        "plate_trailer",
        "seal_customs",
        "seal_line",
    }
)
_TRUCK_MIN = 2
#: A signature's bare "RUC:" and "Dirección:", and the name each needs to be the carrier's or terminal's.
_BARE = {"ruc": ("carrier_ruc", "carrier_name"), "direccion": ("terminal_address", "terminal_name")}


@dataclass(frozen=True, slots=True)
class Loading:
    """A loading day as written, with no year, and its hour when one is given."""

    day: int
    month: int
    hour: time | None


def _plain(line: str) -> str:
    """``line`` as the words are looked for: no accents or capitals."""
    folded = unicodedata.normalize("NFKD", line.translate(_DASHES))
    return folded.encode("ascii", "ignore").decode().casefold().strip()


def latest(body: str) -> str:
    """The lines of ``body`` written now: none quoted, nothing from where an older message starts."""
    lines = body.splitlines()[:_LINES_MAX]
    plain = [_plain(line[:_LINE_MAX]) for line in lines]
    kept: list[str] = []
    for index, words in enumerate(plain):
        below = plain[index + 1 : index + 1 + _HEADER_LINES]
        if _OLDER.search(words) or (_FROM.match(words) and any(_SENT.match(w) for w in below)):
            break
        if not words.startswith(">"):
            kept.append(lines[index][:_LINE_MAX])
    return "\n".join(kept)


def _range_hour(words: str, span: re.Match[str]) -> time | None:
    """The hour a range like "de 8 a 10 am" starts at, or None when its end is not a valid hour."""
    end = _HOUR.match(words, span.end())
    if end is None:
        return None
    end_hour = int(end["h12"] or end["h24"] or end["hh"] or end["hours"])
    end_minute = int(end["m12"] or end["m24"] or end["mm"] or 0)
    half = end["half"]
    if not (1 <= end_hour <= 12 if half else end_hour < 24) or end_minute >= 60:
        return None
    hour, minute = int(span["h"]), int(span["m"] or 0)
    if half and 1 <= hour <= 12:
        if (half == "p" or end_hour != 12) and hour % 12 > end_hour % 12:
            half = "a" if half == "p" else "p"
        hour = hour % 12 + (12 if half == "p" else 0)
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _resolved_ranges(words: str) -> list[tuple[int, time]]:
    """Every time range in ``words`` that names a valid end, with where it starts."""
    resolved = []
    for span in _RANGE.finditer(words):
        start = _range_hour(words, span)
        if start is not None:
            resolved.append((span.start(), start))
    return resolved


def _hour(words: str) -> time | None:
    ranges = _resolved_ranges(words)
    for found in _HOUR.finditer(words):
        start = next((start for pos, start in ranges if pos < found.start()), None)
        if start is not None:
            return start
        hour = int(found["h12"] or found["h24"] or found["hh"] or found["hours"])
        minute = int(found["m12"] or found["m24"] or found["mm"] or 0)
        if found["half"]:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if found["half"] == "p" else 0)
        if hour < 24 and minute < 60:
            return time(hour, minute)
    return None


def loading(text: str) -> Loading | None:
    """The day of the first line that speaks of loading and names one, or None.

    A line with several dates means the last: "cambia del 12/12 al 15/12".
    """
    for line in text.splitlines():
        words = _plain(line)
        if not _LOADING.search(words) or _NOT_LOADING.search(words):
            continue
        days = []
        for found in _DATE.finditer(words):
            month = int(found["month"]) if found["month"] else _MONTHS[found["name"][:3]]
            if 1 <= int(found["day"]) <= 31 and 1 <= month <= 12:
                days.append((int(found["day"]), month))
        if days:
            return Loading(*days[-1], _hour(words))
    return None


def _bare_label(line: str) -> str:
    """ "ruc" or "direccion" when ``line`` is labelled with only that word, else an empty string."""
    label = _plain(line.replace("\uff1a", ":").partition(":")[0]).strip(" \t*_-\u2022.")
    return label if label in _BARE else ""


def unit_facts(text: str) -> dict[str, unit.Value]:
    """The unit facts that pass their checks, or none when the text assigns no truck."""
    lines = [line for line in text.splitlines() if ":" in line or "\uff1a" in line]
    explicit = unit.parse("\n".join(line for line in lines if not _bare_label(line)))
    found: dict[str, unit.Value] = {name: value for name, value in explicit.items() if value is not None}
    if len(found.keys() & _TRUCK) < _TRUCK_MIN:
        return {}
    # A signature's bare "RUC:" and "Dirección:" are kept only beside the name they belong to; a bare "RUC:"
    # after a "Terminal:" line is the terminal's signature, not the carrier's.
    full = unit.parse("\n".join(lines))
    for bare in {_bare_label(line) for line in lines} - {""}:
        name, owner = _BARE[bare]
        if name not in found and owner in found and (value := full.get(name)) is not None:
            found[name] = value
    return found


def inspection(text: str) -> bool:
    """Whether a line announces an inspection, not that there is none."""
    lines = (_ANSWERED_NO.sub("", _plain(line)) for line in text.splitlines())
    clauses = (clause for line in lines for clause in _CLAUSE.split(line))
    return any(_INSPECTION.search(words) and not _NO_INSPECTION.search(words) for words in clauses)


def document_kind(text: str) -> str | None:
    """Which of booking, ticket, BL draft, BL or DAM the file's words say it is, or None."""
    words = " ".join(map(_plain, text.splitlines()))
    kind = next((name for name, pattern in _DOCUMENTS if pattern.search(words)), None)
    if kind == "bl":
        return "bl_draft" if _DRAFT.search(words) else "bl_final"
    return kind
