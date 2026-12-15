"""Edge review 7b: sheet cells read back, staged files, and month helpers of the expenses module."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import book_load, book_owner, drive
from invoicebot.modules.expenses.settings import BookSettings, ExpenseSettings, TotalCells

BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)


class _Sheet:
    """A SheetValues that answers every read with the same rows."""

    def __init__(self, rows: list[list[Cell]]) -> None:
        self.rows = rows

    async def read(self, *_args: Any) -> list[list[Cell]]:
        return self.rows


@pytest.mark.parametrize(
    "cell",
    [Decimal("1e30"), Decimal("1e10"), Decimal("9999999999.995"), Decimal("-1e30"), "12.50", "", None],
)
def test_amount_out_of_range_or_not_a_number_is_none(cell: Cell) -> None:
    """R-G36: a cell that is text, empty or too large for numeric(12, 2) reads as no amount, never raises."""
    assert book_owner.amount_of(cell) is None


@pytest.mark.parametrize(
    ("cell", "expected"),
    [(Decimal("100.005"), Decimal("100.01")), (Decimal("0.1") + Decimal("0.2"), Decimal("0.30"))],
)
def test_amount_is_rounded_half_up_to_cents(cell: Decimal, expected: Decimal) -> None:
    """R-G36: a formula's float noise is rounded as numeric rounds."""
    assert book_owner.amount_of(cell) == expected


async def test_a_header_total_too_large_to_round_is_no_number() -> None:
    """R-G36, E-D261: a total cell holding 1e30 is 'no number', not a crash of the first load."""
    sheet = _Sheet([[Decimal("1e30")]])
    assert await book_load._total_cell(sheet, BOOK, "D3") is None  # type: ignore[arg-type]
    assert await book_load._total_cell(_Sheet([[Decimal("12.345")]]), BOOK, "D3") == Decimal("12.35")  # type: ignore[arg-type]
    assert await book_load._total_cell(_Sheet([["text"]]), BOOK, "D3") is None  # type: ignore[arg-type]


async def test_read_money_skips_empty_and_owner_only_rows_and_survives_odd_cells() -> None:
    """R-G38: empty rows and rows with only H to J are no rows; text amounts and odd dates read as None."""
    rows: list[list[Cell]] = [
        [],
        [None] * 11,
        [None] * 7 + ["owner note", None, None, None],
        ["BCP", "１/１/２０２６", "c", "abc", Decimal("5"), Decimal("1e30"), None],
        ["BCP", "31/02/2026", "c", Decimal("1"), None, None, None],
        ["BCP", "01/02/2026", "c", Decimal("1"), None, None, None, None, None, None, "tag"],
    ]
    found = await book_owner.read_money(_Sheet(rows), BOOK)  # type: ignore[arg-type]
    assert [(m.in_pen, m.out_pen, m.in_usd, m.out_usd) for m in found] == [
        (None, Decimal("5.00"), None, None),
        (Decimal("1.00"), None, None, None),
        (Decimal("1.00"), None, None, None),
    ]
    assert found[1].row_date is None
    assert found[2].row_date == date(2026, 2, 1)


def test_months_allowed_wraps_the_year() -> None:
    """R-G19: a January row may name folders of the two months before it, in December and November."""
    assert book_owner.months_allowed(date(2026, 1, 15)) == {(2026, 1), (2025, 12), (2025, 11)}


def test_digest_tells_two_rows_apart_by_their_cells_not_by_number_format() -> None:
    """R-G17: 100, 100.0 and 1E+2 are one amount, so the same row is not seen twice."""
    base: list[Cell] = ["BCP", "01/01/2026", "c", None, None, None, None, None, None, None, None]
    one = [*base[:3], Decimal("100"), *base[4:]]
    other = [*base[:3], Decimal("1E+2"), *base[4:]]
    third = [*base[:3], Decimal("100.0"), *base[4:]]
    assert book_owner._digest(one) == book_owner._digest(other) == book_owner._digest(third)


def test_staged_listing_ignores_odd_names_and_a_file_gone_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G9: names that are no document id are skipped, and a file another run deleted does not stop the sweep."""
    staging = tmp_path / "expenses" / "staging"
    staging.mkdir(parents=True)
    names = ["7.pdf", "８.pdf", "9" * 40 + ".pdf", "vanishing.pdf", "12.jpg", "notes.txt", "55"]
    for name in names:
        (staging / name).write_bytes(b"x")
        os.utime(staging / name, (0, 0))
    (staging / "99999999999999999999").write_bytes(b"x")
    real_lstat = Path.lstat

    def lstat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self.stem == "12":
            raise FileNotFoundError(self.name)
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert sorted(drive._old_staged_ids(tmp_path)) == [7, 55]


def test_staged_listing_without_a_directory_is_empty(tmp_path: Path) -> None:
    """R-G9: no staging directory, no orphans."""
    assert drive._old_staged_ids(tmp_path) == {}


@pytest.mark.parametrize("cell", ["D3\n", "D7", "d3", "DDD3", "D", "3", "D03", "Ｄ3", ""])
def test_total_cell_refuses_anything_but_a_header_cell(cell: str) -> None:
    """R-G36: a total cell is a column and a row above the first data row, nothing else."""
    with pytest.raises(ValueError, match="money_in"):
        TotalCells(sheet_code="BCP", currency="PEN", money_in=cell, money_out="E3")


@pytest.mark.parametrize(
    "key", ["month_check_day", "copy_delay_minutes", "invoice_days_before"]
)
@pytest.mark.parametrize("value", [-1, 0.5, "x", None, 10**9])
def test_numeric_settings_refuse_out_of_range_or_wrong_types(key: str, value: object) -> None:
    """R-G27: a number outside its range or of another type is refused, except where 0 is allowed."""
    base: dict[str, Any] = {
        "facturas_folder_id": "root",
        "book": {"spreadsheet_id": "a" * 20, "tab": "2026"},
        "account": "a",
        "mailbox_account": "b",
        "accountants_copy": {"spreadsheet_id": "c" * 20, "tab": "copia"},
        key: value,
    }
    if key == "invoice_days_before" and value == 0:
        assert ExpenseSettings.model_validate(base).invoice_days_before == 0
        return
    with pytest.raises(ValueError, match=key):
        ExpenseSettings.model_validate(base)
