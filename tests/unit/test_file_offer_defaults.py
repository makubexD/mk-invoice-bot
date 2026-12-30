"""R-G54: a FileOffer built as the bank builds it keeps its PDF-only, always-eligible behaviour."""

from __future__ import annotations

from invoicebot.kernel.registry import FileOffer


async def _none(*_args: object) -> None:
    return None


def test_an_offer_with_only_the_original_fields_covers_pdfs_and_asks_nothing_first() -> None:
    offer = FileOffer(
        recognise=_none, take=_none, question="BA-060", yes="BA-062", released="BA-061", record="r"
    )

    assert offer.kinds == frozenset({"pdf"})
    assert offer.capture_button is None
    assert offer.eligible is None
