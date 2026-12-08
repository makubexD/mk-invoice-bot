"""The parser for untrusted XML."""

from lxml import etree

from invoicebot.xml_parser import hardened_parser


def test_entities_are_not_expanded() -> None:
    """R-2.12: an entity declared in the file is never expanded."""
    data = b'<!DOCTYPE a [<!ENTITY b "expanded">]><a>&b;</a>'

    root = etree.fromstring(data, hardened_parser())

    assert "expanded" not in (root.text or "")
