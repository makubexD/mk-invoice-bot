"""Tests for the provider query pages (D267)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from invoicebot.config.checks import portal_entry_problems
from invoicebot.extract.fields import Reading
from invoicebot.fetchers.browser.fields import SAMPLE, field_problems, render_fields
from invoicebot.fetchers.provider_portals import BIZLINKS_URL, is_provider_page, provider_portal_for
from invoicebot.pipeline.fetch import _provider_page
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.pipeline.portal_check import _candidates, _Check
from invoicebot.pipeline.portal_guess import PROVIDER_PAGES

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
SYNTHETIC_RUC = "20000000001"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (BIZLINKS_URL, True),
        ("HTTPS://SFE.BIZLINKS.COM.PE/sfeperu/public/loginAnonimo.jsf", True),
        ("http://sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf", False),
        ("https://sfe.bizlinks.com.pe.evil.example/sfeperu/public/loginAnonimo.jsf", False),
        ("https://sfe.bizlinks.com.pe/other", False),
        ("https://evil.example/https://sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf", False),
        ("https://evil.example@sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf", False),
        ("https://evil.example\\@sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf", False),
        ("https://sfe.bizlinks.com.pe:8443/sfeperu/public/loginAnonimo.jsf", False),
        (" https://sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf", False),
        (None, False),
    ],
)
def test_is_provider_page_accepts_only_the_exact_https_page(url: str | None, expected: bool) -> None:
    """D267: the host and path are the provider's own, over https."""
    assert is_provider_page(url) is expected


def test_the_repair_of_a_printed_strip_reads_the_same_host_and_path_as_the_entry() -> None:
    """D267, D192: BR-F14's provider table is derived from the entry's own URL, never retyped."""
    host, segments = next(iter(PROVIDER_PAGES.items()))
    assert f"https://{host}/{'/'.join(segments)}" == BIZLINKS_URL
    assert len(PROVIDER_PAGES) == 1


def test_provider_portal_is_keyed_like_a_learned_entry_of_the_issuer() -> None:
    """D267: the entry's key carries the issuer, so attempts and gaps belong to it."""
    portal = provider_portal_for(BIZLINKS_URL, SYNTHETIC_RUC)

    assert portal is not None
    assert portal.key == f"learned-{SYNTHETIC_RUC}"
    assert portal.url == BIZLINKS_URL


def test_no_provider_portal_for_another_page() -> None:
    """D267: a link that is not a provider's page gives no entry."""
    assert provider_portal_for("https://shop.example/", SYNTHETIC_RUC) is None


def test_provider_portal_is_a_valid_active_entry() -> None:
    """D267: it passes the config checks a stored entry passes, and its templates render a sample."""
    portal = provider_portal_for(BIZLINKS_URL, SYNTHETIC_RUC)

    assert portal is not None
    assert not [problem for problem in portal_entry_problems(portal.key, portal) if problem.blocking]
    assert field_problems(portal) == []


def test_provider_portal_renders_the_forms_values() -> None:
    """D267: the number is padded to eight digits, two decimals for the total, the month in the date cell."""
    portal = provider_portal_for(BIZLINKS_URL, SYNTHETIC_RUC)
    assert portal is not None
    actions = {
        action.selector: action for action in render_fields(portal, replace(SAMPLE, fecha=date(2026, 12, 5)))
    }

    assert actions["#nuSerieNumero"].value == "F001-00000123"
    assert actions["#montoImporteTotal"].value == "118.50"
    assert actions["#nuTributarioEmisor"].value == "20000000001"
    assert actions["#Documento"].value == '#Documento_panel li:text-is("Factura")'
    assert actions["#fechaEmision_input"].value == (
        '#ui-datepicker-div td[onclick*="\',11,2026,"] a:text-is("5")'
    )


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


def test_a_misread_host_in_the_strip_still_finds_the_provider_page() -> None:
    """The look-alike repair (`1` for `l`) gives the page, as portal_check drops it (D267)."""
    reading = Reading(
        fields={}, document_url=None, url_strip="sfe.biz1inks.com.pe/sfeperu/public/loginAnonimo.jsf"
    )

    assert _provider_page(reading) == BIZLINKS_URL
