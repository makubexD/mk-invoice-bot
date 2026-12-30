"""Tests for the open-portal link of BR-F07 and BR-F13 (D208)."""

from __future__ import annotations

from invoicebot.config.models import Portal
from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading
from invoicebot.fetchers.base import FetchReason
from invoicebot.fetchers.chain import Attempt
from invoicebot.pipeline.manual_message import PORTAL_FETCHER
from invoicebot.pipeline.portal_link import copy_values_line, open_portal_link
from invoicebot.rules.messages_es import LINK_OPEN_PORTAL

PORTAL_URL = "https://portal.ejemplo.pe/consulta"
TAUGHT_URL = "https://portal.ejemplo.pe/ensenado"


def _portal(url: str | None = PORTAL_URL, *, allow_http: bool = False) -> Portal:
    return Portal(key="synthetic_portal", adapter="generic_form", url=url, allow_http=allow_http)


def _attempt(reason: FetchReason, fetcher: str = PORTAL_FETCHER) -> Attempt:
    return Attempt(fetcher=fetcher, reason=reason)


def test_captcha_unsolvable_links_the_portal_url() -> None:
    """D208: a captcha the bot cannot solve links the portal's https URL."""
    link = open_portal_link([_attempt(FetchReason.CAPTCHA_UNSOLVABLE)], _portal(), None)
    assert link is not None
    assert (link.title, link.url) == (LINK_OPEN_PORTAL, PORTAL_URL)


def test_captcha_timeout_links_the_portal_url() -> None:
    """BR-F29, D208: a captcha the sender did not answer in time links the portal's https URL."""
    link = open_portal_link([_attempt(FetchReason.CAPTCHA_TIMEOUT)], _portal(), None)
    assert link is not None
    assert (link.title, link.url) == (LINK_OPEN_PORTAL, PORTAL_URL)


def test_portal_inactive_links_the_portal_url() -> None:
    """D208: an inactive portal links its https URL."""
    link = open_portal_link([_attempt(FetchReason.PORTAL_INACTIVE)], _portal(), None)
    assert link is not None
    assert link.url == PORTAL_URL


def test_http_portal_url_gives_no_link() -> None:
    """D208: a portal URL that is not https gives no link."""
    portal = _portal("http://portal.ejemplo.pe/consulta", allow_http=True)
    assert open_portal_link([_attempt(FetchReason.CAPTCHA_UNSOLVABLE)], portal, None) is None


def test_http_portal_url_falls_back_to_the_taught_url() -> None:
    """D208: a portal URL that is not https gives way to the approved taught link."""
    portal = _portal("http://portal.ejemplo.pe/consulta", allow_http=True)
    link = open_portal_link([_attempt(FetchReason.CAPTCHA_UNSOLVABLE)], portal, TAUGHT_URL)
    assert link is not None
    assert link.url == TAUGHT_URL


def test_no_portal_links_the_taught_url() -> None:
    """D208: no portal entry and an approved taught link links the taught URL."""
    link = open_portal_link([_attempt(FetchReason.NO_PORTAL)], None, TAUGHT_URL)
    assert link is not None
    assert (link.title, link.url) == (LINK_OPEN_PORTAL, TAUGHT_URL)


def test_no_portal_without_taught_url_gives_no_link() -> None:
    """D208: no portal entry and no taught link gives no link."""
    assert open_portal_link([_attempt(FetchReason.NO_PORTAL)], None, None) is None


def test_portal_url_wins_over_taught_url() -> None:
    """D208: with a portal entry and a taught link, the portal's URL is used."""
    link = open_portal_link([_attempt(FetchReason.CAPTCHA_UNSOLVABLE)], _portal(), TAUGHT_URL)
    assert link is not None
    assert link.url == PORTAL_URL


def test_not_found_gives_no_link() -> None:
    """D208: a portal that answered "not found" gives no link."""
    assert open_portal_link([_attempt(FetchReason.NOT_FOUND)], _portal(), TAUGHT_URL) is None


def test_no_portal_attempt_gives_no_link() -> None:
    """D208: without a portal_registry attempt there is no link."""
    attempts = [_attempt(FetchReason.CAPTCHA_UNSOLVABLE, fetcher="sunat_sol")]
    assert open_portal_link(attempts, _portal(), TAUGHT_URL) is None


def test_last_portal_attempt_decides() -> None:
    """D208: the last portal attempt's reason decides, not an earlier one."""
    attempts = [_attempt(FetchReason.TECHNICAL), _attempt(FetchReason.CAPTCHA_UNSOLVABLE)]
    link = open_portal_link(attempts, _portal(), None)
    assert link is not None
    assert link.url == PORTAL_URL


def _reading(**values: str) -> Reading:
    return Reading(
        fields={k: Field(value=v, source="qr", confidence=FULL_CONFIDENCE) for k, v in values.items()},
        document_url=None,
    )


_FULL = {
    "ruc_emisor": "20000000001",
    "tipo": "01",
    "serie": "F001",
    "numero": "123",
    "fecha_emision": "2026-11-20",
    "total": "45.5",
}


def test_copy_values_line_of_a_full_reading() -> None:
    """D219: BR-F21 lists the RUC, the document, the date and the total with two decimals."""
    assert copy_values_line(_reading(**_FULL)) == (
        "Copia estos datos: RUC 20000000001 · Factura F001-123 · 20/11/2026 · S/ 45.50"
    )


def test_copy_values_line_carries_the_buyer_ruc_after_the_issuer() -> None:
    """D219: a buyer RUC is listed, since some portals ask for it."""
    assert copy_values_line(_reading(**_FULL, num_doc_adq="20000000002")) == (
        "Copia estos datos: RUC 20000000001 · RUC del cliente 20000000002 · Factura F001-123 · 20/11/2026"
        " · S/ 45.50"
    )


def test_copy_values_line_adds_nothing_for_a_dni_buyer() -> None:
    """D219: a boleta's DNI is not a RUC and is left out."""
    assert copy_values_line(_reading(**_FULL, num_doc_adq="12345678")) == (
        "Copia estos datos: RUC 20000000001 · Factura F001-123 · 20/11/2026 · S/ 45.50"
    )


def test_copy_values_line_without_a_total_leaves_out_its_separator() -> None:
    """D219: a missing total drops its part with the separator."""
    values = {k: v for k, v in _FULL.items() if k != "total"}
    assert copy_values_line(_reading(**values)) == (
        "Copia estos datos: RUC 20000000001 · Factura F001-123 · 20/11/2026"
    )


def test_copy_values_line_with_no_values_is_empty() -> None:
    """D219: no known value gives no line."""
    assert copy_values_line(_reading()) == ""
