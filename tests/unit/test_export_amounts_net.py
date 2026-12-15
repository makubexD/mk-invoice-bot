"""R-E25, R-W9: the net of an embarque's invoices less credit notes."""

from __future__ import annotations

from decimal import Decimal

from invoicebot.kernel.export_amounts import NOTE, net_of

D = Decimal


def test_credit_notes_still_to_number_each_count() -> None:
    """R-W9: two credit notes with no number yet both lower the sale (10000 - 1000 - 500)."""
    filed = [("invoice", "E001-1", D(10000)), (NOTE, "", D(1000)), (NOTE, "", D(500))]
    assert net_of(filed) == D(8500)


def test_a_numbered_document_filed_twice_counts_once_with_the_newest_total() -> None:
    """R-E25: E001-00000001 and E001-1 are one invoice; the newest file says 9000."""
    filed = [("invoice", "E001-00000001", D(10000)), ("invoice", "E001-1", D(9000))]
    assert net_of(filed) == D(9000)
