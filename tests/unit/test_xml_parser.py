"""The parser for untrusted XML."""

from pathlib import Path

import pytest
from lxml import etree

from invoicebot.xml_parser import hardened_parser

#: Past libxml2's default depth limit of 256.
_TOO_DEEP = 300


def test_entities_are_not_expanded() -> None:
    """R-2.12: an entity declared in the file is never expanded."""
    data = b'<!DOCTYPE a [<!ENTITY b "expanded">]><a>&b;</a>'

    root = etree.fromstring(data, hardened_parser())

    assert "expanded" not in (root.text or "")


def test_an_external_dtd_is_not_loaded(tmp_path: Path) -> None:
    """R-2.12: a DTD the file names is never read."""
    dtd = tmp_path / "a.dtd"
    dtd.write_text("<!ELEMENT a EMPTY>")
    data = f'<!DOCTYPE a SYSTEM "{dtd.as_uri()}"><a/>'.encode()

    root = etree.fromstring(data, hardened_parser())

    assert root.getroottree().docinfo.externalDTD is None


def test_a_too_deep_tree_is_refused() -> None:
    """R-2.12: libxml2's depth limit stays on."""
    data = b"<a>" * _TOO_DEEP + b"</a>" * _TOO_DEEP

    with pytest.raises(etree.XMLSyntaxError):
        etree.fromstring(data, hardened_parser())
