"""R-E21: an invoice total written the other way round is asked, never read as another amount."""

from decimal import Decimal

import pytest

from invoicebot.kernel.files import FileText
from invoicebot.modules.exports.invoice import total_read


@pytest.mark.parametrize(
    ("line", "total"),
    [
        ("IMPORTE TOTAL US$ 3,000.50", Decimal("3000.50")),
        ("IMPORTE TOTAL US$ 3000.5", Decimal("3000.50")),
        ("IMPORTE TOTAL 25000", Decimal("25000.00")),
        ("IMPORTE TOTAL US$ 3.000,50", None),
        ("IMPORTE TOTAL 3000,50", None),
        ("IMPORTE TOTAL US$ 3.000", None),
    ],
    ids=["us", "one-decimal", "whole", "european", "decimal-comma", "dot-thousands"],
)
def test_total_read_from_text(line: str, total: Decimal | None) -> None:
    """R-E21: only the notation the module understands gives a total."""
    assert total_read(FileText(line)) == total
