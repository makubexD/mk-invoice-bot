"""Decides which read RUC is the issuer and which the buyer (R-2.4, D199)."""

from __future__ import annotations

from dataclasses import replace

from invoicebot.extract.fields import (
    BUYER_DNI_ANCHORED,
    FULL_CONFIDENCE,
    ISSUER_NAME,
    QR_ISSUER,
    RUC_DOCUMENT_TYPE,
    RUC_LENGTH,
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
    never swapped in as the issuer (D227). Any other reading is returned as it is.
    """
    issuer = reading.value("ruc_emisor")
    buyer = reading.value("num_doc_adq")
    if issuer not in own_rucs or (buyer is not None and buyer in own_rucs):
        return reading
    if not _is_ruc_buyer(reading):
        return _own_issuer_as_buyer(reading)
    fields = {
        **reading.fields,
        "ruc_emisor": reading.fields["num_doc_adq"],
        "num_doc_adq": reading.fields["ruc_emisor"],
    }
    return replace(reading, fields=fields)


def confirm_own_buyer(reading: Reading, own_rucs: frozenset[str]) -> Reading:
    """Trust a QR buyer that is exactly one of our RUCs, whatever the link's host (D248).

    It needs an issuer that was read and is not ours (the ``QR_ISSUER`` hint too, should a
    link ever give one), and a QR that the printed text does not contradict. Only the
    buyer's flag and confidence change; any other reading is returned as it is.
    """
    buyer = reading.fields.get("num_doc_adq")
    if buyer is None or buyer.source != "qr" or buyer.flag != "inferred" or buyer.value not in own_rucs:
        return reading
    if _contradicted(reading):
        return reading
    issuer = reading.value("ruc_emisor")
    if issuer is None or issuer in own_rucs or reading.value(QR_ISSUER) in own_rucs:
        return reading
    confirmed = replace(buyer, confidence=FULL_CONFIDENCE, flag=None)
    return replace(reading, fields={**reading.fields, "num_doc_adq": confirmed})


def confirm_own_dni(reading: Reading, owner_dni: str | None) -> Reading:
    """Trust the owner's DNI as the buyer of a boleta (D248).

    The DNI comes from a QR that the printed text does not contradict, or from OCR when it is
    tied to a buyer label. The issuer was read, and the boleta's ``tipo`` is not flagged. Only the
    buyer's flag and confidence change.
    """
    buyer = reading.fields.get("num_doc_adq")
    tipo = reading.fields.get("tipo")
    if owner_dni is None or buyer is None or buyer.value != owner_dni or buyer.flag != "inferred":
        return reading
    if tipo is None or tipo.value != _BOLETA or tipo.flag is not None:
        return reading
    if reading.value("ruc_emisor") is None or _contradicted(reading):
        return reading
    anchored = buyer.source == "ocr" and reading.value(BUYER_DNI_ANCHORED) == owner_dni
    if buyer.source != "qr" and not anchored:
        return reading
    confirmed = replace(buyer, confidence=FULL_CONFIDENCE, flag=None)
    return replace(reading, fields={**reading.fields, "num_doc_adq": confirmed})


def _contradicted(reading: Reading) -> bool:
    """Tell whether the printed total or date disputes the QR and neither confirms it (D248).

    Then the QR is likely another document's, such as a second receipt in the photo. A field
    both readers agree on keeps the OCR source with no flag; one only the QR gave proves nothing.
    """
    anchors = [reading.fields[name] for name in ("total", "fecha_emision") if name in reading.fields]
    agreed = any(field.source == "ocr" and field.flag is None for field in anchors)
    return not agreed and any(field.flag == "conflict" for field in anchors)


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
