"""What a resent document may correct in the receipt already filed from it (BR-E04, D264).

The same document sent again is a duplicate (BR-E04), but when the new read gives an amount the
stored reading lacks or holds differently, the stored amount is replaced. The key fields and
the total are never touched: a difference there is another document or a bad read, and the
duplicate is cancelled as before. An amount a person gave, the XML or SUNAT confirmed stays.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from invoicebot.extract.fields import Field, Reading

#: The amounts a resend may fill in or change, in the order the reply names them.
AMOUNT_FIELDS = ("base", "igv", "icbper", "service_charge", "discounts")
#: The fields that must read the same, or the resend is another document (the natural key and the total).
IDENTITY_FIELDS = ("ruc_emisor", "tipo", "serie", "numero")
#: The sources of an amount a resend never replaces: someone confirmed it.
CONFIRMED_SOURCES = frozenset({"xml", "sunat", "user"})


@dataclass(frozen=True)
class Correction:
    """The stored reading with the corrected amounts, and the fields that changed."""

    reading: Reading
    changed: tuple[str, ...]


def correction(stored: Reading, new: Reading) -> Correction | None:
    """Return the stored reading with ``new``'s amounts, or None when nothing may change (D264).

    None when the key fields or the total differ or are missing, or when no amount of ``new``
    differs from the stored one. An amount ``new`` lacks keeps its stored value.
    """
    if any(stored.value(name) != new.value(name) or stored.value(name) is None for name in IDENTITY_FIELDS):
        return None
    total = stored.amount("total")
    if total is None or total != new.amount("total"):
        return None
    updates: dict[str, Field] = {}
    for name in AMOUNT_FIELDS:
        read = new.amount(name)
        if read is None or read == stored.amount(name):
            continue
        held = stored.fields.get(name)
        if held is not None and held.source in CONFIRMED_SOURCES and stored.amount(name) is not None:
            continue
        updates[name] = new.fields[name]
    if not updates:
        return None
    merged = dataclasses.replace(stored, fields={**stored.fields, **updates})
    return Correction(reading=merged, changed=tuple(updates))
