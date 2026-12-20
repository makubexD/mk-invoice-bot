"""R-TX3, R-TX4: a tax month's state line and the closed months."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.tax import state, texts_es
from invoicebot.modules.tax.records import Month


def _month(*, amount: str | None = None, guides: tuple[str, ...] = (), proofs: tuple[str, ...] = ()) -> Month:
    return Month(2026, 11, None if amount is None else Decimal(amount), (), guides, proofs)


@pytest.mark.parametrize(
    ("month", "paid", "expected"),
    [
        pytest.param(_month(amount="1240.00"), False, texts_es.DUE_NO_GUIDE_LINE, id="due-amount-only"),
        pytest.param(
            _month(amount="1240.00", guides=("Guia_11-2026.pdf",)),
            False,
            texts_es.DUE_LINE,
            id="due-guide-and-amount",
        ),
        pytest.param(
            _month(guides=("Guia_11-2026.pdf",)), False, texts_es.NO_AMOUNT_LINE, id="guide-no-amount"
        ),
        pytest.param(_month(), False, texts_es.FILES_ONLY_LINE, id="files-only"),
        pytest.param(
            _month(proofs=("Constancia_11-2026.pdf",)),
            False,
            texts_es.FILES_ONLY_LINE,
            id="proof-only",
        ),
        pytest.param(_month(), True, texts_es.NO_GUIDE_LINE, id="paid-no-guide-no-amount"),
        pytest.param(
            _month(guides=("Guia_11-2026.pdf",)),
            True,
            texts_es.NO_PROOF_NO_AMOUNT_LINE,
            id="paid-guide-no-amount-no-proof",
        ),
        pytest.param(_month(amount="1240.00"), True, texts_es.NO_PROOF_LINE, id="paid-amount-no-proof"),
        pytest.param(
            _month(amount="1240.00", guides=("Guia_11-2026.pdf",), proofs=("Constancia_11-2026.pdf",)),
            True,
            texts_es.COMPLETE_LINE,
            id="complete",
        ),
        pytest.param(
            _month(proofs=("Constancia_11-2026.pdf",)),
            True,
            texts_es.NO_GUIDE_LINE,
            id="paid-proof-no-guide",
        ),
        pytest.param(
            _month(amount="1240.00", proofs=("Constancia_11-2026.pdf",)),
            True,
            texts_es.NO_GUIDE_LINE,
            id="paid-proof-and-amount-no-guide",
        ),
    ],
)
def test_month_line_words_each_state(month: Month, paid: bool, expected: str) -> None:
    """R-TX4: a month's state line comes only from its guide, amount, payment and proof."""
    assert state.month_line(month, paid) == expected


@pytest.mark.parametrize(
    ("today", "first", "expected"),
    [
        pytest.param(date(2026, 12, 20), (2026, 10), [(2026, 11), (2026, 10)], id="same-year"),
        pytest.param(date(2026, 2, 1), (2025, 12), [(2026, 1), (2025, 12)], id="across-year"),
        pytest.param(date(2026, 1, 10), (2025, 11), [(2025, 12), (2025, 11)], id="january"),
        pytest.param(date(2026, 12, 20), (2027, 1), [], id="first-after-today"),
        pytest.param(date(2026, 12, 20), (2026, 12), [], id="first-this-month"),
    ],
)
def test_closed_months_runs_back_from_the_previous_month(
    today: date, first: tuple[int, int], expected: list[tuple[int, int]]
) -> None:
    """R-TX3: closed months run from the month before today back to the first month, newest first."""
    assert state.closed_months(today, first) == expected
