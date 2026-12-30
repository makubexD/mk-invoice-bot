"""Fill a generic portal form and download an invoice's files (S10.2, R-5.8).

The portal file drives everything: each field's template is rendered over the
invoice's values, then typed, selected, picked or clicked. Expected outcomes
come back as reason codes; Playwright errors never escape this module.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from playwright.async_api import Download, Page, Route, WebSocketRoute
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from invoicebot.config.models import (
    MediaMaxBytes,
    Portal,
)
from invoicebot.fetchers.base import FetchedFile, FetchInvoice, FetchReason, FetchResult
from invoicebot.fetchers.browser.fields import FieldAction, render_fields
from invoicebot.fetchers.browser.zipped_xml import unzip_xml
from invoicebot.fetchers.provider_portals import provider_host

type DownloadKind = Literal["pdf", "xml"]

_CALENDAR_STEPS = 24
_CHUNK_SIZE = 1024 * 1024
#: A download named for the other kind is a stray from an earlier click: La Leña's PDF
#: button fires its download twice, and the second landed in the XML slot (2026-11-13).
_OTHER_KIND_SUFFIX = {"pdf": ".xml", "xml": ".pdf"}


#: Schemes that name no host and send nothing over the network.
_LOCAL_SCHEMES = frozenset({"about", "blob", "data"})


class TechnicalFailure(Exception):
    """An expected technical failure inside one fetch attempt."""


@dataclass
class HostPin:
    """The one host a provider's fetch may talk to, and whether the page tried to leave it (D267)."""

    host: str
    #: Set when a top-level navigation to another host was aborted.
    left_host: bool = False

    def allows(self, url: str) -> bool:
        """Return whether ``url`` is on the pinned host exactly, or names no host at all."""
        parts = urlsplit(url)
        if parts.scheme in _LOCAL_SCHEMES:
            return True
        return (parts.hostname or "").lower() == self.host

    def require_page_on_host(self, page: Page) -> None:
        """Raise ``TechnicalFailure`` when the page is on another host."""
        if not self.allows(page.url):
            raise TechnicalFailure


async def pin_to_host(page: Page, host: str) -> HostPin:
    """Abort every request and WebSocket of the page's context off ``host``, exactly (D267).

    A provider's form is one public page that many issuers' invoice values are typed into, so
    the page, a redirect or one of its scripts must not carry them to any other host. This is the
    pattern of the probe's ``guard_site`` (D193, D221) with the exact host in place of its site:
    the routes are the context's, so a popup is pinned too.
    """
    pin = HostPin(host)

    async def handle(route: Route) -> None:
        request = route.request
        if pin.allows(request.url):
            await route.fallback()
            return
        if request.is_navigation_request() and request.frame.parent_frame is None:
            pin.left_host = True
        await route.abort()

    async def handle_socket(socket: WebSocketRoute) -> None:
        if pin.allows(socket.url):
            socket.connect_to_server()
        else:
            await socket.close()

    await page.context.route("**/*", handle)
    await page.context.route_web_socket("**/*", handle_socket)
    return pin


async def fill_and_download(
    page: Page,
    portal: Portal,
    invoice: FetchInvoice,
    out_dir: Path,
    max_bytes: MediaMaxBytes,
) -> FetchResult:
    """Fill the portal's form, submit it and save the invoice's files (R-5.8).

    A technical or timed-out attempt removes the files it had already saved,
    so ``out_dir`` holds a file only when the attempt succeeds.
    """
    try:
        actions = render_fields(portal, invoice)
    except ValueError:
        return empty_result(portal, FetchReason.TECHNICAL)
    saved: list[Path] = []
    host = provider_host(portal.url)
    pin = None if host is None else await pin_to_host(page, host)
    return await guard_attempt(
        portal, saved, lambda: _fetch(page, portal, actions, out_dir, max_bytes, saved, pin)
    )


async def guard_attempt[T](
    portal: Portal,
    saved: list[Path],
    attempt: Callable[[], Awaitable[T]],
) -> T | FetchResult:
    """Run one attempt; an expected failure or Playwright error becomes a result (R-5.8).

    A timeout gives ``timeout`` and every other failure ``technical``. Both remove the
    files in ``saved`` first.
    """
    try:
        return await attempt()
    except TechnicalFailure:
        _remove(saved)
        return empty_result(portal, FetchReason.TECHNICAL)
    except PlaywrightTimeoutError:
        _remove(saved)
        return empty_result(portal, FetchReason.TIMEOUT)
    except PlaywrightError:
        _remove(saved)
        return empty_result(portal, FetchReason.TECHNICAL)


async def _fetch(  # noqa: PLR0913  the page, the portal, the files and the pin travel together
    page: Page,
    portal: Portal,
    actions: list[FieldAction],
    out_dir: Path,
    max_bytes: MediaMaxBytes,
    saved: list[Path],
    pin: HostPin | None = None,
) -> FetchResult:
    """Go to the portal, fill the form, submit it, and save what it downloads.

    A pinned (provider) page must stay on its host after loading and after the submit, and a
    top-level navigation the pin aborted makes the attempt technical, not a timeout (D267).
    """
    if portal.url is None:
        raise TechnicalFailure
    await page.goto(portal.url)
    if pin is not None:
        pin.require_page_on_host(page)
    await fill_form(page, actions)
    if portal.submit is None:
        raise TechnicalFailure
    await page.locator(portal.submit).click()
    if pin is None:
        return await read_result(page, portal, out_dir, max_bytes, saved)
    pin.require_page_on_host(page)
    try:
        return await read_result(page, portal, out_dir, max_bytes, saved)
    except PlaywrightTimeoutError:
        if pin.left_host:
            raise TechnicalFailure from None
        raise


async def fill_form(page: Page, actions: list[FieldAction]) -> None:
    """Perform the rendered field actions (types, selects, picks, calendars) on the loaded page.

    Args:
        page: The page showing the portal's form.
        actions: The rendered actions, in the portal file's order.
    """
    for action in actions:
        await _perform(page, action)


async def read_result(
    page: Page,
    portal: Portal,
    out_dir: Path,
    max_bytes: MediaMaxBytes,
    saved: list[Path],
) -> FetchResult:
    """Wait for the not-found marker or the download controls on the loaded page and save the files.

    Args:
        page: The page that shows the result, already submitted.
        portal: The portal whose result selectors are read.
        out_dir: Where the files are saved.
        max_bytes: The size limit for each kind of file.
        saved: Receives each path saved, so the caller can remove them on failure.

    Raises:
        TechnicalFailure: the portal names no download, or a download is missing or too big.
    """
    selectors = download_selectors(portal)
    if not selectors:
        raise TechnicalFailure
    if await _wait_for_result(page, portal, selectors[0][1]):
        return empty_result(portal, FetchReason.NOT_FOUND_YET)
    files = [
        await _download_one(page, kind, selector, out_dir, max_bytes, saved)
        for kind, selector in selectors
        if await page.locator(selector).filter(visible=True).count() > 0
    ]
    if len(files) != len(selectors):
        raise TechnicalFailure
    return FetchResult(reason=FetchReason.OK, files=tuple(files), portal_key=portal.key)


def download_selectors(portal: Portal) -> list[tuple[DownloadKind, str]]:
    """The download controls the portal file names, in pdf-then-xml order."""
    if portal.downloads is None:
        return []
    selectors: list[tuple[DownloadKind, str]] = []
    if portal.downloads.pdf is not None:
        selectors.append(("pdf", portal.downloads.pdf))
    if portal.downloads.xml is not None:
        selectors.append(("xml", portal.downloads.xml))
    return selectors


async def _wait_for_result(page: Page, portal: Portal, first_download: str) -> bool:
    """Wait for a download control or the not-found marker; ``True`` means not found.

    A shown download wins over a shown marker: a learned marker matches loose phrases that a
    result page's help text may hold (D219).
    """
    # Only a shown control counts: a result page may hold its buttons hidden from the start (D267).
    download = page.locator(first_download).filter(visible=True)
    if portal.not_found is None:
        await download.first.wait_for(state="visible")
        return False
    not_found = page.locator(portal.not_found).filter(visible=True)
    await download.or_(not_found).first.wait_for(state="visible")
    return await not_found.first.is_visible() and not await download.first.is_visible()


async def _perform(page: Page, action: FieldAction) -> None:
    """Perform one rendered field action on the page."""
    locator = page.locator(action.selector)
    match action.kind:
        case "fill":
            await locator.fill(action.value)
        case "select":
            await locator.select_option(action.value)
        case "pick":
            await locator.click()
            await page.locator(action.value).click()
        case "calendar":
            await _calendar(page, action)


async def _calendar(page: Page, action: FieldAction) -> None:
    """Open the date picker and step back until the invoice's day shows, then click it."""
    if action.prev is None or not await click_calendar_day(page, action.selector, action.value, action.prev):
        raise TechnicalFailure


async def click_calendar_day(page: Page, control: str, cell: str, prev: str) -> bool:
    """Open a date picker, step back with ``prev`` until ``cell`` shows, then click it.

    Returns False when the cell has not shown after two years of steps; the probe
    shares this with the fetch (D219).

    Raises:
        PlaywrightError: the picker could not be opened or stepped.
    """
    await page.locator(control).click()
    day = page.locator(cell)
    for _ in range(_CALENDAR_STEPS):
        if await day.count() > 0:
            await day.click()
            return True
        await page.locator(prev).click()
    return False


async def _download_one(
    page: Page,
    kind: DownloadKind,
    selector: str,
    out_dir: Path,
    max_bytes: MediaMaxBytes,
    saved: list[Path],
) -> FetchedFile:
    """Click one download control, save the file, and reject it if it is too big.

    A download whose name carries the other kind's suffix is skipped, so a late duplicate
    of the previous click is never saved as this kind.
    """

    def is_this_kind(download: Download) -> bool:
        return Path(download.suggested_filename).suffix.lower() != _OTHER_KIND_SUFFIX[kind]

    async with page.expect_download(predicate=is_this_kind) as info:
        await page.locator(selector).filter(visible=True).first.click()
    download = await info.value
    path = out_dir / kind
    saved.append(path)
    await download.save_as(path)
    if kind == "xml":
        try:
            unzip_xml(path, max_bytes.xml, max_bytes.zip)
        except ValueError:
            raise TechnicalFailure from None
    size = path.stat().st_size
    if size > _limit(max_bytes, kind):
        raise TechnicalFailure
    return FetchedFile(kind=kind, path=path, size=size, sha256=file_sha256(path))


def _limit(max_bytes: MediaMaxBytes, kind: DownloadKind) -> int:
    """The most bytes the kind's limit allows."""
    return max_bytes.pdf if kind == "pdf" else max_bytes.xml


def file_sha256(path: Path) -> str:
    """The SHA-256 hex digest of a file, read in bounded chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remove(paths: list[Path]) -> None:
    """Delete the files this attempt saved."""
    for path in paths:
        path.unlink(missing_ok=True)


def empty_result(portal: Portal, reason: FetchReason) -> FetchResult:
    """A result with no files, always keyed to this portal."""
    return FetchResult(reason=reason, files=(), portal_key=portal.key)
