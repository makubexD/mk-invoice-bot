"""Confirm OCR fields that the ticket itself backs (D216); pure, no I/O."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from invoicebot.extract.fields import CARD_TOTAL, FULL_CONFIDENCE, Reading
from invoicebot.extract.qr_payload import DOCUMENT_TYPE_BY_SERIE_LETTER
from invoicebot.extract.validate import CHARGE_FIELDS, check_igv_rate, check_totals, sum_amounts

AMOUNT_TRIO = ("total", "base", "igv")
CONFIRMED_BY_READER = frozenset({"qr", "xml"})


def corroborate(reading: Reading, rates: Sequence[Decimal]) -> Reading:
    """Return ``reading`` with the fields the ticket's own numbers and serie confirm at full confidence.

    A confidence is never lowered, and ``reading`` itself comes back when nothing is confirmed and no
    ``card_total`` hint was read; that hint is consumed here and never returned.
    """
    names = [*_confirmed_amounts(reading, rates), *_confirmed_card_total(reading), *_confirmed_tipo(reading)]
    fields = dict(reading.fields)
    fields.pop(CARD_TOTAL, None)
    for name in names:
        field = fields[name]
        if field.confidence < FULL_CONFIDENCE and field.source not in CONFIRMED_BY_READER:
            fields[name] = replace(field, confidence=FULL_CONFIDENCE)
    return reading if fields == dict(reading.fields) else replace(reading, fields=fields)


def _confirmed_amounts(reading: Reading, rates: Sequence[Decimal]) -> tuple[str, ...]:
    """Return ``total``, ``base`` and ``igv`` when all three are read, the total is positive and they agree.

    An all-zero trio agrees at any rate, so a misread ``0.00`` line confirms nothing.
    """
    total, base, igv = (reading.amount(name) for name in AMOUNT_TRIO)
    if total is None or base is None or igv is None or total <= 0:
        return ()
    charges = sum_amounts(reading, CHARGE_FIELDS)
    discounts = reading.amount("discounts")
    if check_totals(total, base, igv, charges, discounts) and check_igv_rate(base, igv, rates):
        return AMOUNT_TRIO
    return ()


def _confirmed_card_total(reading: Reading) -> tuple[str, ...]:
    """Return ``total`` when the card line's amount equals it."""
    card_total = reading.amount(CARD_TOTAL)
    return ("total",) if card_total is not None and card_total == reading.amount("total") else ()


def _confirmed_tipo(reading: Reading) -> tuple[str, ...]:
    """Return ``tipo`` when its header keyword and the serie's first letter name the same type."""
    tipo = reading.fields.get("tipo")
    serie = reading.value("serie")
    if tipo is None or tipo.flag is not None or serie is None:
        return ()
    return ("tipo",) if DOCUMENT_TYPE_BY_SERIE_LETTER.get(serie[:1]) == tipo.value else ()
