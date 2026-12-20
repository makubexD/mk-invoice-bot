"""A tax month's state line and the months that are closed (R-TX3, R-TX4). Pure; no I/O."""

from __future__ import annotations

from datetime import date

from invoicebot.modules.tax import records, texts_es


def month_line(month: records.Month, paid: bool) -> str:
    """Return the text id that words ``month`` for the home list (R-TX4)."""
    has_guide = bool(month.guides)
    has_amount = month.amount is not None
    if not paid:
        if has_amount:
            return texts_es.DUE_LINE if has_guide else texts_es.DUE_NO_GUIDE_LINE
        return texts_es.NO_AMOUNT_LINE if has_guide else texts_es.FILES_ONLY_LINE
    if not month.proofs:
        if has_amount:
            return texts_es.NO_PROOF_LINE
        if has_guide:
            return texts_es.NO_PROOF_NO_AMOUNT_LINE
    if has_guide and month.proofs:
        return texts_es.COMPLETE_LINE
    return texts_es.NO_GUIDE_LINE


def closed_months(today: date, first: tuple[int, int]) -> list[tuple[int, int]]:
    """Return the closed months from the one before ``today``'s back to ``first``, newest first."""
    year, month = today.year, today.month
    if month == 1:
        year, month = year - 1, 12
    else:
        month -= 1
    found: list[tuple[int, int]] = []
    while (year, month) >= first:
        found.append((year, month))
        if month == 1:
            year, month = year - 1, 12
        else:
            month -= 1
    return found
