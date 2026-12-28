"""D259, BR-F02: which answer [No sé] gets in each invoice state."""

import pytest

from invoicebot.pipeline.teach import _dont_know_key


@pytest.mark.parametrize(
    ("state", "key"),
    [
        ("FETCHING_DOCS", "BR-F02_dont_know"),
        ("MANUAL_REQUIRED", "BR-F02_dont_know_manual"),
        ("DELIVERING", "BR-F02_dont_know_filed"),
        ("DONE", "BR-F02_dont_know_filed"),
        (None, "BR-F02_dont_know_manual"),
    ],
)
def test_dont_know_key_follows_the_invoice_state(state: str | None, key: str) -> None:
    """D259: a filed invoice is not asked for a PDF."""
    assert _dont_know_key(state) == key
