"""Confirm OCR fields that the ticket itself backs (D216); pure, no I/O."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from invoicebot.extract.fields import CARD_TOTAL, FULL_CONFIDENCE, SUB_TOTAL, Field, Reading
from invoicebot.extract.qr_payload import DOCUMENT_TYPE_BY_SERIE_LETTER
from invoicebot.extract.validate import CHARGE_FIELDS, check_igv_rate, check_totals, sum_amounts

AMOUNT_TRIO = ("total", "base", "igv")
AMOUNT_STEP = Decimal("0.01")
CONFIRMED_BY_READER = frozenset({"qr", "xml"})
#: A derived pair must fit a rate to the cent: the usual 0.05 slack would let an unread S/0.50 ICBPER
#: line on a 10% ticket pass into the base (D223).
DERIVED_TOLERANCE = AMOUNT_STEP
ADJUSTMENT_FIELDS = (*CHARGE_FIELDS, "discounts")
#: A derived amount was not read from the image, so it is always doubtful and the owner confirms it (D224).
DERIVED_CONFIDENCE = 0.0


def corroborate(reading: Reading, rates: Sequence[Decimal]) -> Reading:
    """Return ``reading`` with the fields the ticket's own numbers and serie confirm at full confidence.

    A confidence is never lowered, and ``reading`` itself comes back when nothing is confirmed and no
    ``card_total`` or ``sub_total`` hint was read; both hints are consumed here and never returned. A
    ``sub_total`` stands in for a missing ``base`` only when that makes the amounts add up (D223).
    After the confirmations, one missing ``base`` or ``igv`` is derived from the other and the ``total``
    after the read charges and discounts when the pair fits a rate to the cent (D224); it is ``inferred``,
    never confirmed and always doubtful (``DERIVED_CONFIDENCE``), with the source of the weakest input.

    shortcut: run once per reading; a second run would see the derived member as read and confirm the
    trio. The ``inferred`` flag cannot mark it, since an untrusted QR flags its own fields so (D224).
    """
    reading = _with_sub_total_as_base(reading, rates)
    names = [*_confirmed_amounts(reading, rates), *_confirmed_card_total(reading), *_confirmed_tipo(reading)]
    fields = dict(reading.fields)
    fields.pop(CARD_TOTAL, None)
    fields.pop(SUB_TOTAL, None)
    for name in names:
        field = fields[name]
        if field.confidence < FULL_CONFIDENCE and field.source not in CONFIRMED_BY_READER:
            fields[name] = replace(field, confidence=FULL_CONFIDENCE)
    fields.update(_derived_trio_member(replace(reading, fields=fields), rates))
    return reading if fields == dict(reading.fields) else replace(reading, fields=fields)


def _derived_trio_member(reading: Reading, rates: Sequence[Decimal]) -> dict[str, Field]:
    """Return the missing ``base`` or ``igv`` from ``total``, the other member, charges and discounts (D224).

    The member is ``total`` minus the known one and the read charges, plus the read discounts; it must be
    positive and fit a rate to the cent, and nothing is derived while a charge or discount is read with an
    unparseable value. It is ``inferred`` at ``DERIVED_CONFIDENCE``, with the source of the
    weakest of ``total``, the known member and every charge or discount read with a non-zero amount.
    """
    total, base, igv = (reading.amount(name) for name in AMOUNT_TRIO)
    if total is None or total <= 0 or (base is None) == (igv is None) or _unparsed_adjustment(reading):
        return {}
    charges = sum_amounts(reading, CHARGE_FIELDS) or 0
    discounts = reading.amount("discounts") or 0
    rest = total - charges + discounts
    if base is None and igv is not None:
        name, known, derived, pair = "base", "igv", rest - igv, (rest - igv, igv)
    elif base is not None:
        name, known, derived, pair = "igv", "base", rest - base, (base, rest - base)
    else:
        return {}
    if derived <= 0 or not check_igv_rate(pair[0], pair[1], rates, DERIVED_TOLERANCE):
        return {}
    weakest = _weakest_of(reading, ("total", known, *ADJUSTMENT_FIELDS))
    return {name: Field(f"{derived.quantize(AMOUNT_STEP)}", weakest.source, DERIVED_CONFIDENCE, "inferred")}


def _unparsed_adjustment(reading: Reading) -> bool:
    """Return whether a charge or discount was read with a value that is not an amount (D224)."""
    return any(name in reading.fields and reading.amount(name) is None for name in ADJUSTMENT_FIELDS)


def _weakest_of(reading: Reading, names: Sequence[str]) -> Field:
    """Return the lowest-confidence field among the ``names`` read with a non-zero amount (first on a tie)."""
    used = [reading.fields[name] for name in names if name in reading.fields and reading.amount(name) != 0]
    return min(used, key=lambda field: field.confidence)


def _with_sub_total_as_base(reading: Reading, rates: Sequence[Decimal]) -> Reading:
    """Return ``reading`` with a ``sub_total`` as the missing ``base`` when the trio then agrees."""
    hint = reading.fields.get(SUB_TOTAL)
    if hint is None or reading.value("base") is not None:
        return reading
    candidate = replace(reading, fields={**reading.fields, "base": replace(hint, flag=None)})
    return candidate if _confirmed_amounts(candidate, rates) else reading


def _confirmed_amounts(reading: Reading, rates: Sequence[Decimal]) -> tuple[str, ...]:
    """Return ``total``, ``base`` and ``igv`` when all three are read, the total is positive and they agree.

    The sum must hold to the cent (D246); the IGV rate keeps its tolerance. An all-zero trio agrees at any
    rate, so a misread ``0.00`` line confirms nothing.
    """
    total, base, igv = (reading.amount(name) for name in AMOUNT_TRIO)
    if total is None or base is None or igv is None or total <= 0:
        return ()
    charges = sum_amounts(reading, CHARGE_FIELDS)
    discounts = reading.amount("discounts")
    if check_totals(total, base, igv, charges, discounts, Decimal(0)) and check_igv_rate(base, igv, rates):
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
