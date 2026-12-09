"""An issued document as the attempt stores it, and back (R-E43).

The stored data is the document without its series and number: the number is taken when the attempt is
stored, so the row's ``series`` and ``number`` are the one place that holds them.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast, get_args, get_origin, get_type_hints

from invoicebot.sunat.issue_port import CreditNote, Document, Guide, Invoice

_CLASSES: dict[str, type[Document]] = {"guide": Guide, "invoice": Invoice, "credit_note": CreditNote}


def _plain(value: object) -> Any:
    """``value`` as JSON: money as text, dates as ISO, dataclasses and tuples as objects and lists."""
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):  # a datetime is a date too
        return value.isoformat()
    return value


def encode(document: Document) -> dict[str, Any]:
    """The JSON of ``document``, without its series and number."""
    stored: dict[str, Any] = _plain(document)
    del stored["series"], stored["number"]
    return stored


def _load(kind: Any, value: Any) -> Any:
    """``value`` as the type ``kind`` says; the types are those of the issuer port's documents."""
    if kind is Decimal:
        return Decimal(value)
    if kind is datetime:
        return datetime.fromisoformat(value)
    if kind is date:
        return date.fromisoformat(value)
    if get_origin(kind) is tuple:
        [item, *_] = get_args(kind)
        return tuple(_load(item, each) for each in value)
    if is_dataclass(kind):
        hints, build = get_type_hints(kind), cast(Any, kind)
        return build(**{f.name: _load(hints[f.name], value[f.name]) for f in fields(kind)})
    return value


def decode(kind: str, series: str, number: int, data: dict[str, Any]) -> Document:
    """The document an attempt of ``kind`` stored, with the series and number of its row."""
    document = _CLASSES[kind]
    hints = get_type_hints(document)
    given: dict[str, Any] = {"series": series, "number": number} | {
        name: _load(hints[name], v) for name, v in data.items()
    }
    return document(**given)
