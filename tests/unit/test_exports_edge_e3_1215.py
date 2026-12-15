"""Edge review e3 (2026-12-15): typed seals with a label, typographic hyphens, full-width and cash terms."""

from __future__ import annotations

from datetime import UTC, datetime, time
from types import SimpleNamespace
from typing import Any, cast

import pytest

from invoicebot.modules.exports import checks, unit
from invoicebot.modules.exports.issue_rules import Facts, invoice_offered, is_cash
from invoicebot.modules.exports.screens_load import _read


@pytest.mark.parametrize(
    "typed",
    [
        "Precintos: 123456 / 654321",
        "precintos 123456 654321",
        "Seal No. 123456, 654321",
        "N° 123456 / 654321",
        "Nº 123456 y 654321",
        "№ 123456 / 654321",
        "Ｎ° 123456 / 654321",
        "123456 - 654321",
        "123456 – 654321",
    ],
)
def test_typed_seals_leave_out_the_label_and_the_dash(typed: str) -> None:
    """A reply that repeats the question's words, or joins the seals with a dash, still gives two seals."""
    assert unit.read_seals(typed) == {"seal_customs": "123456", "seal_line": "654321"}


def test_a_third_seal_after_a_label_is_kept() -> None:
    assert unit.read_seals("Precintos: 123456 / 654321 / AB1234") == {
        "seal_customs": "123456",
        "seal_line": "654321",
        "seal_extra": "AB1234",
    }


@pytest.mark.parametrize("typed", ["Precintos:", "N°", "Seal 123456", "— —", "Precintos: -"])
def test_a_label_alone_is_not_seals(typed: str) -> None:
    assert unit.read_seals(typed) == {}


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("Precinto 987654", "987654"),
        ("Nuevo precinto: 987654", "987654"),
        ("Seal No: ab-123", "AB-123"),
        ("№ 987654", "987654"),
        ("Ｎ° 987654", "987654"),
        ("AB–123", "AB-123"),
    ],
)
def test_one_typed_seal_leaves_out_its_label(typed: str, kept: str) -> None:
    """The new seal of a port inspection is saved as the seal, not as the sentence that named it."""
    assert unit.read("seal_customs", typed) == kept


def test_a_seal_that_is_only_a_label_is_refused() -> None:
    assert unit.read("seal_line", "Precinto:") is None


@pytest.mark.parametrize("dash", ["‐", "‑", "‒", "–", "—", "−"])
def test_typographic_hyphens_in_codes_are_plain_hyphens(dash: str) -> None:
    """A plate or a DAM pasted from a Word or PDF file keeps its hyphens as another character."""
    assert unit.read("plate_tractor", f"abc{dash}123") == "ABC-123"
    assert unit.read("dam", f"118{dash}2026{dash}10{dash}123456") == "118-2026-10-123456"


@pytest.mark.parametrize(
    ("typed", "doc"),
    [
        ("f001–12", "F001-12"),
        ("F001 — 12", "F001-12"),
        ("Ｆ００１－１２", "F001-12"),
        ("f001 - 12", "F001-12"),
    ],
)
def test_a_typed_document_number_with_a_typographic_hyphen(typed: str, doc: str) -> None:
    """One document is one spelling, whatever the keyboard wrote between series and number."""
    assert checks.doc_number(typed) == doc


@pytest.mark.parametrize(
    ("fact", "typed", "expected"),
    [
        ("date", "１５／１２", "15/12"),
        ("hour", "１９：３０", time(19, 30)),
        ("booking", "ＭＳＣ １２３４５６", "MSC 123456"),
    ],
)
def test_full_width_load_answers(fact: str, typed: str, expected: object) -> None:
    ctx = cast(Any, SimpleNamespace(now=datetime(2026, 12, 1, 12, tzinfo=UTC), timezone="America/Lima"))
    read = _read(ctx, fact, typed)
    if fact == "date":
        assert str(read) == "2026-12-15"
    else:
        assert read == expected


@pytest.mark.parametrize("terms", ["Contado", "contado", "CONTADO", " Contado ", "Ｃontado"])
def test_cash_terms_however_they_were_typed(terms: str) -> None:
    assert is_cash(terms) is True


@pytest.mark.parametrize("terms", ["Crédito 30 días", "Contado 50%", ""])
def test_other_terms_are_not_cash(terms: str) -> None:
    assert is_cash(terms) is False


def test_the_invoice_is_offered_for_lowercase_cash_terms() -> None:
    facts = Facts(
        is_admin=True,
        closed=False,
        cancelled=False,
        sale_cancelled=False,
        kinds=frozenset({"invoice"}),
        environment="test",
        issuer_kinds=frozenset({"invoice"}),
        series="F001",
        now=datetime(2026, 12, 15, tzinfo=UTC),
    )
    assert invoice_offered(facts, (), (), payment_terms="contado") is True
    assert invoice_offered(facts, (), (), payment_terms="30 días") is False


@pytest.mark.parametrize("text", ["123456 (antes: 654321)", "Nuevo precinto: 123456, anterior: 654321"])
def test_seal_with_a_second_colon_or_digits_before_it_is_refused(text: str) -> None:
    """The text before a colon is dropped only when it is a plain lead-in, never a figure."""
    assert unit.read("seal_customs", text) is None


def test_a_seal_with_an_accented_label_and_a_dash_only_seal() -> None:
    """The bot's own label "Precinto línea" is a lead-in; a lone typographic dash is no seal."""
    assert unit.read("seal_line", "Precinto línea: 987654") == "987654"
    assert unit.read("seal_line", "−") is None
