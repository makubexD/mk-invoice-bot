"""Tests for telling the issuer from the buyer by our own RUCs (R-2.4, D199)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from urllib.parse import urlencode

import pytest

from invoicebot.extract.corroborate import corroborate
from invoicebot.extract.fields import (
    BUYER_DNI_ANCHORED,
    ISSUER_NAME,
    QR_DISPUTED,
    QR_ISSUER,
    UNCHECKED_BUYER_RUC,
    Field,
    Flag,
    Reading,
    Source,
    without_hints,
)
from invoicebot.extract.merge import merge
from invoicebot.extract.parties import (
    confirm_own_buyer,
    confirm_own_dni,
    confirm_printed_own_buyer,
    with_own_buyer,
)
from invoicebot.extract.qr_payload import parse_qr_payload, with_url_trust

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


PRINTED_TOTAL = "49.90"
PRINTED_DATE = "2026-01-15"
OTHER_TOTAL = "33.00"
OTHER_DATE = "2026-01-02"


def _scanned(
    query: dict[str, str],
    printed: tuple[str, ...] = ("total", "fecha_emision"),
    source: Source = "ocr",
    buyer: str = OWN,
) -> Reading:
    """Return the merge of a print of the ``printed`` fields with an untrusted link QR of ``query``."""
    values = {"total": PRINTED_TOTAL, "fecha_emision": PRINTED_DATE}
    fields = {name: Field(value=values[name], source=source, confidence=0.9) for name in printed}
    fields["ruc_emisor"] = Field(value=STORE, source=source, confidence=0.9)
    fields["tipo"] = Field(value="03", source=source, confidence=0.9)
    link = f"https://example.test/i?{urlencode({'client_number': buyer, **query})}"
    qr = parse_qr_payload(link)
    assert qr is not None
    return merge(Reading(fields=fields, document_url=None), with_url_trust(qr, frozenset()))


@pytest.mark.parametrize(
    "reading",
    [
        _scanned({"total": OTHER_TOTAL, "issue_date": OTHER_DATE}),
        _scanned({"total": OTHER_TOTAL}),
        _scanned({"issue_date": OTHER_DATE}),
        _scanned({"total": OTHER_TOTAL}, printed=("total",), source="pdf"),
    ],
    ids=["both", "total-only", "date-only", "pdf"],
)
def test_a_disputed_qr_confirms_no_buyer(reading: Reading) -> None:
    """D248: a QR the print disputes, with nothing agreeing, may be another document's."""
    assert confirm_own_buyer(reading, OWN_RUCS) is reading


def test_a_disputed_qr_confirms_no_qr_dni() -> None:
    """D248: the dispute holds back the QR's own DNI too."""
    scanned = _scanned({"total": OTHER_TOTAL}, buyer=DNI)

    assert confirm_own_dni(scanned, DNI) is scanned


def test_the_dispute_survives_corroboration() -> None:
    """D248: the corroboration pass keeps the dispute ``merge`` recorded."""
    reading = corroborate(_scanned({"total": OTHER_TOTAL}), (Decimal("0.18"),))

    assert confirm_own_buyer(reading, OWN_RUCS) is reading


def _with_printed_ruc(reading: Reading, ruc: str) -> Reading:
    """Return ``reading`` with a printed buyer RUC that failed its check digit."""
    hint = Field(value=ruc, source="ocr", confidence=0.9)
    return replace(reading, fields={**reading.fields, UNCHECKED_BUYER_RUC: hint})


def test_another_printed_buyer_ruc_holds_back_the_qr_buyer() -> None:
    """D248: the paper is made out to someone else, though that RUC was misread."""
    reading = _with_printed_ruc(_bought(OWN), "20999999999")

    assert confirm_own_buyer(reading, OWN_RUCS) is reading


def test_a_misread_of_our_own_ruc_still_confirms_the_qr_buyer() -> None:
    """D248: a printed RUC one digit off ours is our own, misread."""
    result = confirm_own_buyer(_with_printed_ruc(_bought(OWN), "20000000009"), OWN_RUCS)

    assert result.fields["num_doc_adq"].flag is None


def test_a_printed_buyer_ruc_holds_back_the_qr_dni() -> None:
    """D248: a boleta naming a RUC, even misread, is not surely the owner's."""
    reading = _with_printed_ruc(_boleta(source="qr", hint=None), "20999999999")

    assert confirm_own_dni(reading, DNI) is reading


def test_the_dispute_is_never_stored() -> None:
    """D248: the dispute is a hint the pipeline drops."""
    assert QR_DISPUTED not in without_hints(_scanned({"total": OTHER_TOTAL})).fields


def test_a_disputed_qr_confirms_no_anchored_dni() -> None:
    """D248: the dispute also holds back the OCR DNI tied to a buyer label."""
    scanned = _scanned({"total": OTHER_TOTAL})
    reading = replace(scanned, fields={**scanned.fields, **_boleta().fields})

    assert confirm_own_dni(reading, DNI) is reading


@pytest.mark.parametrize(
    "reading",
    [
        _scanned({"total": OTHER_TOTAL, "issue_date": PRINTED_DATE}),
        _scanned({"total": PRINTED_TOTAL, "issue_date": OTHER_DATE}, source="pdf"),
        _scanned({"total": OTHER_TOTAL}, printed=("fecha_emision",)),
    ],
    ids=["one-agrees", "pdf-one-agrees", "anchor-not-printed"],
)
def test_an_undisputed_qr_confirms_the_buyer(reading: Reading) -> None:
    """D248: one agreeing anchor, or none shared, leaves the QR buyer trusted."""
    result = confirm_own_buyer(reading, OWN_RUCS)

    assert result.fields["num_doc_adq"].flag is None


def test_owner_dni_without_an_issuer_is_left_as_read() -> None:
    """D248: the DNI is not trusted on a reading with no issuer."""
    reading = _boleta()
    reading = replace(reading, fields={n: f for n, f in reading.fields.items() if n != "ruc_emisor"})

    assert confirm_own_dni(reading, DNI) is reading


def _printed(
    buyer: str = OWN, flag: Flag | None = None, qr_issuer: str | None = STORE, source: Source = "ocr"
) -> Reading:
    """Return a reading whose buyer was read at 0.4 beside the issuer the QR names (``qr_issuer``)."""
    return _bought(buyer, source=source, flag=flag, qr_issuer=qr_issuer)


@pytest.mark.parametrize("buyer", [OWN, WORK])
def test_own_printed_buyer_beside_the_qr_issuer_is_confirmed(buyer: str) -> None:
    """BR-R04, D277: our own RUC read by OCR at low confidence is trusted when the QR names the issuer."""
    reading = _printed(buyer)

    result = confirm_printed_own_buyer(reading, OWN_RUCS, frozenset({buyer, STORE}))

    assert result.fields["num_doc_adq"] == Field(value=buyer, source="ocr", confidence=1.0)
    assert {**result.fields, "num_doc_adq": reading.fields["num_doc_adq"]} == reading.fields


def _with_field(reading: Reading, name: str, field: Field) -> Reading:
    """Return ``reading`` with ``field`` as ``name``."""
    return replace(reading, fields={**reading.fields, name: field})


@pytest.mark.parametrize(
    "reading",
    [
        _printed("20000000004"),
        _printed(flag="inferred"),
        _printed(flag="conflict"),
        _printed(source="padron"),
        _printed(qr_issuer=None),
        _printed(qr_issuer="20000000004"),
        _bought(OWN, source="ocr", flag=None, issuer=None, qr_issuer=STORE),
        _bought(OWN, source="ocr", flag=None, issuer=WORK, qr_issuer=WORK),
        _with_field(_printed(), QR_ISSUER, Field(STORE, "qr", 0.0, flag="inferred")),
        _with_field(_printed(), QR_DISPUTED, Field("true", "qr", 1.0)),
        _with_field(_printed(), "tipo_doc_adq", Field("1", "qr", 1.0)),
        _bought(None, issuer=STORE, qr_issuer=STORE),
    ],
    ids=[
        "not-ours",
        "repaired",
        "conflict",
        "not-ocr",
        "no-qr-issuer",
        "other-qr-issuer",
        "no-issuer",
        "own-issuer",
        "inferred-qr-issuer",
        "disputed-qr",
        "qr-says-dni",
        "no-buyer",
    ],
)
def test_other_printed_buyers_are_still_asked(reading: Reading) -> None:
    """BR-R04, D277: without every proof, the printed buyer keeps its flag and confidence."""
    assert confirm_printed_own_buyer(reading, OWN_RUCS, frozenset()) is reading


@pytest.mark.parametrize("third", [WORK, "20000000004"], ids=["our-other-company", "a-stranger"])
def test_a_third_ruc_in_any_read_is_still_asked(third: str) -> None:
    """BR-R04, D277: a pass that read a RUC of neither party may have read the real buyer's."""
    reading = _printed(OWN)

    assert confirm_printed_own_buyer(reading, OWN_RUCS, frozenset({OWN, STORE, third})) is reading


@pytest.mark.parametrize(("qr_flag", "flag"), [(None, "conflict"), ("inferred", None)])
def test_a_swap_against_the_qr_issuer_is_flagged(qr_flag: Flag | None, flag: Flag | None) -> None:
    """BR-R04, D277: our RUC moved to the buyer is in doubt when a sure QR names it as the issuer."""
    reading = _with_field(_reading(WORK, STORE), QR_ISSUER, Field(WORK, "qr", 1.0, flag=qr_flag))

    swapped = with_own_buyer(reading, OWN_RUCS)

    assert swapped.fields["num_doc_adq"] == Field(WORK, "ocr", 0.6, flag=flag)
    assert swapped.value("ruc_emisor") == STORE
