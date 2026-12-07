"""Every placeholder of every ERP catalog has a meaning and an example (admin spec R-A14)."""

import pytest

from invoicebot.kernel.text_check import fields
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.modules.catalog.texts_es import CATALOG
from invoicebot.modules.expenses.texts_es import EXPENSES

_CATALOGS = [KERNEL, ADMIN_CATALOG, BANK, CATALOG, EXPENSES]


@pytest.mark.parametrize("catalog", _CATALOGS, ids=lambda catalog: catalog.prefix)
def test_every_placeholder_has_a_meaning_and_an_example(catalog: Catalog) -> None:
    """R-A14: a text can be shown with examples, and the card can say what the bot fills in."""
    texts = LiveTexts([catalog])
    assert catalog.title
    for text_id, text in catalog.entries.items():
        samples = {name: texts.sample(text_id, name) for name in fields(text)}
        assert all(meaning and example for meaning, example in samples.values()), text_id
        assert "{" not in text.format(**{name: example for name, (_, example) in samples.items()}), text_id
