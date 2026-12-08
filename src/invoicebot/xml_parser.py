"""The one XML parser for untrusted files (R-2.12)."""

from lxml import etree


def hardened_parser() -> etree.XMLParser:
    """Return a parser that refuses entities, DTDs, network access and huge trees."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
    )
