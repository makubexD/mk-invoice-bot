"""Combine readings of one document into the reading the pipeline carries.

Two jobs. ``merge`` joins the OCR and QR readings (D81): OCR is the primary reading and the QR
confirms it. An OCR issuer and buyer that the QR shows crossed swap back first (D227, D277).
A field both readers give with the same value reaches full confidence, a field they
disagree on takes the QR's field unless the QR is contradicted or the field is ``inferred``, and
then keeps the OCR value flagged ``conflict`` (D210, D211, D217), and a field only one reader gives
keeps that reader's confidence and flag (R-2.6). ``best_of_reads`` takes each required field, and
each other amount, from the best of several OCR reads of the same document, by confidence (D200, D212, D216).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from invoicebot.extract.confirm import CONFLICT
from invoicebot.extract.fields import (
    AMOUNT_FIELDS,
    BUYER_NAME,
    FULL_CONFIDENCE,
    ISSUER_NAME,
    QR_DISPUTED,
    QR_ISSUER,
    REQUIRED,
    UNCHECKED_BUYER_RUC,
    Field,
    Reading,
    finite_decimal,
)


def merge(ocr: Reading | None, qr: Reading | None) -> Reading:
    """Return the OCR and QR readings merged into one (D81, R-2.6).

    ``document_url`` is the QR's when it carries one, else the OCR's, and ``printed_url``
    and ``url_strip`` are always the OCR's, the only reader that reads the address printed
    on the ticket. Fields are ordered OCR first, then the ones only the QR has. An OCR issuer and
    buyer that the QR shows crossed are swapped before the merge (D227, D277). The QR's
    issuer is also kept as the ``QR_ISSUER`` hint (BR-E12), and ``QR_DISPUTED`` marks a QR the
    printed total or date disputes (D248).
    """
    if qr is None:
        return Reading(fields={}, document_url=None) if ocr is None else ocr
    merged = qr if ocr is None else _combined(ocr, qr)
    if (issuer := qr.fields.get("ruc_emisor")) is None:
        return merged
    return replace(merged, fields={**merged.fields, QR_ISSUER: issuer})


def _combined(ocr: Reading, qr: Reading) -> Reading:
    """Return the two readings' fields and addresses joined (D81, D227)."""
    ocr = _with_qr_roles(ocr, qr)
    qr_wins = not _contradicts(ocr, qr)
    fields = {
        name: ocr_field
        if (qr_field := qr.fields.get(name)) is None
        else _merged_field(name, ocr_field, qr_field, qr_wins)
        for name, ocr_field in ocr.fields.items()
    }
    for name, qr_field in qr.fields.items():
        if name not in fields:
            fields[name] = qr_field
    if _print_disputes(ocr, qr):
        fields[QR_DISPUTED] = Field(value="true", source="qr", confidence=FULL_CONFIDENCE)
    return Reading(
        fields=fields,
        document_url=qr.document_url if qr.document_url is not None else ocr.document_url,
        printed_url=ocr.printed_url,
        url_strip=ocr.url_strip,
    )


def _with_qr_roles(ocr: Reading, qr: Reading) -> Reading:
    """Return ``ocr`` with its issuer and buyer RUCs swapped when the QR shows them crossed (D199, D227).

    The swap needs the OCR to give both RUCs, the two to differ, and its buyer to be the QR's issuer. A
    QR that also gives a buyer must name the OCR's issuer there; one that gives none proves the
    crossing by its issuer alone (D277). Otherwise ``ocr`` itself comes back. Each field keeps its
    source, confidence and flag; the issuer name hint, read beside what was really the buyer, is dropped.
    """
    ocr_issuer, ocr_buyer = ocr.fields.get("ruc_emisor"), ocr.fields.get("num_doc_adq")
    qr_issuer, qr_buyer = qr.fields.get("ruc_emisor"), qr.fields.get("num_doc_adq")
    if ocr_issuer is None or ocr_buyer is None or qr_issuer is None:
        return ocr
    issuer, buyer = ocr_issuer.value.strip(), ocr_buyer.value.strip()
    if issuer == buyer or buyer != qr_issuer.value.strip():
        return ocr
    if qr_buyer is not None and issuer != qr_buyer.value.strip():
        return ocr
    swapped = {name: field for name, field in ocr.fields.items() if name != ISSUER_NAME}
    swapped.update({"ruc_emisor": ocr_buyer, "num_doc_adq": ocr_issuer})
    return replace(ocr, fields=swapped)


#: Fields that show whether the QR belongs to the invoice the OCR read (D210, D211).
ANCHOR_FIELDS = ("ruc_emisor", "total", "fecha_emision")


def qr_corroborated(ocr: Reading, qr: Reading) -> bool:
    """Return whether ``merge`` would let the QR decide the fields it disagrees on (D210, D211, D227)."""
    return not _contradicts(_with_qr_roles(ocr, qr), qr)


def _contradicts(ocr: Reading, qr: Reading) -> bool:
    """Return whether the readers share a deciding anchor the QR did not infer and agree on none (D211, D227).

    A single agreeing anchor shows the QR is this invoice's (D210); with no shared anchor there is
    no evidence against it, so it is not contradicted. ``ruc_emisor`` is the same on every ticket of a
    store, so it decides only when it is the one shared anchor; beside a shared ``total`` or
    ``fecha_emision``, one of those must agree.
    """
    shared = [
        (name, ocr_field.value, qr_field.value)
        for name in ANCHOR_FIELDS
        if (ocr_field := ocr.fields.get(name)) is not None
        and (qr_field := qr.fields.get(name)) is not None
        and qr_field.flag != "inferred"
    ]
    deciding = [anchor for anchor in shared if anchor[0] != "ruc_emisor"] or shared
    return bool(deciding) and not any(same_value(*anchor) for anchor in deciding)


def _print_disputes(ocr: Reading, qr: Reading) -> bool:
    """Return whether a total or date both readers give differs and none of the two agrees (D248).

    Unlike ``_contradicts`` this counts an ``inferred`` QR field: it decides only whether the QR's
    buyer may be trusted, never which value wins.
    """
    agreed = [
        same_value(name, ocr_field.value, qr_field.value)
        for name in ("total", "fecha_emision")
        if (ocr_field := ocr.fields.get(name)) is not None and (qr_field := qr.fields.get(name)) is not None
    ]
    return bool(agreed) and not any(agreed)


def _merged_field(name: str, ocr_field: Field, qr_field: Field, qr_wins: bool) -> Field:
    """Return the merged field: confirmed, the QR's when it is not contradicted, or a conflict (D81, D211).

    When both readers inferred the field, their agreement is not independent evidence: it stays
    ``inferred`` at the OCR confidence rather than reaching full confidence. An ``inferred`` QR
    field that disagrees leaves the OCR value flagged ``conflict`` (D217).
    """
    if same_value(name, ocr_field.value, qr_field.value):
        if ocr_field.flag == "inferred" and qr_field.flag == "inferred":
            return ocr_field
        return replace(ocr_field, confidence=FULL_CONFIDENCE, flag=None)
    return qr_field if qr_wins and qr_field.flag != "inferred" else replace(ocr_field, flag="conflict")


def same_value(name: str, ocr_value: str, qr_value: str) -> bool:
    """Return whether both values are equal after the field's own normalisation (D81).

    An amount compares as a ``Decimal`` and a date as a ``date``; when either value does not
    parse that way, the two compare as stripped upper-case text.
    """
    if name in AMOUNT_FIELDS:
        ocr_amount, qr_amount = finite_decimal(ocr_value), finite_decimal(qr_value)
        if ocr_amount is not None and qr_amount is not None:
            return ocr_amount == qr_amount
    elif name == "fecha_emision":
        ocr_date, qr_date = _iso_date(ocr_value), _iso_date(qr_value)
        if ocr_date is not None and qr_date is not None:
            return ocr_date == qr_date
    return ocr_value.strip().upper() == qr_value.strip().upper()


def _iso_date(text: str) -> date | None:
    """Return ``text`` as a date, or ``None`` when it is not an ISO date."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


#: The invoice number's two parts, taken together from one read or not at all (D200, D212).
SERIE_NUMERO = ("serie", "numero")

#: The buyer hints, carried only without a buyer RUC (D213).
_BUYER_HINTS = (UNCHECKED_BUYER_RUC, BUYER_NAME)
#: The buyer's document type, dropped with a brought buyer that has none (D217).
_BUYER_TYPE = "tipo_doc_adq"
#: A buyer moves with its document type, so a rule on ``tipo_doc_adq`` still sees it.
_BUYER = ("num_doc_adq", _BUYER_TYPE)

#: The fields whose disagreement between passes is flagged; a pair is compared as one (D216).
_DISAGREEMENT_GROUPS = (("tipo",), ("fecha_emision",), ("total",), SERIE_NUMERO)

#: The score of a read that lacks a field (or half a pair): lower than any confidence.
_MISSING = (-1, -1.0)
#: A value OCR printed outranks one it repaired or inferred, whatever their confidences (D212).
_PRINTED, _INFERRED = 1, 0
#: The amounts besides ``total`` (a required field): each takes its best read on its own (D216).
_OTHER_AMOUNTS = tuple(sorted(AMOUNT_FIELDS - set(REQUIRED)))


def best_of_reads(
    kept: Reading, others: Sequence[Reading], qr_names: frozenset[str] = frozenset()
) -> Reading:
    """Return ``kept`` with each required field and amount replaced by the best read of it (D200, D212, D216).

    Each required field and each amount in ``AMOUNT_FIELDS`` (``base``, ``igv``, ``service_charge``,
    ``icbper``, ``discounts``, each on its own) comes from the read that gives it at the highest
    confidence among ``kept`` and ``others``; a tie keeps ``kept``'s, then the earlier read's, and a
    missing field scores lower than any confidence. ``serie`` and ``numero`` move together from one read,
    scored by the lower of their two confidences; a read with only one of them has no pair and never
    splits one. A field named in ``qr_names`` (the names of the trusted QR fields) is never taken, so the
    QR value is the one the merge keeps, and the pair is not taken when the QR has either part. A
    ``ruc_emisor`` from another read that equals ``kept``'s buyer ``num_doc_adq`` is skipped, and a
    ``ruc_emisor`` taken from another read brings that read's ``num_doc_adq`` and its ``tipo_doc_adq``,
    or none (D217), when neither ``kept`` nor the QR has a buyer, so D199 can still swap them. Fields
    outside ``REQUIRED``, the amounts and the URLs stay ``kept``'s; taken fields replace in place, and
    with nothing better ``kept`` itself is returned. The buyer hints (``num_doc_adq_unchecked``,
    ``nombre_adq``) are each taken from their highest-confidence read (a tie keeps ``kept``'s) when the
    result, or the QR, has no ``num_doc_adq``; otherwise neither hint is carried (D213). The issuer name
    hint (``nombre_emisor``) follows ``ruc_emisor``: it comes from the read the RUC is taken from, and is
    dropped when that read has none (D216). The pair is decided first, and when the result has an OCR
    ``serie`` another read's ``tipo`` is a candidate only if that read gives the same ``serie`` (D227).
    Agreement never confirms a field, but a disagreement is flagged: when the result's ``tipo``,
    ``fecha_emision``, ``total`` or ``serie``/``numero`` pair came from OCR and any read gives it
    another value (``same_value``; a pair compares as one, and only a read with both parts counts),
    the field, or both pair fields, get flag ``conflict`` unless already flagged. A field named in
    ``qr_names`` and ``ruc_emisor`` (the padron confirms it, D212) are never flagged (D216).
    """
    taken: dict[str, Field] = {}
    dropped: set[str] = set()
    issuer_read = kept
    singles = [name for name in (*REQUIRED, *_OTHER_AMOUNTS) if name not in SERIE_NUMERO]
    groups = [SERIE_NUMERO] + [(name,) for name in singles]
    buyer = kept.value("num_doc_adq")
    for names in groups:
        if qr_names.isdisjoint(names):
            serie = None if "serie" in qr_names else taken.get("serie", kept.fields.get("serie"))
            read = _best_read(names, kept, _candidates(names, others, serie), buyer)
            if read is not kept:
                taken.update({name: read.fields[name] for name in names})
                if names == ("ruc_emisor",):
                    issuer_read = read
                brings_buyer = names == ("ruc_emisor",) and buyer is None and "num_doc_adq" not in qr_names
                if brings_buyer and read.value("num_doc_adq") is not None:
                    taken.update({name: read.fields[name] for name in _BUYER if name in read.fields})
                    if _BUYER_TYPE not in read.fields:
                        dropped.add(_BUYER_TYPE)
    fields = {name: field for name, field in {**kept.fields, **taken}.items() if name not in dropped}
    fields = _with_buyer_hints(fields, kept, others, "num_doc_adq" in qr_names)
    fields = _flag_disagreements(fields, [kept, *others], qr_names)
    if issuer_read is not kept:
        fields.pop(ISSUER_NAME, None)
        if ISSUER_NAME in issuer_read.fields:
            fields[ISSUER_NAME] = issuer_read.fields[ISSUER_NAME]
    if fields == kept.fields:
        return kept
    return replace(kept, fields=fields)


def _candidates(names: tuple[str, ...], others: Sequence[Reading], serie: Field | None) -> Sequence[Reading]:
    """Return the reads that may supply ``names``; for ``tipo``, those with the result's ``serie`` (D227)."""
    if names != ("tipo",) or serie is None:
        return others
    return [
        read
        for read in others
        if (field := read.fields.get("serie")) and same_value("serie", serie.value, field.value)
    ]


def _flag_disagreements(
    fields: dict[str, Field], reads: Sequence[Reading], qr_names: frozenset[str]
) -> dict[str, Field]:
    """Return ``fields`` with ``conflict`` on each OCR value that another read gives differently (D216)."""
    flagged = dict(fields)
    for names in _DISAGREEMENT_GROUPS:
        if qr_names.isdisjoint(names) and _disagrees(names, fields, reads):
            for name in names:
                if flagged[name].flag is None:
                    flagged[name] = replace(flagged[name], flag=CONFLICT)
    return flagged


def _disagrees(names: tuple[str, ...], fields: dict[str, Field], reads: Sequence[Reading]) -> bool:
    """Return whether a read with all of ``names`` differs from the OCR value ``fields`` holds for them."""
    if not all(name in fields and fields[name].source == "ocr" for name in names):
        return False
    return any(
        not all(same_value(name, fields[name].value, read.fields[name].value) for name in names)
        for read in reads
        if all(read.value(name) is not None for name in names)
    )


def _with_buyer_hints(
    fields: dict[str, Field], kept: Reading, others: Sequence[Reading], qr_has_buyer: bool
) -> dict[str, Field]:
    """Return ``fields`` with the buyer hints dropped, or taken from their best read (D213)."""
    without_hints = {name: field for name, field in fields.items() if name not in _BUYER_HINTS}
    if "num_doc_adq" in fields or qr_has_buyer:
        return without_hints
    for name in _BUYER_HINTS:
        read = _best_read((name,), kept, others, None)
        if read.value(name) is not None:
            without_hints[name] = read.fields[name]
    return without_hints


def _best_read(
    names: tuple[str, ...], kept: Reading, others: Sequence[Reading], buyer: str | None
) -> Reading:
    """Return the read scoring highest on ``names``, ``kept`` unless another is strictly better (D212).

    A ``ruc_emisor`` equal to ``buyer`` is not a candidate from another read (D199), and a printed
    ``ruc_emisor`` in ``kept`` is never replaced: only a missing or repaired one is.
    """
    best, best_score = kept, _score(names, kept)
    if names == ("ruc_emisor",) and best_score[0] == _PRINTED:
        # A printed issuer is kept: another pass's RUC may be the buyer's (own) RUC read as the issuer.
        return kept
    for other in others:
        if names == ("ruc_emisor",) and other.value("ruc_emisor") == buyer:
            continue
        if (score := _score(names, other)) > best_score:
            best, best_score = other, score
    return best


def _score(names: tuple[str, ...], read: Reading) -> tuple[int, float]:
    """Return how ``read`` ranks on ``names``: printed before inferred, then the lowest confidence.

    ``_MISSING`` when one of ``names`` is absent, so a repaired RUC never displaces a printed one (D212).
    """
    if any(read.value(name) is None for name in names):
        return _MISSING
    fields = [read.fields[name] for name in names]
    rank = _INFERRED if any(field.flag == "inferred" for field in fields) else _PRINTED
    return rank, min(field.confidence for field in fields)
