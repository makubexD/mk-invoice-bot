"""Tests for the portal-check candidates that need no database (D267, BR-F14)."""

from __future__ import annotations

from invoicebot.extract.fields import Reading
from invoicebot.fetchers.provider_portals import BIZLINKS_URL
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.pipeline.portal_check import _candidates, _Check


def test_a_providers_own_page_is_never_a_candidate_for_the_sender_to_confirm() -> None:
    """D267: BR-F14 does not offer the provider's page; the fetch tries it with no question."""
    strip = "httos://sfe bizlinks. com. pe/sfeperu/public/loginAnonirng ic"
    check = _Check(1, Addressee("whatsapp", "p"), Reading(fields={}, document_url=None), strip, frozenset())

    assert BIZLINKS_URL not in _candidates(check)


def test_a_printed_provider_page_is_not_a_candidate_either() -> None:
    """D267: a printed provider page is no BR-F14 candidate either."""
    reading = Reading(fields={}, document_url=None, printed_url=BIZLINKS_URL)
    check = _Check(1, Addressee("whatsapp", "p"), reading, "", frozenset())

    assert BIZLINKS_URL not in _candidates(check)
