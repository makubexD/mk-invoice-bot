"""R-G70, R-G71, R-G73: which rows can be adopted, which folder a row names and when a total fits."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from invoicebot.kernel.storage import DriveItem
from invoicebot.modules.expenses.hand_rows import adoptable, fit, payee_of, pick_folder
from invoicebot.modules.expenses.records import BookRow

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _row(
    concept: str = "(07_Acme) -- FACTURA PENDIENTE", amount: str = "118.00", **changes: object
) -> BookRow:
    row = BookRow(
        1, "owner", "k", "G", date(2026, 12, 1), "01/12/2026", concept,
        None, Decimal(amount), None, None, None, 0, 5, "present", None, None, None, None, None, NOW,
    )  # fmt: skip
    return replace(row, **changes)


def test_a_pending_row_is_adoptable_and_reads_its_payee() -> None:
    """R-G70: the pending mark makes an owner row adoptable; its number and name are read."""
    assert adoptable(_row())
    assert payee_of(_row()) == (7, "acme")


def test_a_mark_without_a_number_reads_the_words_around_it() -> None:
    """R-G71: no (NN_Name) gives the name only."""
    row = _row("FACTURA PENDIENTE ACME")
    assert adoptable(row)
    assert payee_of(row) == (None, "acme")


def test_a_concept_with_nothing_to_read_gives_no_payee() -> None:
    """R-G71: nothing around the mark gives no payee."""
    assert payee_of(_row("FACTURA PENDIENTE")) == (None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"concept": "(07_Acme) -- G-2026-12-01"},
        {"expense_id": 4},
        {"state": "gone"},
        {"kind": "income"},
        {"row_date": None},
        {"origin": "bot"},
        {"out_pen": None},
        {"out_usd": Decimal("5.00")},
    ],
)
def test_other_rows_are_not_adoptable(changes: dict[str, object]) -> None:
    """R-G70: a row with no mark, or a linked, gone, income, dateless or bot row, is left."""
    assert not adoptable(_row(**changes))


def test_a_row_citing_a_document_is_adoptable_only_on_request() -> None:
    """R-G70: "Otra fila" lists a row whose label cites a document."""
    row = _row("(07_Acme) -- F001-99")
    assert not adoptable(row)
    assert adoptable(row, with_document=True)


@pytest.mark.parametrize(
    ("concept", "waits"),
    [
        ("Mantenimiento Pendiente", False),
        ("MANTENIMIENTO PENDIENT  30/06/2025", False),
        ("MANTENIMIENTO PENDIENTE 30/06/2025", False),
        ("PENDING TRANSFER", False),
        ("(06_Comida_Acme) -- F001-12  __PENDING", True),
        ("(07_Comida_Acme) -- FE01-34  __pending [118.7 + 3 propina]", True),
        ("(05_Acme - PALLETS  -- FACTURA PENDIENTE)", True),
        ("(05_Acme) -- PENDIENTE", True),
        ("ACME PENDIENTE COMPROBANTE", True),
    ],
)
def test_only_a_row_that_waits_for_an_invoice_is_pending(concept: str, waits: bool) -> None:
    """R-G70, E-D869: __PENDING counts; a bank's bare fee wording with no (NN_name) head does not."""
    assert adoptable(_row(concept)) is waits


def _folders(*names: str) -> list[DriveItem]:
    return [DriveItem(f"id{i}", name, True) for i, name in enumerate(names)]


def test_pick_folder_finds_by_number_then_by_name() -> None:
    """R-G71: the number wins; without one the name is used."""
    folders = _folders("07_Acme", "08_Otro")
    assert pick_folder(folders, 7, "acme") == folders[0]
    assert pick_folder(folders, None, "otro") == folders[1]


def test_pick_folder_never_takes_another_vendors_number() -> None:
    """R-G71: a typo'd row `07_Otro` does not take the folder `07_Acme`; its own name finds its folder."""
    folders = _folders("07_Acme", "08_Otro")
    assert pick_folder(folders, 7, "otro") == folders[1]
    assert pick_folder(_folders("07_Acme"), 7, "otro") is None


def test_pick_folder_refuses_two_matches_and_none() -> None:
    """R-G71: two folders with the number give None, and so does no match."""
    assert pick_folder(_folders("07_Acme", "07_Acme -- FACTURA PENDIENTE"), 7, "acme") is None
    assert pick_folder(_folders("08_Otro"), 7, "acme") is None


def test_pick_folder_sees_through_the_category_label() -> None:
    """R-G71: 13_Comida_Pan del Sur is named pan del sur."""
    folders = _folders("13_Comida_Pan del Sur")
    assert pick_folder(folders, None, "pan del sur", ("Comida",)) == folders[0]


def test_pick_folder_ignores_files() -> None:
    """R-G71: a file named like a folder is not the folder."""
    assert pick_folder([DriveItem("f", "07_Acme", False)], 7, "acme") is None


@pytest.mark.parametrize(
    ("total", "amounts", "expected"),
    [
        ("118.00", ["118.00"], "exact"),
        ("118.00", ["120.00"], "over"),
        ("118.00", ["140.00"], "mismatch"),
        ("118.00", ["100.00", "18.00"], "exact"),
        ("118.00", ["100.00", "20.00"], "mismatch"),
        ("118.00", ["100.00"], "mismatch"),
    ],
)
def test_fit_compares_the_total_with_the_rows(total: str, amounts: list[str], expected: str) -> None:
    """R-G73: exact, one row over by the tip limit, or a mismatch."""
    rows = [_row(amount=a) for a in amounts]
    assert fit(Decimal(total), "PEN", rows, 15) == expected


def test_fit_refuses_another_currency() -> None:
    """R-G73: a PEN row never pays a USD invoice."""
    assert fit(Decimal("118.00"), "USD", [_row()], 15) == "mismatch"
