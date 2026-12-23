"""Tests for telling the issuer from the buyer by our own RUCs (R-2.4, D199)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from invoicebot.extract.fields import BUYER_DNI_ANCHORED, ISSUER_NAME, QR_ISSUER, Field, Flag, Reading, Source
from invoicebot.extract.parties import confirm_own_buyer, confirm_own_dni, with_own_buyer

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
OWN = "20000000001"
WORK = "20000000002"
STORE = "20000000003"
DNI = "00000001"
OWN_RUCS = frozenset({OWN, WORK})


def _reading(issuer: str, buyer: str | None, buyer_type: str = "6") -> Reading:
    """Return a reading with the given issuer and buyer, each with its own confidence."""
    fields = {
        "ruc_emisor": Field(value=issuer, source="ocr", confidence=0.6),
        "tipo_doc_adq": Field(value=buyer_type, source="ocr", confidence=0.7),
        "total": Field(value="49.90", source="ocr", confidence=0.8),
    }
    if buyer is not None:
        fields["num_doc_adq"] = Field(value=buyer, source="ocr", confidence=0.4)
    return Reading(fields=fields, document_url="https://example.test/invoice")


def test_swaps_when_issuer_is_ours_and_buyer_is_not() -> None:
    """D199: our own RUC read as issuer becomes the buyer; each field keeps its confidence."""
    swapped = with_own_buyer(_reading(WORK, STORE), OWN_RUCS)

    assert swapped.value("ruc_emisor") == STORE
    assert swapped.value("num_doc_adq") == WORK
    assert swapped.fields["ruc_emisor"].confidence == 0.4
    assert swapped.fields["num_doc_adq"].confidence == 0.6


def test_issuer_not_ours_is_the_same_object() -> None:
    """D199: a reading whose issuer is not ours is returned as it is."""
    reading = _reading(STORE, WORK)

    assert with_own_buyer(reading, OWN_RUCS) is reading


def test_both_ours_is_unchanged() -> None:
    """D199: with both RUCs ours there is nothing to tell apart, so the reading is unchanged."""
    reading = _reading(OWN, WORK)

    assert with_own_buyer(reading, OWN_RUCS) == reading


def test_own_issuer_without_buyer_becomes_the_inferred_buyer() -> None:
    """D222: an own issuer with no buyer read is the buyer; the issuer and its name hint go."""
    reading = _reading(WORK, None)
    fields = {**reading.fields, ISSUER_NAME: Field(value="ACME", source="ocr", confidence=0.5)}

    result = with_own_buyer(replace(reading, fields=fields), OWN_RUCS)

    assert "ruc_emisor" not in result.fields
    assert ISSUER_NAME not in result.fields
    assert result.fields["num_doc_adq"] == Field(WORK, "ocr", 0.6, flag="inferred")
    assert result.fields["tipo_doc_adq"] == Field("6", "ocr", 0.6, flag="inferred")
    assert result.fields["total"] == reading.fields["total"]


def test_own_issuer_with_foreign_buyer_swaps() -> None:
    """D222: an own issuer with a foreign buyer still swaps, as D199 says."""
    swapped = with_own_buyer(_reading(WORK, STORE), OWN_RUCS)

    assert swapped.value("ruc_emisor") == STORE
    assert swapped.value("num_doc_adq") == WORK


def test_foreign_issuer_without_buyer_is_unchanged() -> None:
    """D222: a foreign issuer with no buyer read is left alone."""
    reading = _reading(STORE, None)

    assert with_own_buyer(reading, OWN_RUCS) == reading


def test_both_own_is_unchanged_by_the_inference() -> None:
    """D222: issuer and buyer both own do not trigger the inference."""
    reading = _reading(OWN, WORK)

    assert with_own_buyer(reading, OWN_RUCS) == reading


def test_other_fields_survive_a_swap() -> None:
    """D199: a swap moves only the two RUC fields; the rest and the document URL stay."""
    reading = _reading(WORK, STORE)
    swapped = with_own_buyer(reading, OWN_RUCS)

    assert swapped.fields["tipo_doc_adq"] == reading.fields["tipo_doc_adq"]
    assert swapped.fields["total"] == reading.fields["total"]
    assert swapped.document_url == reading.document_url


def _assert_own_issuer_became_buyer(result: Reading) -> None:
    """Check the D222 result: our RUC is the inferred buyer and the issuer is gone."""
    assert "ruc_emisor" not in result.fields
    assert ISSUER_NAME not in result.fields
    assert result.fields["num_doc_adq"] == Field(WORK, "ocr", 0.6, flag="inferred")
    assert result.fields["tipo_doc_adq"] == Field("6", "ocr", 0.6, flag="inferred")


def _with_issuer_name(reading: Reading) -> Reading:
    """Return the reading with an OCR issuer name hint."""
    fields = {**reading.fields, ISSUER_NAME: Field(value="ACME", source="ocr", confidence=0.5)}
    return replace(reading, fields=fields)


def test_own_issuer_with_dni_buyer_is_not_swapped() -> None:
    """R-2.4, D227: a DNI buyer is never the issuer; the own RUC becomes the inferred buyer."""
    reading = _with_issuer_name(_reading(WORK, DNI, buyer_type="1"))

    _assert_own_issuer_became_buyer(with_own_buyer(reading, OWN_RUCS))


def test_own_issuer_with_ruc_shaped_buyer_of_dni_type_is_not_swapped() -> None:
    """R-2.4, D227: a buyer typed as a DNI is not a RUC even when it has 11 digits."""
    reading = _with_issuer_name(_reading(WORK, STORE, buyer_type="1"))

    _assert_own_issuer_became_buyer(with_own_buyer(reading, OWN_RUCS))


def test_own_issuer_with_ruc_buyer_typed_6_swaps() -> None:
    """R-2.4, D227: a buyer RUC typed "6" is swapped as D199 says."""
    swapped = with_own_buyer(_reading(WORK, STORE, buyer_type="6"), OWN_RUCS)

    assert swapped.value("ruc_emisor") == STORE
    assert swapped.value("num_doc_adq") == WORK


def test_own_issuer_with_ruc_buyer_without_type_swaps() -> None:
    """R-2.4, D227: a buyer RUC with no type read is swapped."""
    reading = _reading(WORK, STORE)
    fields = {n: f for n, f in reading.fields.items() if n != "tipo_doc_adq"}

    swapped = with_own_buyer(replace(reading, fields=fields), OWN_RUCS)

    assert swapped.value("ruc_emisor") == STORE
    assert swapped.value("num_doc_adq") == WORK


def test_own_issuer_with_junk_buyer_is_not_swapped() -> None:
    """R-2.4, D227: a 12-character buyer with no type is not a RUC; D222 applies."""
    reading = _reading(WORK, "20000000003x")
    fields = {n: f for n, f in reading.fields.items() if n != "tipo_doc_adq"}
    fields[ISSUER_NAME] = Field(value="ACME", source="ocr", confidence=0.5)

    result = with_own_buyer(replace(reading, fields=fields), OWN_RUCS)

    assert "ruc_emisor" not in result.fields
    assert ISSUER_NAME not in result.fields
    assert result.value("num_doc_adq") == WORK
    assert result.fields["num_doc_adq"].flag == "inferred"
    assert result.fields["tipo_doc_adq"].value == "6"


def _bought(
    buyer: str | None,
    source: Source = "qr",
    flag: Flag | None = "inferred",
    issuer: str | None = STORE,
    qr_issuer: str | None = None,
) -> Reading:
    """Return a reading with a buyer read by ``source`` and the given issuer."""
    fields = {"total": Field(value="49.90", source="ocr", confidence=0.8)}
    if buyer is not None:
        confidence = 0.9 if source == "qr" else 0.4
        fields["num_doc_adq"] = Field(value=buyer, source=source, confidence=confidence, flag=flag)
    if issuer is not None:
        fields["ruc_emisor"] = Field(value=issuer, source="qr", confidence=0.9)
    if qr_issuer is not None:
        fields[QR_ISSUER] = Field(value=qr_issuer, source="qr", confidence=0.9)
    return Reading(fields=fields, document_url="https://example.test/invoice")


@pytest.mark.parametrize("buyer", [OWN, WORK])
def test_own_qr_buyer_is_confirmed(buyer: str) -> None:
    """D248: a QR buyer that is exactly our RUC loses its flag; nothing else changes."""
    reading = _bought(buyer)

    result = confirm_own_buyer(reading, OWN_RUCS)

    assert result.fields["num_doc_adq"] == Field(value=buyer, source="qr", confidence=1.0)
    assert {**result.fields, "num_doc_adq": reading.fields["num_doc_adq"]} == reading.fields
    assert result.document_url == reading.document_url


@pytest.mark.parametrize(
    "reading",
    [
        _bought(OWN, source="ocr", flag=None),
        _bought(OWN, source="ocr"),
        _bought(OWN, source="ocr", flag="conflict"),
        _bought(STORE, issuer=DNI),
        _bought(OWN, issuer=WORK),
        _bought(OWN, issuer=None),
        _bought(WORK, qr_issuer=OWN),
        _bought(None),
    ],
    ids=["ocr", "ocr-inferred", "conflict", "not-ours", "own-issuer", "no-issuer", "own-qr-issuer", "none"],
)
def test_other_buyers_are_left_as_read(reading: Reading) -> None:
    """D248: anything but our own RUC from a QR, with a foreign issuer, is unchanged."""
    assert confirm_own_buyer(reading, OWN_RUCS) is reading


def _boleta(
    source: Source = "ocr",
    flag: Flag | None = "inferred",
    hint: str | None = DNI,
    tipo: str = "03",
    tipo_flag: Flag | None = None,
) -> Reading:
    """Return a reading whose buyer is ``DNI``, with the anchored hint ``hint``."""
    fields = {
        "tipo": Field(value=tipo, source="ocr", confidence=0.9, flag=tipo_flag),
        "num_doc_adq": Field(value=DNI, source=source, confidence=0.4, flag=flag),
        "ruc_emisor": Field(value=STORE, source="ocr", confidence=0.9),
    }
    if hint is not None:
        fields[BUYER_DNI_ANCHORED] = Field(value=hint, source="ocr", confidence=0.4)
    return Reading(fields=fields, document_url=None)


@pytest.mark.parametrize("reading", [_boleta(), _boleta(source="qr", hint=None)], ids=["anchored-ocr", "qr"])
def test_owner_dni_on_a_boleta_is_confirmed(reading: Reading) -> None:
    """BR-R10, D248: the owner's DNI on a sure boleta loses its flag."""
    result = confirm_own_dni(reading, DNI)

    assert result.fields["num_doc_adq"].flag is None
    assert result.fields["num_doc_adq"].confidence == 1.0
    assert result.fields["tipo"] == reading.fields["tipo"]


@pytest.mark.parametrize(
    ("reading", "owner_dni"),
    [
        (_boleta(hint=None), DNI),
        (_boleta(hint="00000002"), DNI),
        (_boleta(tipo="01"), DNI),
        (_boleta(tipo_flag="inferred"), DNI),
        (_boleta(flag="conflict"), DNI),
        (_boleta(source="pdf"), DNI),
        (_boleta(), "00000002"),
        (_boleta(), None),
    ],
    ids=["no-hint", "other-hint", "factura", "doubted-tipo", "conflict", "pdf", "other-dni", "no-owner-dni"],
)
def test_other_dnis_are_left_as_read(reading: Reading, owner_dni: str | None) -> None:
    """D248: anything but the owner's own DNI, well read, on a sure boleta is unchanged."""
    assert confirm_own_dni(reading, owner_dni) is reading


def _disputed(reading: Reading, *names: str) -> Reading:
    """Return ``reading`` with total and date, those in ``names`` flagged ``conflict``."""
    extra = {
        name: Field(value="1", source="ocr", confidence=0.9, flag="conflict" if name in names else None)
        for name in ("total", "fecha_emision")
    }
    return replace(reading, fields={**reading.fields, **extra})


def test_a_contradicted_qr_confirms_no_buyer() -> None:
    """D248: a QR disagreeing on total and date may be another document's."""
    ruc = _disputed(_bought(OWN), "total", "fecha_emision")
    dni = _disputed(_boleta(source="qr", hint=None), "total", "fecha_emision")

    assert confirm_own_buyer(ruc, OWN_RUCS) is ruc
    assert confirm_own_dni(dni, DNI) is dni


def test_one_disputed_field_still_confirms_the_buyer() -> None:
    """D248: one disputed anchor is a misread, not another document."""
    result = confirm_own_buyer(_disputed(_bought(OWN), "total"), OWN_RUCS)

    assert result.fields["num_doc_adq"].flag is None


def test_owner_dni_without_an_issuer_is_left_as_read() -> None:
    """D248: the DNI is not trusted on a reading with no issuer."""
    reading = _boleta()
    reading = replace(reading, fields={n: f for n, f in reading.fields.items() if n != "ruc_emisor"})

    assert confirm_own_dni(reading, DNI) is reading
