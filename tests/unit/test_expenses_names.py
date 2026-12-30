"""R-G8, R-G10, R-G14, R-G15, R-G17, R-G22, R-G59: numbers, folder names, concepts, dates and money texts."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.names import (
    InvoiceState,
    ParsedConcept,
    clean_issuer_name,
    clean_label,
    clean_short_name,
    concept,
    date_text,
    doc_key,
    doc_text,
    fold_name,
    folder_key,
    folder_name,
    has_oversized_prefix,
    invoice_file_name,
    linked_concept,
    money,
    month_of,
    nn_prefix,
    nn_text,
    number_query,
    number_text,
    parse_concept,
    parse_date_text,
    photo_file_name,
    proof_file_name,
    short_name_of,
    tip_mark,
)

TODAY = date(2026, 11, 30)


@pytest.mark.parametrize(("nn", "text"), [(7, "07"), (14, "14"), (100, "100")])
def test_nn_text_has_two_digits_or_three_past_99(nn: int, text: str) -> None:
    """R-G8: the payee number is padded to two digits."""
    assert nn_text(nn) == text


def test_number_text_names_the_year_month_and_number() -> None:
    """R-G10: the expense number reads G-year-month-n."""
    assert number_text(2026, 11, 14) == "G-2026-11-14"
    assert number_text(2026, 11, 1) == "G-2026-11-01"
    assert number_text(2026, 11, 100) == "G-2026-11-100"


def test_folder_name_cleans_the_short_name() -> None:
    """R-G8: slashes become dashes, spaces collapse and the ends are trimmed; control characters go."""
    assert folder_name(14, "  Grifo  Sur/Norte ") == "14_Grifo Sur-Norte"
    assert folder_name(3, "A\\B\x00\tC") == "03_A-BC"


def test_folder_name_carries_a_label_before_the_short_name() -> None:
    """R-G9: with a category's label the folder is number, label, short name."""
    assert folder_name(13, "Pan del Sur", "Comida") == "13_Comida_Pan del Sur"
    assert folder_name(13, "Pan del Sur", " Co/mi  da ") == "13_Co-mi da_Pan del Sur"


@pytest.mark.parametrize("label", ["", "   ", "\t"], ids=["empty", "spaces", "control"])
def test_folder_name_without_a_label_is_number_and_short_name(label: str) -> None:
    """R-G9: a label with nothing left adds nothing, as no label does."""
    assert folder_name(14, "Grifo Sur") == "14_Grifo Sur"
    assert folder_name(14, "Grifo Sur", label) == "14_Grifo Sur"


def test_a_labelled_folder_name_reads_back_as_any_other() -> None:
    """R-G9: the number is read as before and the label is part of the name that follows it."""
    name = folder_name(13, "Pan del Sur", "Comida")

    assert short_name_of(name) == "Comida_Pan del Sur"
    assert nn_prefix(name) == 13
    parsed = parse_concept(concept(name, "filed", "F001-123"))
    assert parsed == ParsedConcept(13, "Comida_Pan del Sur", "F001-123")


def test_short_name_of_is_the_part_after_the_first_underscore() -> None:
    """R-G8: the folder name's tail is the short name, even when it holds underscores."""
    assert short_name_of("14_Grifo Sur") == "Grifo Sur"
    assert short_name_of("14_Grifo_Sur") == "Grifo_Sur"


@pytest.mark.parametrize(("name", "expected"), [("03_Otro", 3), ("7_x", 7), ("Otro", None), ("1234_x", None)])
def test_nn_prefix_reads_one_to_three_digits(name: str, expected: int | None) -> None:
    """R-G8: hand-made folders may use one digit; four digits or none is not a number."""
    assert nn_prefix(name) == expected


@pytest.mark.parametrize(
    ("state", "doc", "expected"),
    [
        ("missing", None, "(14_Grifo Sur) -- FACTURA PENDIENTE"),
        ("filed", "F001-123", "(14_Grifo Sur) -- F001-123"),
        ("not_applicable", None, "(14_Grifo Sur) -- SIN FACTURA"),
    ],
)
def test_concept_follows_the_invoice_state(state: InvoiceState, doc: str | None, expected: str) -> None:
    """R-G15: the book concept names the document, or says it is pending or not applicable."""
    assert concept("14_Grifo Sur", state, doc) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(14_GRIFO SUR) -- f001 - 123", ParsedConcept(14, "GRIFO SUR", "F001-123")),
        ("(3_Peaje) ", ParsedConcept(3, "Peaje", None)),
        ("(3_Peaje) -- ", ParsedConcept(3, "Peaje", None)),
        ("ITF", None),
    ],
)
def test_parse_concept_reads_the_parts_back(text: str, expected: ParsedConcept | None) -> None:
    """R-G17: the document loses its spaces and is capitalised; a text that is no concept gives None."""
    assert parse_concept(text) == expected


def test_date_text_pads_day_and_month() -> None:
    """R-G17: dates read dd/mm/yyyy."""
    assert date_text(date(2026, 11, 4)) == "04/11/2026"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("4/11/2026", date(2026, 11, 4)), ("04/11/2026", date(2026, 11, 4)), ("31/02/2026", None), ("x", None)],
)
def test_parse_date_text_reads_real_dates_only(text: str, expected: date | None) -> None:
    """R-G17: d/m/yyyy and dd/mm/yyyy parse; an impossible date does not."""
    assert parse_date_text(text) == expected


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [(Decimal(1200), "PEN", "S/ 1,200.00"), (Decimal("12.5"), "USD", "USD 12.50")],
)
def test_money_has_the_symbol_thousands_and_two_decimals(
    amount: Decimal, currency: str, expected: str
) -> None:
    """Spec §4: S/ for soles, USD for dollars, two decimals."""
    assert money(amount, currency) == expected


def test_document_and_file_names() -> None:
    """R-G14: the document number joins serie and number; the files carry their kind and number."""
    assert doc_text("F001", "123") == "F001-123"
    assert invoice_file_name("Factura", "F001-123") == "Factura_F001-123.pdf"
    assert invoice_file_name("Boleta", "B001-9") == "Boleta_B001-9.pdf"
    assert proof_file_name(1, "jpg") == "Pago_01.jpg"


def test_photo_file_name_counts_from_the_second_photo() -> None:
    """R-G10, E-D882: ``Foto_<document>.jpg``, then ``_2`` and ``_3``, not the ``_02`` of other files."""
    assert [photo_file_name("F001-7", place, "jpg") for place in (1, 2, 3)] == [
        "Foto_F001-7.jpg",
        "Foto_F001-7_2.jpg",
        "Foto_F001-7_3.jpg",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("G-2026-11-14", (2026, 11, 14)),
        ("2026-11-14", (2026, 11, 14)),
        ("11-14", (2026, 11, 14)),
        ("14", (2026, 11, 14)),
        ("2025-13-01", None),
        ("0", None),
        ("Grifo", None),
    ],
)
def test_number_query_fills_the_year_and_month_it_is_not_given(
    text: str, expected: tuple[int, int, int] | None
) -> None:
    """R-G22: an expense number typed in full or short; anything else is not a number."""
    assert number_query(text, TODAY) == expected


def test_month_of_uses_the_local_month() -> None:
    """E-D007: 03:00 UTC on 1 December is still November in Lima."""
    assert month_of(datetime(2026, 12, 1, 3, 0, tzinfo=UTC), ZoneInfo("America/Lima")) == (2026, 11)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Grifo\x00 Sur ", "Grifo Sur"),
        ("a" * 50, "a" * 40),
        ("(x)", None),
        ("", None),
        ("  \x01 ", None),
    ],
)
def test_clean_short_name(text: str, expected: str | None) -> None:
    """R-G17, D10: control characters and spaces cleaned, 40 characters at most, no parentheses."""
    assert clean_short_name(text) == expected


def test_clean_issuer_name_is_one_short_line_with_nothing_hidden() -> None:
    """R-G60: an issuer's name read from a file never breaks a message's lines or pushes its end out."""
    assert clean_issuer_name("RESTAURANTE\nEJEMPLO\u200b  SAC\x07") == "RESTAURANTE EJEMPLO SAC"
    assert len(clean_issuer_name("A" * 900)) == 120
    assert clean_issuer_name(" \n ") == ""


def test_clean_label_cuts_to_twenty_characters() -> None:
    """D10: a label is at most 20 characters."""
    assert len(clean_label("guía de remisión larga 2026")) == 20
    assert clean_label("guía de remisión larga 2026") == "guía de remisión lar"


@pytest.mark.parametrize(
    ("name", "expected"), [("1000_B", True), ("999_B", False), ("01_A", False), ("x", False)]
)
def test_has_oversized_prefix(name: str, expected: bool) -> None:
    """R-G8: four or more digits before the underscore is never a payee number."""
    assert has_oversized_prefix(name) is expected


def test_a_line_break_in_a_typed_payee_name_is_a_space() -> None:
    """R-G8, D10: "Grifo\\nSur" is two words, not one glued name."""
    assert clean_short_name("Grifo\nSur") == "Grifo Sur"


def test_invisible_and_bidi_marks_are_dropped_from_a_name() -> None:
    """R-G8, D10: zero-width and right-to-left override marks never reach a folder name."""
    assert clean_short_name("Grifo\u200bSur\u202e") == "GrifoSur"


@pytest.mark.parametrize(
    ("tip", "mark"),
    [
        ("3.00", "[+3 DE PROPINA]"),
        ("2.50", "[+2.50 DE PROPINA]"),
        ("0.10", "[+0.10 DE PROPINA]"),
        ("1200", "[+1200 DE PROPINA]"),
    ],
)
def test_tip_mark_has_no_decimals_for_a_whole_amount(tip: str, mark: str) -> None:
    """R-G59: a whole tip is written without decimals, any other with two, and never with a separator."""
    assert tip_mark(Decimal(tip)) == mark


@pytest.mark.parametrize(
    ("state", "doc", "expected"),
    [
        ("filed", "FF02-2830", "(09_Resto) -- FF02-2830 [+3 DE PROPINA]"),
        ("missing", None, "(09_Resto) -- FACTURA PENDIENTE [+3 DE PROPINA]"),
        ("not_applicable", None, "(09_Resto) -- SIN FACTURA [+3 DE PROPINA]"),
    ],
)
def test_concept_with_a_tip_ends_with_its_mark(state: InvoiceState, doc: str | None, expected: str) -> None:
    """R-G59: every concept form of an expense with a confirmed tip ends with the mark."""
    assert concept("09_Resto", state, doc, Decimal("3.00")) == expected


def test_concept_without_a_tip_is_unchanged() -> None:
    """R-G59: no tip, no mark."""
    assert concept("09_Resto", "filed", "FF02-2830", None) == "(09_Resto) -- FF02-2830"


@pytest.mark.parametrize(
    ("text", "doc"),
    [
        ("(09_Resto) -- FF02-2830 [+3 DE PROPINA]", "FF02-2830"),
        ("(09_Resto) -- FACTURA PENDIENTE [+3 DE PROPINA]", "FACTURAPENDIENTE"),
        ("(09_Resto) -- FF02-2830 [+2.50 DE PROPINA]", "FF02-2830"),
        ("(09_Resto) -- [+3 DE PROPINA]", None),
    ],
)
def test_parse_concept_leaves_the_tip_mark_out_of_the_document(text: str, doc: str | None) -> None:
    """R-G59: the document read back is the one the concept has without its tip mark (R-G17)."""
    assert parse_concept(text) == ParsedConcept(9, "Resto", doc)


def test_parse_concept_reads_the_pending_document_the_same_with_and_without_a_tip() -> None:
    """R-G59: the mark does not change what the pending concept reads back as."""
    with_tip = parse_concept(concept("09_Resto", "missing", None, Decimal("3.00")))
    assert with_tip == parse_concept(concept("09_Resto", "missing", None))


def test_linked_concept_keeps_the_tip_mark_at_the_end() -> None:
    """R-G59: linking the document of a pending concept leaves the tip mark last."""
    pending = concept("09_Resto", "missing", None, Decimal("3.00"))
    assert linked_concept(pending, ["FF02-2830"]) == "(09_Resto) -- FF02-2830 [+3 DE PROPINA]"


@pytest.mark.parametrize(
    ("doc", "key"),
    [("F001-000123", "F001-123"), ("F001-0", "F001-0"), ("F001-000", "F001-0"), ("ABC", "ABC")],
)
def test_doc_key_drops_the_leading_zeros_of_the_number(doc: str, key: str) -> None:
    """R-G57: two writings of one document compare equal; a text with no dash is left as it is."""
    assert doc_key(doc) == key


@pytest.mark.parametrize(
    ("name", "labels", "expected"),
    [
        ("07_Pan del Sur", (), (7, "pan del sur")),
        ("07_Pan del Sur -- FACTURA PENDIENTE", (), (7, "pan del sur")),
        ("13_Comida_Pan del Sur", ("Comida",), (13, "pan del sur")),
        ("13_Comida_Pan del Sur", (), (13, "comida_pan del sur")),
        ("08_Árbol", (), (8, "arbol")),
        ("Pan del Sur", (), None),
    ],
)
def test_folder_key_reads_the_number_and_the_folded_payee(
    name: str, labels: tuple[str, ...], expected: tuple[int, str] | None
) -> None:
    """R-G8, R-G9: a folder's key is its number and its payee, without the pending ending or the label."""
    assert folder_key(name, labels) == expected


def test_fold_name_drops_accents_and_case() -> None:
    """R-G17: two spellings of a name compare equal."""
    assert fold_name("Árbol ÑU") == "arbol nu"


def test_a_pending_mark_typed_by_hand_is_replaced_by_the_document() -> None:
    """E-D869: ``__PENDING`` is a pending mark, so the filed label does not keep it."""
    assert "PENDING" not in names.linked_concept("(06_Acme) -- __PENDING", ["F001-1"]).upper()
    assert names.HAND_PENDING_MARK.sub("", "(06_Acme) -- __pending").strip(" -_)") == "(06_Acme"


def test_linking_a_hand_row_that_cites_the_document_does_not_repeat_it() -> None:
    """E-D869: a ``__PENDING`` row that already holds the document keeps it once."""
    assert names.linked_concept("(06_Acme) -- F001-1  __PENDING", ["F001-1"]) == "(06_Acme) -- F001-1"
