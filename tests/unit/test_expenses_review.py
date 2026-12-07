"""Cases from the review of E4a part 3 (R-G10, R-G20, R-G27)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoicebot.modules.expenses.candidates import Candidate, merge
from invoicebot.modules.expenses.settings import ExpenseSettings


def test_merge_keeps_a_conflicting_total_out() -> None:
    """R-G20: after two copies disagree, a third copy's total does not file the invoice alone."""
    copies = [Candidate("F001-1", "factura", Decimal(total), "PEN", b"%PDF-") for total in ("10", "20", "10")]

    [found] = merge([], copies)

    assert found.total is None


def test_copy_on_the_book_tab_in_another_case_is_refused() -> None:
    """R-G27: Sheets matches tab names whatever their case, so the copy would overwrite the book."""
    with pytest.raises(ValidationError):
        ExpenseSettings.model_validate(
            {
                "facturas_folder_id": "folder",
                "book": {"spreadsheet_id": "id", "tab": "Libro"},
                "accountants_copy": {"spreadsheet_id": "id", "tab": "LIBRO"},
                "account": "a",
                "mailbox_account": "a",
            }
        )
