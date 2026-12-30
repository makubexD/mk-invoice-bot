"""The link helper entry: open one link and print the links its page shows (D254, R-9.16).

Run as ``python -m invoicebot.fetchers.browser.link``. It reads one ``LinkRequest``
from stdin, runs :func:`read_links` behind the guard proxy with no ``http`` host and
images off, and prints one ``LinkReport`` line. The helper types, clicks and submits
nothing. Nothing from the page is logged; a failure prints only its class name and the
helper exits 0.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated
from urllib.parse import urldefrag, urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import BaseModel, ConfigDict, Field

from invoicebot.fetchers.browser.field_match import fold
from invoicebot.fetchers.browser.link_protocol import (
    MAX_LINKS,
    LinkOutcome,
    LinkReport,
    LinkRequest,
    is_link_text,
)
from invoicebot.fetchers.browser.probe_fill import guard_site
from invoicebot.fetchers.browser.probe_form import approved_host_of
from invoicebot.fetchers.browser.probe_protocol import NOT_FOUND_PHRASES
from invoicebot.fetchers.browser.protocol import BadRequest, error_class_of, parse_helper_args
from invoicebot.fetchers.browser.session import BrowseOptions, browse, emit, limit_resources, read_request
from invoicebot.net.guard import GuardReason
from invoicebot.net.site import is_approved_host

__all__ = ["guarded_report", "main", "read_links"]

logger = logging.getLogger(__name__)

#: Outcomes a block of a navigated host turns into ``guard_blocked``.
BLOCKABLE_OUTCOMES = frozenset({LinkOutcome.TECHNICAL, LinkOutcome.BUSY, LinkOutcome.NOTHING})
#: The helper never reaches a plain ``http`` host, needs no images and only reads links: no download.
_OPTIONS = BrowseOptions(http_hosts=frozenset(), allow_images=False, accept_downloads=False)
#: How often the page is read while it settles.
_POLL_MS = 200
#: The reads in a row with the same links that end the wait.
_STABLE_READS = 5
_HTTPS = "https"
_MAX_TEXT = 20000
_MAX_PAGE_LINKS = 200
_MAX_HREF = 2000

#: Reads the page: its text and the absolute address of each visible link.
_READ_JS = """() => {
  const visible = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const links = [...document.querySelectorAll('a[href]')].filter(visible).slice(0, 200)
    .map((el) => String(el.href).slice(0, 2000));
  return {text: (document.body ? document.body.innerText : '').slice(0, 20000), links};
}"""


class _RawPage(BaseModel):
    """What the page script reported; page data, so untrusted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(max_length=_MAX_TEXT)
    links: tuple[Annotated[str, Field(max_length=_MAX_HREF)], ...] = Field(max_length=_MAX_PAGE_LINKS)


@dataclass(frozen=True)
class _Read:
    """One read of the page: whether it says not found, and its links on the link's site."""

    not_found: bool
    links: tuple[str, ...]


@dataclass
class _Watch:
    """What the reads have shown so far."""

    #: The links of the first read that worked: the page's own (a logo, a menu).
    own: frozenset[str] | None = None
    #: The links of the newest read that worked.
    last: tuple[str, ...] = ()
    #: How many reads in a row showed ``last``.
    same: int = 0
    #: The newest error of the navigation or of a read.
    error: PlaywrightError | None = None


_NOTHING = LinkReport(outcome=LinkOutcome.NOTHING)


async def read_links(page: Page, request: LinkRequest) -> LinkReport:
    """Open the link and report the links its page shows on the link's own site (D254).

    A request or WebSocket the page makes off the link's site is aborted. The page is
    read until its links stop changing, it says not found, or ``settle_ms`` has passed.
    """
    site = approved_host_of(request.url)
    blocked: list[str] = []
    watch = _Watch()
    await guard_site(page, site, blocked)
    stop = await _open(page, request.url, watch)
    if stop is not None:
        return LinkReport(outcome=stop)
    if watch.error is not None and not _is_loaded(page.url):
        # The navigation failed and left no page, so no script can bring one.
        return _unread(watch, blocked)
    report = await _settle(page, site, request.settle_ms, watch)
    if report is not None:
        return report
    if watch.own is None:
        return _unread(watch, blocked)
    return LinkReport(outcome=LinkOutcome.LINKS, links=watch.last) if watch.last else _NOTHING


async def _open(page: Page, url: str, watch: _Watch) -> LinkOutcome | None:
    """Go to the link; return the outcome that ends the read, None to go on reading.

    A page that searches by itself can interrupt its own navigation, so an error that is
    no timeout is kept in ``watch`` and the reads go on.
    """
    try:
        response = await page.goto(url)
    except PlaywrightTimeoutError:
        return LinkOutcome.BUSY
    except PlaywrightError as error:
        watch.error = error
        return None
    if response is None or response.ok:
        return None
    busy = (
        response.status == HTTPStatus.TOO_MANY_REQUESTS or response.status >= HTTPStatus.INTERNAL_SERVER_ERROR
    )
    return LinkOutcome.BUSY if busy else LinkOutcome.NOTHING


async def _settle(page: Page, site: str, settle_ms: int, watch: _Watch) -> LinkReport | None:
    """Read the page every ``_POLL_MS``; return the report that ends the wait, None when the time is up."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settle_ms / 1000
    while loop.time() < deadline:
        if not _on_site(page.url, site):
            return _NOTHING
        read = await _read(page, site, watch)
        report = None if read is None else _judge(read, watch)
        if report is not None:
            return report
        await page.wait_for_timeout(_POLL_MS)
    return None


def _is_loaded(page_url: str) -> bool:
    """Whether the page holds a document from the web, not the blank or error page of a failed navigation."""
    return page_url.startswith(("https:", "http:"))


def _on_site(url: str, site: str) -> bool:
    """Whether ``url`` is on the site of the link the helper opened."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return False
    return is_approved_host((host or "").lower(), site)


async def _read(page: Page, site: str, watch: _Watch) -> _Read | None:
    """Read the page once; None when the page navigated under the read."""
    page_url = urldefrag(page.url).url
    try:
        raw = _RawPage.model_validate(await page.evaluate(_READ_JS))
    except PlaywrightTimeoutError:
        # A timeout is no navigation under the read: it ends the helper as a failure.
        raise
    except PlaywrightError as error:
        watch.error = error
        return None
    text = fold(raw.text)
    return _Read(
        any(phrase in text for phrase in NOT_FOUND_PHRASES), tuple(_kept_links(raw.links, page_url, site))
    )


def _kept_links(hrefs: Sequence[str], page_url: str, site: str) -> list[str]:
    """Return the page's links that may be reported, without their fragment, in order, at most ``MAX_LINKS``.

    An address no parser reads (``https://[abc#x``) is skipped: one broken anchor must not fail the read.
    """
    links: list[str] = []
    for href in hrefs:
        try:
            link = urldefrag(href).url
        except ValueError:
            continue
        if _is_kept(link, site) and link != page_url and link not in links:
            links.append(link)
    return links[:MAX_LINKS]


def _is_kept(link: str, site: str) -> bool:
    """Whether a link may be reported: https, on the link's site, short visible ASCII."""
    return link.startswith(f"{_HTTPS}://") and is_link_text(link) and _on_site(link, site)


def _judge(read: _Read, watch: _Watch) -> LinkReport | None:
    """Note the read in ``watch`` and return the report it settles, None to read again."""
    if watch.own is None:
        watch.own = frozenset(read.links)
    watch.same = watch.same + 1 if read.links == watch.last else 1
    watch.last = read.links
    beyond_own = any(link not in watch.own for link in read.links)
    if not beyond_own and read.not_found:
        return LinkReport(outcome=LinkOutcome.NOT_FOUND)
    if beyond_own and watch.same >= _STABLE_READS:
        return LinkReport(outcome=LinkOutcome.LINKS, links=read.links)
    return None


def _unread(watch: _Watch, blocked: list[str]) -> LinkReport:
    """Return the report of a page no read ever worked on."""
    if blocked:
        # Our own guard aborted the navigation: the site sent nothing.
        return _NOTHING
    error_class = None if watch.error is None else error_class_of(watch.error)
    return LinkReport(outcome=LinkOutcome.TECHNICAL, error_class=error_class)


def guarded_report(report: LinkReport, block: GuardReason | None) -> LinkReport:
    """Promote a technical, busy or nothing report to ``guard_blocked`` after a block (R-5.10)."""
    if block is None or report.outcome not in BLOCKABLE_OUTCOMES:
        return report
    return LinkReport(outcome=LinkOutcome.GUARD_BLOCKED)


def main() -> int:
    """Read the request, read one page and print its report (D254)."""
    try:
        chromium_sandbox = parse_helper_args(sys.argv[1:])
        request = read_request(LinkRequest)
    except BadRequest:
        emit(LinkReport(outcome=LinkOutcome.TECHNICAL))
        return 0
    limit_resources(request.max_bytes)
    try:
        report, block = asyncio.run(
            browse(
                _OPTIONS,
                request.page_timeout_ms,
                lambda page: read_links(page, request),
                chromium_sandbox=chromium_sandbox,
            )
        )
    except Exception as error:  # top-level boundary: a page error must not print page text (R-9.16, D169)
        logger.error("link helper failed: %s", type(error).__name__)
        emit(LinkReport(outcome=LinkOutcome.TECHNICAL, error_class=error_class_of(error)))
    else:
        emit(guarded_report(report, block))
    return 0


if __name__ == "__main__":
    sys.exit(main())
