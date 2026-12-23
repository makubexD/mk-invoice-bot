"""Pure validators for extracted invoice fields (R-2.4).

Each validator returns the rule id that applies (or ``None``/``True`` when it passes), so the
caller decides the state and the message. Amounts are ``Decimal``; text read from a channel
stays text until it is parsed here.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal

from invoicebot.extract.fields import (
    DNI_DOCUMENT_TYPE,
    FULL_CONFIDENCE,
    REQUIRED,
    RUC_DOCUMENT_TYPE,
    RUC_LENGTH,
    Reading,
)
from invoicebot.ruc import is_valid_ruc

TOLERANCE = Decimal("0.05")
ZERO = Decimal("0")
SERIE_PATTERN = re.compile(r"(?:[FBE][A-Z0-9]{3}|[0-9]{4})")
CHARGE_FIELDS = ("service_charge", "icbper")
DNI_LENGTH = 8
#: A CE (``4``) or passport (``7``) number: 1-12 ASCII capital letters or digits (SUNAT catalog 06, D226).
OTHER_ID_PATTERN = re.compile(r"[0-9A-Z]{1,12}")
#: The buyer document types whose numbers only have OTHER_ID_PATTERN's shape (D226).
OTHER_ID_TYPES = frozenset({"4", "7"})

#: The issuer RUC fails its check digit (BR-E02).
RULE_BAD_RUC: Final = "BR-E02"
#: The issue date is impossible, in the future or too old (BR-E03).
RULE_BAD_DATE: Final = "BR-E03"
#: The document type is not supported (BR-E05).
RULE_UNSUPPORTED_TIPO: Final = "BR-E05"


def buyer_document_type(num_doc: str) -> str | None:
    """Return ``6`` for a valid RUC number, ``1`` for an eight-digit DNI, else ``None`` (D79, D220)."""
    if is_valid_ruc(num_doc):
        return RUC_DOCUMENT_TYPE
    if len(num_doc) == DNI_LENGTH and num_doc.isascii() and num_doc.isdigit():
        return DNI_DOCUMENT_TYPE
    return None


def buyer_number_fits(tipo: str, num_doc: str) -> bool:
    """Return whether ``num_doc`` has the shape of a buyer document of type ``tipo`` (D226).

    A RUC (``6``) must pass its check digit and a DNI (``1``) be eight ASCII digits. A CE
    (``4``) or passport (``7``) is OTHER_ID_PATTERN and neither eight nor eleven digits, so a
    DNI or a RUC, even one misread past its check digit, is never confirmed under another
    type. Any other type is False.
    """
    if tipo in OTHER_ID_TYPES:
        return OTHER_ID_PATTERN.fullmatch(num_doc) is not None and not _dni_or_ruc_shaped(num_doc)
    return tipo in (RUC_DOCUMENT_TYPE, DNI_DOCUMENT_TYPE) and buyer_document_type(num_doc) == tipo


def _dni_or_ruc_shaped(num_doc: str) -> bool:
    """Return whether ``num_doc`` is all ASCII digits with a DNI's or a RUC's length."""
    return num_doc.isascii() and num_doc.isdigit() and len(num_doc) in (DNI_LENGTH, RUC_LENGTH)


def check_issuer(ruc: str) -> Literal["BR-E02"] | None:
    """Return ``BR-E02`` when the issuer RUC fails its check digit (BR-E02)."""
    return None if is_valid_ruc(ruc) else RULE_BAD_RUC


def check_serie(serie: str) -> bool:
    """Return whether ``serie`` matches ``[FBE][A-Z0-9]{3}`` or four digits (R-2.4)."""
    return SERIE_PATTERN.fullmatch(serie) is not None


def check_date(fecha: date, today: date, max_age_days: int) -> Literal["BR-E03"] | None:
    """Return ``BR-E03`` when ``fecha`` is in the future or older than the limit (BR-E03)."""
    if fecha > today or fecha < today - timedelta(days=max_age_days):
        return RULE_BAD_DATE
    return None


def check_tipo(tipo: str, supported: Collection[str]) -> Literal["BR-E05"] | None:
    """Return ``BR-E05`` when ``tipo`` is outside ``supported`` (BR-E05)."""
    return None if tipo in supported else RULE_UNSUPPORTED_TIPO


def check_totals(
    total: Decimal,
    base: Decimal | None,
    igv: Decimal | None,
    charges: Decimal | None,
    discounts: Decimal | None,
    tolerance: Decimal = TOLERANCE,
) -> bool:
    """Return whether ``total`` matches base + IGV + charges - discounts, within ``tolerance`` (R-2.4).

    The check passes when base or IGV is missing, because there is nothing to compare.
    """
    if base is None or igv is None:
        return True
    expected = base + igv + (charges if charges is not None else ZERO)
    expected -= discounts if discounts is not None else ZERO
    return abs(total - expected) <= tolerance


def check_igv_rate(
    base: Decimal, igv: Decimal, rates: Sequence[Decimal], tolerance: Decimal = TOLERANCE
) -> bool:
    """Return whether ``igv`` is ``base`` times one of the ``rates``, within ``tolerance`` (R-2.4)."""
    return any(abs(igv - base * rate) <= tolerance for rate in rates)


def doubtful_fields(
    reading: Reading,
    threshold: float,
    rates: Sequence[Decimal],
) -> tuple[str, ...]:
    """Return the field names that need review, in a stable order (R-2.6, S3.7, D80).

    A field is doubtful when it is carried below ``threshold``, when it is flagged
    ``conflict`` whatever its confidence, or when its R-2.4 check fails. Required fields
    come first in :data:`REQUIRED` order; ``igv`` follows, then the remaining doubtful
    fields in reading order. Each name appears once.
    """
    doubtful = set(_low_confidence(reading, threshold))
    doubtful.update(_conflicting(reading))
    doubtful.update(_failed_checks(reading, rates))
    ordered = [name for name in REQUIRED if name in doubtful]
    if "igv" in doubtful:
        ordered.append("igv")
    ordered.extend(name for name in reading.fields if name in doubtful and name not in ordered)
    return tuple(ordered)


def _low_confidence(reading: Reading, threshold: float) -> list[str]:
    """Return the reading's fields below ``threshold``, in reading order (R-2.6)."""
    return [name for name, field in reading.fields.items() if field.confidence < threshold]


def _conflicting(reading: Reading) -> list[str]:
    """Return the reading's fields flagged ``conflict``, whatever their confidence (S3.7)."""
    return [name for name, field in reading.fields.items() if field.flag == "conflict"]


def _failed_checks(reading: Reading, rates: Sequence[Decimal]) -> list[str]:
    """Return ``serie``, ``total``, ``base`` and ``igv`` when their R-2.4 check fails.

    A repaired (``inferred``) serie counts as failed (D246).

    A failed totals check names ``total``, plus ``base`` and ``igv`` when read below full confidence: any of
    them may be the misread one, and a full-confidence value stays trusted (D223). A sum off by no more than
    the tolerance, with a member read by OCR, names only the members below full confidence (D246).
    """
    failed: list[str] = []
    serie = reading.fields.get("serie")
    if serie is not None and (not check_serie(serie.value) or serie.flag == "inferred"):
        failed.append("serie")

    base = reading.amount("base")
    igv = reading.amount("igv")
    total = reading.amount("total")
    if total is None and "total" in reading.fields:
        failed.append("total")
    elif total is not None:
        charges = sum_amounts(reading, CHARGE_FIELDS)
        discounts = reading.amount("discounts")
        if not check_totals(total, base, igv, charges, discounts):
            failed.append("total")
            failed.extend(_unconfirmed(reading, ("base", "igv")))
        elif not check_totals(total, base, igv, charges, discounts, ZERO) and _read_by_ocr(reading):
            failed.extend(_unconfirmed(reading, ("total", "base", "igv")))

    if base is not None and igv is not None and not check_igv_rate(base, igv, rates):
        failed.append("igv")
    return failed


def _read_by_ocr(reading: Reading) -> bool:
    """Return whether OCR read the total, the base or the IGV."""
    return any(
        name in reading.fields and reading.fields[name].source == "ocr" for name in ("total", "base", "igv")
    )


def _unconfirmed(reading: Reading, names: Sequence[str]) -> list[str]:
    """Return the ``names`` the reading holds below full confidence (D223)."""
    return [
        name
        for name in names
        if reading.value(name) is not None and reading.fields[name].confidence < FULL_CONFIDENCE
    ]


def sum_amounts(reading: Reading, names: Sequence[str]) -> Decimal | None:
    """Return the sum of the present amounts in ``names``, or ``None`` when none is present."""
    present = [amount for name in names if (amount := reading.amount(name)) is not None]
    return sum(present, ZERO) if present else None
