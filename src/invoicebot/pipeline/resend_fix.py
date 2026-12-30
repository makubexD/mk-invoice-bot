"""What a resent document may correct in the receipt already filed from it (BR-E04, D264).

The same document sent again is a duplicate (BR-E04), but when the new read gives an amount the
stored reading lacks or holds differently, the stored amount is replaced. The key fields and
the total are never touched: a difference there is another document or a bad read, and the
duplicate is cancelled as before. An amount a person gave, the XML or SUNAT confirmed stays, an
amount read from the PDF's text is not replaced by a photo or model read, a negative amount is
never taken, and the corrected reading must still hold base and IGV so its total is bounded.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from invoicebot.extract.fields import Field, Reading
from invoicebot.extract.validate import doubtful_fields

#: The amounts a resend may fill in or change, in the order the reply names them.
AMOUNT_FIELDS = ("base", "igv", "icbper", "service_charge", "discounts")
#: The key fields that must read the same, or the resend is another document (the total is checked apart).
IDENTITY_FIELDS = ("ruc_emisor", "tipo", "serie", "numero")
#: The sources of an amount a resend never replaces: someone confirmed it.
CONFIRMED_SOURCES = frozenset({"xml", "sunat", "user", "qr"})
#: The reads that never replace an amount held from the PDF's own text.
WEAKER_THAN_PDF = frozenset({"ocr", "llm"})


@dataclass(frozen=True)
class Correction:
    """The stored reading with the corrected amounts, and the fields that changed."""

    reading: Reading
    changed: tuple[str, ...]


def correction(
    stored: Reading, new: Reading, threshold: float, rates: Sequence[Decimal]
) -> Correction | None:
    """Return the stored reading with ``new``'s amounts, or None when nothing may change (D264).

    None when the key fields or the total differ or are missing, when no amount of ``new``
    differs from the stored one, or when the merged reading lacks base or IGV. An amount ``new``
    lacks keeps its stored value, and a zero read against a missing amount is no difference. An
    amount read below ``threshold``, flagged, negative, from a source weaker than the stored one,
    or that leaves the merged reading doubtful (R-2.4) is not taken: a misread must not
    overwrite what was filed.
    """
    if any(stored.value(name) != new.value(name) or stored.value(name) is None for name in IDENTITY_FIELDS):
        return None
    total = stored.amount("total")
    if total is None or total != new.amount("total"):
        return None
    updates = {name: field for name in AMOUNT_FIELDS if (field := _taken(name, stored, new, threshold))}
    if not updates:
        return None
    merged = dataclasses.replace(stored, fields={**stored.fields, **updates})
    if merged.amount("base") is None or merged.amount("igv") is None:
        return None  # R-2.4 bounds nothing without both: the filed amounts stay
    doubtful = set(doubtful_fields(merged, threshold, rates))
    if {"total", *updates} & doubtful or doubtful - set(doubtful_fields(stored, threshold, rates)):
        return None  # a field the stored reading held cleanly (the IGV rate, say) must stay clean
    return Correction(reading=merged, changed=tuple(updates))


def _taken(name: str, stored: Reading, new: Reading, threshold: float) -> Field | None:
    """Return ``new``'s ``name`` amount when it may replace the stored one, else None (D264)."""
    read = new.amount(name)
    kept = stored.amount(name)
    if read is None or read == kept or (kept is None and read == 0) or read.is_signed():
        return None
    total = stored.amount("total")
    if total is not None and read > total:
        return None  # no part of a receipt is more than its total
    field = new.fields[name]
    if field.flag is not None or field.confidence < threshold:
        return None
    held = stored.fields.get(name)
    if held is not None and kept is not None:
        if held.source in CONFIRMED_SOURCES:
            return None
        if held.source == "pdf" and field.source in WEAKER_THAN_PDF:
            return None
    return field
