"""R-Q64: what is owed on a request."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.purchases import money


@pytest.mark.parametrize(
    ("gross", "paid", "refunded", "noted", "expected"),
    [
        ("1000", "0", "0", "0", "1000"),
        ("1000", "400", "0", "0", "600"),
        ("1000", "1000", "0", "0", "0"),
        ("800", "1000", "0", "0", "-200"),
        ("800", "1000", "200", "0", "0"),
        ("800", "1000", "0", "200", "0"),
        ("800", "1000", "50", "100", "-50"),
        ("800", "1000", "0", "500", "0"),
        ("1000", "400", "0", "300", "600"),
    ],
    ids=[
        "nothing paid",
        "partial",
        "full",
        "lowered after payment",
        "then a refund",
        "or instead a note",
        "refund and note",
        "note larger than the return",
        "note with nothing to return",
    ],
)
def test_owed_counts_a_note_only_toward_a_return(
    gross: str, paid: str, refunded: str, noted: str, expected: str
) -> None:
    """R-Q64: gross minus paid plus refunds; a credit note moves a return up to zero at most."""
    result = money.owed(Decimal(gross), Decimal(paid), Decimal(refunded), Decimal(noted))

    assert result == Decimal(expected)
