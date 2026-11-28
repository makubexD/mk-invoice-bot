"""Tests for the padrón's razón social and its issuer confirmation (R-2.5, D216)."""

from __future__ import annotations

from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading, Source
from invoicebot.extract.padron import squash_name, with_padron

RUC = "20123456789"
PADRON_NAME = "RESTAURANT EL CANGREJO DORADO S.A.C."
HINT = "RESTAURANT EL CANGREJO DORADO SAC"
LOW = 0.6


def _reading(*, hint: str | None = HINT, source: Source = "ocr", flag: str | None = None) -> Reading:
    fields = {"ruc_emisor": Field(RUC, source, LOW, flag)}
    if hint is not None:
        fields["nombre_emisor"] = Field(hint, "ocr", 0.8)
    return Reading(fields=fields, document_url=None)


def test_padron_name_confirms_issuer_with_other_suffix_spelling() -> None:
    """D216: a hint matching the padrón name despite a different legal suffix confirms the RUC."""
    result = with_padron(_reading(hint="RESTAURANT EL CANGREJO DORADO SAC", flag="inferred"), PADRON_NAME)
    assert result.fields["ruc_emisor"].confidence == FULL_CONFIDENCE
    assert result.fields["razon_social"] == Field(PADRON_NAME, "padron", FULL_CONFIDENCE)


def test_hint_with_extra_text_still_confirms() -> None:
    """D216: the padrón name is found as a window inside a longer hint."""
    result = with_padron(_reading(hint="BOLETA " + HINT + " AV LIMA 123"), PADRON_NAME)
    assert result.fields["ruc_emisor"].confidence == FULL_CONFIDENCE


def test_unrelated_hint_leaves_issuer_unchanged() -> None:
    """D216: an unrelated hint does not confirm the RUC."""
    reading = _reading(hint="FERRETERIA LOS ANDES SRL")
    assert with_padron(reading, PADRON_NAME).fields["ruc_emisor"] == reading.fields["ruc_emisor"]


def test_no_hint_leaves_issuer_unchanged() -> None:
    """D216: without a name hint the RUC is unchanged and the name still comes from the padrón."""
    reading = _reading(hint=None)
    result = with_padron(reading, PADRON_NAME)
    assert result.fields["ruc_emisor"] == reading.fields["ruc_emisor"]
    assert result.value("razon_social") == PADRON_NAME


def test_qr_issuer_leaves_issuer_unchanged() -> None:
    """D216: only an OCR-read RUC is confirmed; a QR one keeps its own confidence."""
    reading = _reading(source="qr")
    assert with_padron(reading, PADRON_NAME).fields["ruc_emisor"] == reading.fields["ruc_emisor"]


def test_no_padron_row_returns_reading_unchanged() -> None:
    """R-2.5: a missing padrón name leaves the reading as it was."""
    reading = _reading()
    assert with_padron(reading, None) == reading


def test_squash_name_folds_accents_and_punctuation() -> None:
    """D213: squashing upper-cases, folds Ñ and drops all but A-Z0-9."""
    assert squash_name("Peña & Co. S.A.C.") == "PENACOSAC"
