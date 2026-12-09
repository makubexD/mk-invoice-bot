"""The inbox's catalog (R-I1, R-I5)."""

from string import Formatter

from invoicebot.kernel.text_check import MESSAGE
from invoicebot.modules.inbox.texts_es import INBOX


def test_every_text_fits_its_kind_and_has_a_sample() -> None:
    """R-I1: each text is within its limit and the admin sees an example of each placeholder."""
    for text_id, text in INBOX.entries.items():
        names = {name for _, name, _, _ in Formatter().parse(text) if name}

        assert text_id.startswith(INBOX.prefix)
        assert len(text) <= INBOX.kinds.get(text_id, MESSAGE).max_chars, text_id
        assert names <= INBOX.samples.keys(), text_id
