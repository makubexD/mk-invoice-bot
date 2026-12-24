"""Integration tests for reading the links a receipt's link shows (D254)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Page, Request, Route, async_playwright

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.browser import link
from invoicebot.fetchers.browser.link import read_links
from invoicebot.fetchers.browser.link_protocol import MAX_LINK_CHARS, MAX_LINKS, LinkOutcome, LinkRequest
from invoicebot.fetchers.browser.session import context_options

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PORTAL = "https://portal.example.test"
_OTHER = "https://elsewhere.test"
_SIBLING = "https://api.example.test"
_START = "/consulta"
_SETTLE_MS = 2000
#: For a page whose answer only the end of the wait gives.
_SHORT_SETTLE_MS = 600
_NOT_FOUND = "<p>No se encontró resultados</p>"


def _html(body: str) -> str:
    return f"<!doctype html><html><body>{body}</body></html>"


def _adds_links_after(delay_ms: int, *paths: str) -> str:
    """A script that adds one link per path after ``delay_ms``."""
    adds = "".join(
        f"var a = document.createElement('a'); a.href = '{path}'; a.textContent = 'Archivo';"
        "document.body.appendChild(a);"
        for path in paths
    )
    return f"<script>setTimeout(function () {{ {adds} }}, {delay_ms});</script>"


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def browser() -> AsyncIterator[Browser]:
    """A headless Chromium for this module's tests."""
    async with async_playwright() as playwright:
        launched = await playwright.chromium.launch()
        yield launched
        await launched.close()


@pytest_asyncio.fixture(loop_scope="session")
async def page(browser: Browser) -> AsyncIterator[Page]:
    """A fresh page in a context made from the link helper's own options, with a short timeout."""
    context = await browser.new_context(**context_options(link._OPTIONS))
    fresh = await context.new_page()
    fresh.set_default_timeout(3000)
    yield fresh
    await context.close()


async def _serve(page: Page, pages: dict[str, str | int]) -> list[Request]:
    """Serve the portal's pages by path (a body, or a bare status) and return what the other site received."""
    elsewhere: list[Request] = []

    async def portal(route: Route) -> None:
        answer = pages.get(urlsplit(route.request.url).path, 404)
        if isinstance(answer, int):
            await route.fulfill(status=answer, body="", content_type="text/html")
        else:
            await route.fulfill(body=answer, content_type="text/html; charset=utf-8")

    async def other(route: Route) -> None:
        elsewhere.append(route.request)
        await route.fulfill(body=_html('<a href="/x">x</a>'), content_type="text/html")

    await page.context.route(f"{_PORTAL}/**", portal)
    await page.context.route(f"{_OTHER}/**", other)
    return elsewhere


def _request(settle_ms: int = _SETTLE_MS) -> LinkRequest:
    return LinkRequest(
        url=f"{_PORTAL}{_START}",
        max_bytes=MediaMaxBytes(image=1000, pdf=10_000, xml=10_000, zip=1000),
        page_timeout_ms=3000,
        settle_ms=settle_ms,
    )


async def test_links_a_script_adds_are_reported_before_the_time_is_up(page: Page) -> None:
    """D254: links the page adds by itself are reported, absolute and in page order, once they stay."""
    await _serve(page, {_START: _html(_adds_links_after(300, "/a.xml", "/doc/1"))})
    started = time.monotonic()

    report = await read_links(page, _request())

    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (f"{_PORTAL}/a.xml", f"{_PORTAL}/doc/1")
    assert time.monotonic() - started < _SETTLE_MS / 1000


async def test_links_added_late_join_the_page_s_own(page: Page) -> None:
    """D254: a link there from the start does not end the wait; the later ones are reported with it."""
    body = '<a href="/inicio">Inicio</a>' + _adds_links_after(1200, "/a.xml", "/a.pdf")
    await _serve(page, {_START: _html(body)})

    report = await read_links(page, _request())

    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (f"{_PORTAL}/inicio", f"{_PORTAL}/a.xml", f"{_PORTAL}/a.pdf")


async def test_a_page_with_only_its_own_link_reports_it_when_the_time_is_up(page: Page) -> None:
    """D254: links that were there from the start are reported only after the whole wait."""
    await _serve(page, {_START: _html('<a href="/doc.pdf">PDF</a>')})
    started = time.monotonic()

    report = await read_links(page, _request(_SHORT_SETTLE_MS))

    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (f"{_PORTAL}/doc.pdf",)
    assert time.monotonic() - started >= _SHORT_SETTLE_MS / 1000


@pytest.mark.parametrize("own_link", ["", '<a href="/inicio">Inicio</a>'], ids=["no link", "its own link"])
async def test_a_page_that_says_not_found_ends_at_once(page: Page, own_link: str) -> None:
    """D254: a not-found text with no link beyond the page's own is not found, without the wait."""
    await _serve(page, {_START: _html(own_link + _NOT_FOUND)})
    started = time.monotonic()

    report = await read_links(page, _request())

    assert report.outcome is LinkOutcome.NOT_FOUND
    assert report.links == ()
    assert time.monotonic() - started < 1


async def test_a_page_with_neither_is_nothing(page: Page) -> None:
    """D254: no link and no not-found text is nothing, after the wait."""
    await _serve(page, {_START: _html("<p>Consulta de comprobantes</p>")})

    report = await read_links(page, _request(1000))

    assert report.outcome is LinkOutcome.NOTHING
    assert report.links == ()


async def test_only_short_https_links_on_the_site_are_kept(page: Page) -> None:
    """D254: a link off the site, not https, hidden, too long or to the page itself is left out."""
    prefix = f"{_PORTAL}/"
    longest = prefix + "a" * (MAX_LINK_CHARS - len(prefix))
    too_long = longest + "a"
    body = (
        f'<a href="{_OTHER}/doc.pdf">otro sitio</a>'
        '<a href="javascript:void(0)">script</a>'
        '<a href="http://portal.example.test/doc.pdf">http</a>'
        '<a href="/oculto.pdf" style="display:none">oculto</a>'
        f'<a href="{too_long}">largo</a>'
        f'<a href="{_START}">esta página</a>'
        f'<a href="{_START}#arriba">arriba</a>'
        f'<a href="{_SIBLING}/doc.pdf">PDF</a>'
        f'<a href="{longest}">justo</a>'
        f'<a href="{_SIBLING}/doc.pdf">PDF otra vez</a>'
    )
    await _serve(page, {_START: _html(body)})

    report = await read_links(page, _request(_SHORT_SETTLE_MS))

    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (f"{_SIBLING}/doc.pdf", longest)


async def test_a_script_from_another_site_is_not_requested(page: Page) -> None:
    """D254: what the page asks from another site is aborted, and its links are still read."""
    body = f'<script src="{_OTHER}/rastreo.js"></script><a href="/doc.pdf">PDF</a>'
    elsewhere = await _serve(page, {_START: _html(body)})

    report = await read_links(page, _request(_SHORT_SETTLE_MS))

    assert elsewhere == []
    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (f"{_PORTAL}/doc.pdf",)


async def test_a_page_that_moves_within_the_site_is_read_again(page: Page) -> None:
    """D254: a page that navigates by itself to another page of the site is read there, not failed."""
    pages: dict[str, str | int] = {
        _START: _html("<script>location.href = '/resultado';</script>"),
        "/resultado": _html(_adds_links_after(100, "/doc.pdf")),
    }
    await _serve(page, pages)

    report = await read_links(page, _request())

    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (f"{_PORTAL}/doc.pdf",)


async def test_a_page_that_leaves_for_another_site_is_nothing(page: Page) -> None:
    """D254: a page that sends the browser to another site is not followed there."""
    script = f"<script>location.replace('{_OTHER}/');</script>"
    elsewhere = await _serve(page, {_START: _html(script)})

    report = await read_links(page, _request(_SHORT_SETTLE_MS))

    assert report.outcome is LinkOutcome.NOTHING
    assert report.links == ()
    assert elsewhere == []


@pytest.mark.parametrize(
    ("status", "outcome"),
    [(503, LinkOutcome.BUSY), (429, LinkOutcome.BUSY), (404, LinkOutcome.NOTHING)],
)
async def test_an_answer_that_is_no_page_ends_the_read(page: Page, status: int, outcome: LinkOutcome) -> None:
    """D254: 429 and 5xx are busy, to try again; any other status outside 2xx is nothing."""
    await _serve(page, {_START: status})
    started = time.monotonic()

    report = await read_links(page, _request())

    assert report.outcome is outcome
    assert time.monotonic() - started < 1


async def test_a_link_that_answers_with_a_download_is_technical(page: Page) -> None:
    """D254: a link whose answer is a download leaves no page to read: the read ends technical."""

    async def download(route: Route) -> None:
        await route.fulfill(
            body=b"%PDF-1.4 synthetic",
            content_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="doc.pdf"'},
        )

    await page.context.route(f"{_PORTAL}/**", download)

    report = await read_links(page, _request())

    assert report.outcome is LinkOutcome.TECHNICAL
    assert report.links == ()


async def test_a_page_with_many_links_reports_the_first_twenty(page: Page) -> None:
    """D254: a report holds at most MAX_LINKS links, the first in page order."""
    body = "".join(f'<a href="/doc/{n}">{n}</a>' for n in range(25))
    await _serve(page, {_START: _html(body)})

    report = await read_links(page, _request(_SHORT_SETTLE_MS))

    assert report.outcome is LinkOutcome.LINKS
    assert report.links == tuple(f"{_PORTAL}/doc/{n}" for n in range(MAX_LINKS))
