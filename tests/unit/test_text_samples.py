"""Every placeholder of every ERP catalog has a meaning and an example (admin spec R-A14)."""

import importlib
import pkgutil
import re
from pathlib import Path

import pytest

from invoicebot import modules
from invoicebot.kernel.text_check import LABEL, MESSAGE, check_edit, fields
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.exports.texts_es import EXPORTS


def _catalogs() -> list[Catalog]:
    """The kernel's catalog and the one of every module that has texts."""
    found = [KERNEL]
    for module in pkgutil.iter_modules(modules.__path__):
        texts = importlib.import_module(f"{modules.__name__}.{module.name}.texts_es")
        found.extend(value for value in vars(texts).values() if isinstance(value, Catalog))
    return list({catalog.prefix: catalog for catalog in found}.values())


_CATALOGS = _catalogs()


@pytest.mark.parametrize("catalog", _CATALOGS, ids=lambda catalog: catalog.prefix)
def test_every_placeholder_has_a_meaning_and_an_example(catalog: Catalog) -> None:
    """R-A14: a text can be shown with examples, and the card can say what the bot fills in."""
    texts = LiveTexts([catalog])
    assert catalog.title
    for text_id, text in catalog.entries.items():
        samples = {name: texts.sample(text_id, name) for name in fields(text)}
        assert all(meaning and example for meaning, example in samples.values()), text_id
        text.format(**{name: example for name, (_, example) in samples.items()})


@pytest.mark.parametrize("catalog", _CATALOGS, ids=lambda catalog: catalog.prefix)
def test_every_default_passes_its_own_check(catalog: Catalog) -> None:
    """R-A6: a default is trimmed and fits its kind, so typing it again is never refused."""
    for text_id, text in catalog.entries.items():
        assert text == text.strip(), text_id
        assert check_edit(text, text, catalog.kinds.get(text_id, MESSAGE)) is None, text_id


@pytest.mark.parametrize("catalog", _CATALOGS, ids=lambda catalog: catalog.prefix)
def test_no_two_labels_of_a_catalog_say_the_same(catalog: Catalog) -> None:
    """R-A6: two equal defaults would refuse each other's restore."""
    labels = [catalog.entries[i].casefold() for i, kind in catalog.kinds.items() if kind is LABEL]
    assert len(labels) == len(set(labels))


def test_every_text_the_exports_requirements_name_is_in_its_catalog() -> None:
    """R-E1: an id the E6a requirements cite has its text."""
    spec = (Path(__file__).parents[2] / "specs/erp/mvp3/spec.md").read_text(encoding="utf-8")
    e6a = spec[spec.index("### The operation (E6a)") : spec.index("### Documents and closing (E6b)")]

    assert set(re.findall(r"EM-\d{3}", e6a)) - EXPORTS.entries.keys() == set()


def test_every_text_the_issuing_requirements_name_is_in_its_catalog() -> None:
    """R-E40: EM-090 to EM-099 and EM-543 to EM-559 of E6d have their text."""
    wanted = {f"EM-{n:03d}" for n in (*range(90, 100), *range(543, 560))}

    assert wanted - EXPORTS.entries.keys() == set()
