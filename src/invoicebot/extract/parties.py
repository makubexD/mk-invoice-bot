"""Decides which read RUC is the issuer and which the buyer (R-2.4, D199)."""

from __future__ import annotations

from dataclasses import replace

from invoicebot.extract.buyer_match import is_near_ruc
from invoicebot.extract.confirm import CONFLICT
from invoicebot.extract.fields import (
    BUYER_DNI_ANCHORED,
    FULL_CONFIDENCE,
    ISSUER_NAME,
    QR_DISPUTED,
    QR_ISSUER,
    RUC_DOCUMENT_TYPE,
    RUC_LENGTH,
    UNCHECKED_BUYER_RUC,
    Field,
    Reading,
)

#: SUNAT's ``tipo`` for a boleta, the only document the owner's DNI is trusted on (D248).
_BOLETA = "03"


def with_own_buyer(reading: Reading, own_rucs: frozenset[str]) -> Reading:
    """Put our own RUC on the buyer side when the read issuer is ours (D199, D222).

    A reader that takes our own RUC for the issuer has read the buyer's block as the
    issuer's. With a different buyer read, the two swap and each field keeps its source and
    confidence under the other name (D199). With no buyer read, the RUC becomes the buyer
    (document type "6", flagged inferred), and the issuer and its OCR name hint are dropped
    as unknown (D222). The same goes when the buyer read is not a RUC (a DNI or junk): it is
    never swapped in as the issuer (D227). When the QR itself names our RUC as the issuer, the
    swap contradicts it, so the buyer is flagged ``conflict`` and asked about (D277). Any other
    reading is returned as it is.
    """
    issuer = reading.value("ruc_emisor")
    buyer = reading.value("num_doc_adq")
    if issuer not in own_rucs or (buyer is not None and buyer in own_rucs):
        return reading
    if not _is_ruc_buyer(reading):
        return _own_issuer_as_buyer(reading)
    own = reading.fields["ruc_emisor"]
    qr_issuer = reading.fields.get(QR_ISSUER)
    if qr_issuer is not None and qr_issuer.flag is None and qr_issuer.value == own.value:
        own = replace(own, flag=CONFLICT)
    fields = {**reading.fields, "ruc_emisor": reading.fields["num_doc_adq"], "num_doc_adq": own}
    return replace(reading, fields=fields)


def confirm_own_buyer(reading: Reading, own_rucs: frozenset[str]) -> Reading:
    """Trust a QR buyer that is exactly one of our RUCs, whatever the link's host (D248).

    It needs an issuer that was read and is not ours (the ``QR_ISSUER`` hint too, should a
    link ever give one), a QR that the printed text does not contradict, and no printed buyer
    RUC, failing its check digit, too far from the buyer to be its misread. Only the buyer's
    flag and confidence change; any other reading is returned as it is.
    """
    buyer = reading.fields.get("num_doc_adq")
    if buyer is None or buyer.source != "qr" or buyer.flag != "inferred" or buyer.value not in own_rucs:
        return reading
    if QR_DISPUTED in reading.fields:
        return reading
    printed = reading.value(UNCHECKED_BUYER_RUC)
    if printed is not None and not is_near_ruc(buyer.value, printed):
        return reading
    issuer = reading.value("ruc_emisor")
    if issuer is None or issuer in own_rucs or reading.value(QR_ISSUER) in own_rucs:
        return reading
    confirmed = replace(buyer, confidence=FULL_CONFIDENCE, flag=None)
    return replace(reading, fields={**reading.fields, "num_doc_adq": confirmed})


def confirm_printed_own_buyer(
    reading: Reading, own_rucs: frozenset[str], read_rucs: frozenset[str]
) -> Reading:
    """Trust a buyer OCR read as exactly one of our RUCs, whatever its confidence (BR-R04, D277).

    A low confidence only doubts the digits, and a RUC that passes its check digit and is ours was not
    misread. The QR proves the roles: it names the reading's issuer, which is not ours, and the printed
    text does not dispute it. A repaired or disputed buyer keeps its flag and is asked about, and so is
    one when ``read_rucs``, the RUCs every OCR pass read, holds a third RUC, which may be the real
    buyer's, or when the QR types the buyer as anything but a RUC. Only the buyer's confidence
    changes; any other reading is returned as it is.
    """
    buyer = reading.fields.get("num_doc_adq")
    if buyer is None or buyer.source != "ocr" or buyer.flag is not None or buyer.value not in own_rucs:
        return reading
    if QR_DISPUTED in reading.fields or reading.value("tipo_doc_adq") not in (None, RUC_DOCUMENT_TYPE):
        return reading
    qr_issuer = reading.fields.get(QR_ISSUER)
    if qr_issuer is None or qr_issuer.flag is not None or qr_issuer.value in own_rucs:
        return reading
    if reading.value("ruc_emisor") != qr_issuer.value or read_rucs - {buyer.value, qr_issuer.value}:
        return reading
    confirmed = replace(buyer, confidence=FULL_CONFIDENCE)
    return replace(reading, fields={**reading.fields, "num_doc_adq": confirmed})


def confirm_own_dni(reading: Reading, owner_dni: str | None) -> Reading:
    """Trust the owner's DNI as the buyer of a boleta (D248).

    The DNI comes from a QR, or from OCR when it is tied to a buyer label; a QR that the printed
    text contradicts holds back both, as does a printed buyer RUC failing its check digit. The
    issuer was read, and the boleta's ``tipo`` is not flagged. Only the buyer's flag and
    confidence change.
    """
    buyer = reading.fields.get("num_doc_adq")
    tipo = reading.fields.get("tipo")
    if owner_dni is None or buyer is None or buyer.value != owner_dni or buyer.flag != "inferred":
        return reading
    if tipo is None or tipo.value != _BOLETA or tipo.flag is not None:
        return reading
    if reading.value("ruc_emisor") is None or {QR_DISPUTED, UNCHECKED_BUYER_RUC} & reading.fields.keys():
        return reading
    anchored = buyer.source == "ocr" and reading.value(BUYER_DNI_ANCHORED) == owner_dni
    if buyer.source != "qr" and not anchored:
        return reading
    confirmed = replace(buyer, confidence=FULL_CONFIDENCE, flag=None)
    return replace(reading, fields={**reading.fields, "num_doc_adq": confirmed})


def _is_ruc_buyer(reading: Reading) -> bool:
    """Tell whether the read buyer is a RUC: 11 ASCII digits, type absent or "6" (D227)."""
    buyer = reading.value("num_doc_adq")
    kind = reading.value("tipo_doc_adq")
    return (
        buyer is not None
        and len(buyer) == RUC_LENGTH
        and buyer.isascii()
        and buyer.isdigit()
        and kind in (None, RUC_DOCUMENT_TYPE)
    )


def _own_issuer_as_buyer(reading: Reading) -> Reading:
    """Move the read issuer RUC to the buyer, inferred, and drop the issuer fields (D222)."""
    own = reading.fields["ruc_emisor"]
    fields = {
        name: field for name, field in reading.fields.items() if name not in ("ruc_emisor", ISSUER_NAME)
    }
    fields["num_doc_adq"] = replace(own, flag="inferred")
    fields["tipo_doc_adq"] = Field(RUC_DOCUMENT_TYPE, own.source, own.confidence, flag="inferred")
    return replace(reading, fields=fields)
