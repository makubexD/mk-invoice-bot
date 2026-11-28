"""Fill an issuer's razón social from the padrón (R-2.5).

The padrón is the source of an issuer's legal name and the OCR text is only the fallback,
so the pipeline hands the name it looked up to :func:`with_padron`. The module imports no
store code: the caller reads the padrón and passes the name in.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from difflib import SequenceMatcher

from invoicebot.extract.fields import FULL_CONFIDENCE, ISSUER_NAME, Field, Reading

#: Name ratio a read name needs to match a padrón name (D213, D216).
MIN_BUYER_NAME_RATIO = 0.7
_NOT_ALNUM = re.compile(r"[^A-Z0-9]")


def squash_name(name: str) -> str:
    """Return ``name`` upper-cased with accents folded (Ñ to N) and all but ``A-Z0-9`` removed."""
    folded = unicodedata.normalize("NFKD", name.upper())
    return _NOT_ALNUM.sub("", "".join(char for char in folded if not unicodedata.combining(char)))


def _name_in_hint(padron_name: str, hint: str) -> bool:
    """Return whether a window of the squashed ``hint`` is close to the squashed padrón name."""
    expected = squash_name(padron_name)
    read = squash_name(hint)
    size = len(expected)
    if not size or len(read) < size:
        return False
    return any(
        SequenceMatcher(None, read[start : start + size], expected).ratio() >= MIN_BUYER_NAME_RATIO
        for start in range(len(read) - size + 1)
    )


def with_padron(reading: Reading, razon_social: str | None) -> Reading:
    """Return ``reading`` with ``razon_social`` taken from the padrón when given (R-2.5).

    A ``None`` name means the padrón has no row for the issuer, so the reading keeps
    whatever its reader found (R-2.5). An OCR-read ``ruc_emisor`` whose OCR name hint
    matches the padrón name is confirmed at full confidence (D216).
    """
    if razon_social is None:
        return reading
    fields = {**reading.fields, "razon_social": Field(razon_social, "padron", FULL_CONFIDENCE)}
    ruc = reading.fields.get("ruc_emisor")
    hint = reading.fields.get(ISSUER_NAME)
    if (
        ruc is not None
        and ruc.source == "ocr"
        and hint is not None
        and _name_in_hint(razon_social, hint.value)
    ):
        fields["ruc_emisor"] = replace(ruc, confidence=FULL_CONFIDENCE)
    return replace(reading, fields=fields)
