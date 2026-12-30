"""Tests for the provider query pages (D267)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from invoicebot.config.checks import portal_entry_problems
from invoicebot.fetchers.browser.fields import SAMPLE, field_problems, render_fields
from invoicebot.fetchers.provider_portals import (
    BIZLINKS_URL,
    is_provider_page,
    provider_portal_for,
    resolve_provider_entry,
)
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


@pytest.mark.parametrize(
    "url",
    [
        "https://[abc",
        "https://sfe.biz[inks.com.pe/sfeperu/public/loginAnonimo.jsf",
        "https://sfe.bizlinks.com.pe]/x",
        "https://\u2100.com/",
    ],
)
def test_a_link_urlsplit_cannot_parse_is_no_provider_page(url: str) -> None:
    """D267: a QR link that raises in ``urlsplit`` answers False, so it cannot fail the fetch job."""
    assert is_provider_page(url) is False


def test_resolver_takes_the_provider_link_and_none_otherwise() -> None:
    """D267: one resolver rebuilds the entry for the fetch, the broken gap and the gap re-check."""
    entry = resolve_provider_entry("https://shop.example/", BIZLINKS_URL, ruc_emisor=SYNTHETIC_RUC)

    assert entry is not None
    assert entry.key == f"learned-{SYNTHETIC_RUC}"
    assert resolve_provider_entry("https://shop.example/", None, ruc_emisor=SYNTHETIC_RUC) is None
    assert resolve_provider_entry(None, None, ruc_emisor=SYNTHETIC_RUC) is None


def test_resolver_finds_a_provider_link_in_either_position() -> None:
    """D267: the receipt's link is tried first and the stored link after it, inside the resolver."""
    from_receipt = resolve_provider_entry(BIZLINKS_URL, None, ruc_emisor=SYNTHETIC_RUC)
    from_stored = resolve_provider_entry("https://shop.example/", BIZLINKS_URL, ruc_emisor=SYNTHETIC_RUC)

    assert from_receipt is not None
    assert from_stored is not None
    assert from_receipt.url == from_stored.url == BIZLINKS_URL
