"""R-9.16: which pending book row an invoice group links to."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

import pytest

from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.mailbox_filing_link import (
    LINK_TOLERANCE,
    BookLine,
    InvoiceGroup,
    LinkDecision,
    decide,
)

_PENDING = "(02_Nestle -- FACTURA PENDIENTE)"


def _line(
    row: int = 7,
    *,
    code: str = "14",
    day: str = "13/10/2026",
    concept: str = _PENDING,
    amount: Decimal | None = Decimal("163114.27"),
    currency: Literal["PEN", "USD"] = "PEN",
) -> BookLine:
    out_pen = amount if currency == "PEN" else None
    out_usd = amount if currency == "USD" else None
    cells: tuple[Cell, ...] = (
        code,
        day,
        concept,
        None,
        out_pen,
        None,
        out_usd,
        None,
        None,
        None,
        None,
    )
    return BookLine(row, cells)


def _noted_line(column: int) -> BookLine:
    base = _line()
    cells = list(base.cells)
    cells[7 + column] = "nota"
    return BookLine(base.row, tuple(cells))


def _group(
    *,
    code: str = "14",
    currency: Literal["PEN", "USD"] = "PEN",
    docs: tuple[str, ...] = ("FE07-35196",),
    total: Decimal = Decimal("163114.27"),
    received: date = date(2026, 10, 15),
) -> InvoiceGroup:
    return InvoiceGroup(code, currency, docs, total, received)


def test_decide_one_match_links_the_row() -> None:
    """R-9.16: one matching pending row is linked to the group's sorted documents."""
    group = _group(docs=("FE07-35199", "FE07-35196"))
    decision = decide(group, [_line(7)], frozenset())
    assert decision == LinkDecision(
        "link",
        7,
        _PENDING,
        "(02_Nestle -- FE07-35196, FE07-35199)",
        Decimal("163114.27"),
        1,
    )


def test_decide_other_amount_adds_a_new_row() -> None:
    """R-9.16: a pending row of another amount is not a match, so the group gets a new row."""
    decision = decide(_group(), [_line(amount=Decimal("1000.00"))], frozenset())
    assert decision == LinkDecision("new", None, None, None, None, 0)


def test_decide_two_matching_rows_ask_a_person() -> None:
    """R-9.16: two matching pending rows are ambiguous and ask a person."""
    decision = decide(_group(), [_line(7), _line(9)], frozenset())
    assert decision.kind == "human"
    assert decision.candidates == 2


def test_decide_one_cent_difference_links() -> None:
    """R-9.16: a one-cent difference is within tolerance and links."""
    decision = decide(_group(total=Decimal("163114.27")), [_line(amount=Decimal("163114.26"))], frozenset())
    assert decision.kind == "link"
    assert decision.row == 7


def test_decide_over_tolerance_adds_a_new_row() -> None:
    """R-9.16: a difference past the tolerance is not a match."""
    assert Decimal("0.05") == LINK_TOLERANCE
    decision = decide(_group(total=Decimal("163114.27")), [_line(amount=Decimal("163114.21"))], frozenset())
    assert decision.kind == "new"


def test_decide_group_sum_links_while_singles_do_not() -> None:
    """R-9.16: the sum of two invoices matches a row even though neither invoice matches alone."""
    first, second = Decimal("100.00"), Decimal("50.00")
    line = _line(amount=Decimal("150.00"))
    group = _group(docs=("FE07-35196", "FE07-35199"), total=first + second)
    decision = decide(group, [line], frozenset())
    assert decision.kind == "link"
    assert decision.new_concept == "(02_Nestle -- FE07-35196, FE07-35199)"


def test_decide_already_linked_row_adds_a_new_row() -> None:
    """R-9.16: a row whose concept names documents carries no pending mark, so it is not a match."""
    line = _line(concept="(02_Nestle -- FE07-35196)")
    assert decide(_group(), [line], frozenset()).kind == "new"


def test_decide_other_sheet_code_adds_a_new_row() -> None:
    """R-9.16: a pending row of another account is not a match."""
    assert decide(_group(code="14"), [_line(code="15")], frozenset()).kind == "new"


def test_decide_sheet_code_ignores_case_and_spaces() -> None:
    """R-9.16: the sheet code matches ignoring surrounding spaces and letter case."""
    assert decide(_group(code="N14"), [_line(code=" n14 ")], frozenset()).kind == "link"


def test_decide_mark_followed_by_more_text_adds_a_new_row() -> None:
    """R-9.16: a mark that is not at the end of the concept is not a pending row."""
    line = _line(concept="(05_X -- PENDIENTE DE PAGO)")
    assert decide(_group(), [line], frozenset()).kind == "new"


def test_decide_mark_with_closing_parenthesis_after_name_links() -> None:
    """R-9.16: a pending mark ending the concept after the name's closing parenthesis is a candidate."""
    line = _line(concept="(02_Nestle) -- FACTURA PENDIENTE")
    assert decide(_group(), [line], frozenset()).kind == "link"


@pytest.mark.parametrize(
    ("day", "kind"),
    [("31/08/2026", "link"), ("30/08/2026", "new"), ("16/10/2026", "new")],
)
def test_decide_payment_date_window(day: str, kind: str) -> None:
    """R-9.16: a payment is dated from 45 days before the latest mail up to the mail date, inclusive."""
    decision = decide(_group(received=date(2026, 10, 15)), [_line(day=day)], frozenset())
    assert decision.kind == kind


def test_decide_usd_group_reads_column_g() -> None:
    """R-9.16: a USD group compares its total with the out USD (column G) cell."""
    line = _line(amount=Decimal("163114.27"), currency="USD")
    decision = decide(_group(currency="USD"), [line], frozenset())
    assert decision.kind == "link"


@pytest.mark.parametrize("column", range(4))
def test_decide_note_in_h_to_k_adds_a_new_row(column: int) -> None:
    """R-9.16: a pending row with a note in columns H to K is not a match."""
    assert decide(_group(), [_noted_line(column)], frozenset()).kind == "new"


def test_decide_taken_candidate_asks_a_person() -> None:
    """R-9.16: a group's only candidate already taken by an earlier group asks a person."""
    decision = decide(_group(), [_line(7)], frozenset({7}))
    assert decision.kind == "human"
    assert decision.candidates == 1


def test_decide_unparsable_date_asks_a_person() -> None:
    """R-9.16: a matching row whose date cannot be parsed is a candidate that asks a person."""
    decision = decide(_group(), [_line(day="no es fecha")], frozenset())
    assert decision.kind == "human"
    assert decision.candidates == 1


def test_linked_concept_parses_back_to_number_and_name() -> None:
    """R-9.16: the linked concept read back keeps the payee number and name."""
    decision = decide(_group(), [_line()], frozenset())
    assert decision.new_concept is not None
    parsed = names.parse_concept(decision.new_concept)
    assert parsed is not None
    assert parsed.nn == 2
    assert parsed.name.startswith("Nestle")


def test_linked_concept_replaces_mark_without_closing_paren() -> None:
    """R-9.16: a pending mark with no closing parenthesis is replaced the same way."""
    assert names.linked_concept("(02_Nestle) -- pendiente", ["FE07-35196"]) == ("(02_Nestle) -- FE07-35196")


@pytest.mark.parametrize(
    ("old", "docs", "expected"),
    [
        ("(02_Nestle -- FACTURA PENDIENTE)", ["FE07-35196"], "(02_Nestle -- FE07-35196)"),
        ("(02_Nestle) -- pendiente", ["FE07-35196"], "(02_Nestle) -- FE07-35196"),
        ("(01_Foo) -- FACTURA PENDIENTE", ["F1-2"], "(01_Foo) -- F1-2"),
        ("(01_Foo) -- facturado", ["F1-2"], "(01_Foo) -- facturado"),
        ("(PENDIENTE)", ["F1-2"], "F1-2"),
        ("PENDIENTE", ["F1-2"], "F1-2"),
        ("Foo (PENDIENTE)", ["F1-2"], "Foo -- F1-2"),
    ],
)
def test_linked_concept_replaces_mark_keeping_balanced_parens(
    old: str, docs: list[str], expected: str
) -> None:
    """R-9.16: the pending mark is replaced and a closing parenthesis is kept only for an unclosed one."""
    assert names.linked_concept(old, docs) == expected
