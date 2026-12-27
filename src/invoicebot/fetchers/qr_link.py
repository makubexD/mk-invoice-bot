"""The ``qr_link`` fetcher: follow a receipt's own QR link to a portal the bot does not know (D254).

The link is trusted only as far as the receipt itself points at it, and a file only by its
own content. The fetcher tries the issuer's learned link and the receipt's link, written a
few ways. Each try first asks for the link itself, in case it is the file; unless a file was
kept or a PDF came, the link helper opens it and the links its page shows on the same site are
downloaded through the guarded client. A PDF is kept when its text names the receipt and its issuer, an XML
when it matches the receipt. Logs carry outcome names, counts and exception class names:
never a link, a host or a receipt value (R-9.16).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

import httpx

from invoicebot.config.checks import MANUAL_PORTAL
from invoicebot.config.models import MediaMaxBytes, StoreDirectory
from invoicebot.fetchers.base import FetchedFile, FetchInvoice, FetchReason, FetchResult
from invoicebot.fetchers.browser.link_protocol import LinkOutcome
from invoicebot.fetchers.link_opener import LinkOpener
from invoicebot.fetchers.link_template import Candidate, FollowedLink, LinkTemplate, candidates, filled
from invoicebot.fetchers.pdf_match import names_invoice
from invoicebot.fetchers.portal import sha256_hex, xml_data_reason
from invoicebot.fetchers.qr_url import (
    BodyTooLarge,
    TooManyRedirects,
    UnreadableBody,
    classify,
    download,
    https_host,
    is_allowed,
)
from invoicebot.kernel.files import FileReader
from invoicebot.net.http import GuardBlocked
from invoicebot.net.site import is_approved_host
from invoicebot.net.taught_url import taught_url_refusal

logger = logging.getLogger(__name__)

#: The name this fetcher uses in a flow's ``fetchers`` list (D254).
QR_LINK_FETCHER = "qr_link"
#: The most of a page's links one try asks for.
MAX_TRY_DOWNLOADS = 8
#: The most page links one fetch asks for, over all its tries.
MAX_FETCH_DOWNLOADS = 16
#: The opens that may end ``busy`` or ``technical`` before the fetch gives up.
MAX_BROKEN_OPENS = 2

_PLAIN_HOST = re.compile(r"[a-z0-9.-]+")
#: A link whose address holds one of these is asked for before the page's other links.
_FILE_WORDS = ("pdf", "xml")
_BROKEN_OUTCOMES = frozenset({LinkOutcome.BUSY, LinkOutcome.TECHNICAL})


@dataclass(frozen=True)
class LearnedLink:
    """What is known of an issuer's link: its template, and whether it is approved or vetoed (D254)."""

    template: LinkTemplate | None
    approved: bool
    rejected: bool


class LearnedLinks(Protocol):
    """Reads the link learned for an issuer (D254)."""

    async def link_for(self, ruc_emisor: str) -> LearnedLink | None:
        """Return the issuer's learned link, ``None`` when there is none.

        Implementers hold no resource, such as a database connection, across the fetch.
        """
        ...


@dataclass(frozen=True)
class QrLinkDeps:
    """What the fetcher works with: the guarded client, the opener, the learned links and its limits."""

    http: httpx.AsyncClient
    opener: LinkOpener
    learned: LearnedLinks
    reader: FileReader
    #: Hosts ``qr_url`` fetches itself; a link on one of them is not followed here.
    known_hosts: frozenset[str]
    #: Issuers whose store card settles the fetch (an active portal, or `manual`); the store directory
    #: decides for them (D257).
    served_rucs: frozenset[str]
    max_bytes: MediaMaxBytes
    timeout_s: float


def issuers_served(directory: StoreDirectory) -> frozenset[str]:
    """Return the issuers whose store card settles the fetch: an active portal, or `manual` (D257)."""
    return frozenset(
        ruc
        for ruc, store in directory.stores.items()
        if store.portal == MANUAL_PORTAL
        or (store.portal in directory.portals and directory.portals[store.portal].status == "active")
    )


def followable(url: str) -> bool:
    """Whether ``url`` may be tried: a taught link's limits, no backslash and a plain host (D254)."""
    if taught_url_refusal(url) is not None or "\\" in url:
        return False
    host = https_host(url)
    return host is not None and _PLAIN_HOST.fullmatch(host) is not None


@dataclass
class _Run:
    """One fetch's state: the links asked for, the hosts refused, the opens that broke and the files kept."""

    invoice: FetchInvoice
    out_dir: Path
    asked: set[str] = field(default_factory=set)
    #: Hosts the request guard refused; a host that no longer resolves is one.
    blocked_hosts: set[str] = field(default_factory=set)
    downloads: int = 0
    opens: int = 0
    broken: int = 0
    pdf: FetchedFile | None = None
    xml: FetchedFile | None = None

    @property
    def files(self) -> tuple[FetchedFile, ...]:
        """The files kept so far."""
        return tuple(file for file in (self.pdf, self.xml) if file is not None)

    @property
    def complete(self) -> bool:
        """Whether nothing is left to look for: a PDF, and an XML when the flow needs one."""
        return self.pdf is not None and (self.xml is not None or not self.invoice.xml_required)

    def discard(self) -> None:
        """Remove the files kept, so a fetch that ends without files leaves none behind."""
        for file in self.files:
            file.path.unlink(missing_ok=True)
        self.pdf = self.xml = None


class QrLinkFetcher:
    """Fetch an invoice's files by following its QR link, or the link learned for its issuer (D254)."""

    def __init__(self, deps: QrLinkDeps) -> None:
        self._deps = deps

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Try each link for ``invoice`` and report why; a fetch without files leaves none in ``out_dir``."""
        tries, own_host = await self._plan(invoice)
        if not tries:
            return FetchResult(FetchReason.NO_URL, (), None)
        run = _Run(invoice, out_dir)
        try:
            async with asyncio.timeout(self._deps.timeout_s):
                result = await self._follow(tries, own_host, run)
        except TimeoutError:
            result = FetchResult(FetchReason.TIMEOUT, (), None)
        if not result.ok:
            run.discard()
        logger.info(
            "qr link fetch ended",
            extra={
                "reason": result.reason.value,
                "tries": len(tries),
                "opens": run.opens,
                "downloads": run.downloads,
            },
        )
        return result

    async def _plan(self, invoice: FetchInvoice) -> tuple[tuple[Candidate, ...], str | None]:
        """Return the links to try, none when nothing is to be followed, and the receipt's own host."""
        deps = self._deps
        if invoice.ruc_emisor in deps.served_rucs:
            return (), None
        learned = await deps.learned.link_for(invoice.ruc_emisor)
        if learned is not None and learned.rejected:
            return (), None
        link = _own_link(invoice.document_url, deps.known_hosts)
        own_host = None if link is None else https_host(link)
        template = _usable_template(learned, own_host)
        tries = tuple(
            candidate for candidate in candidates(link, template, invoice) if followable(candidate.url)
        )
        return tries, own_host

    async def _follow(self, tries: Sequence[Candidate], own_host: str | None, run: _Run) -> FetchResult:
        """Try each candidate in order, until one keeps a file or an open ends the fetch.

        A host the guard refused is not tried again, and the links on other hosts still are:
        an issuer whose learned link is on a host that is gone is found by its receipt's own.
        """
        for candidate in tries:
            if https_host(candidate.url) in run.blocked_hosts:
                continue
            ending = await self._try(candidate, run)
            if run.files:
                return FetchResult(
                    FetchReason.OK, run.files, None, link=_followed(candidate, own_host, run.invoice)
                )
            if ending is not None:
                return FetchResult(ending, (), None)
        if all(https_host(candidate.url) in run.blocked_hosts for candidate in tries):
            return FetchResult(FetchReason.GUARD_BLOCKED, (), None)
        reason = FetchReason.TECHNICAL if run.broken else FetchReason.NOT_FOUND
        return FetchResult(reason, (), None)

    async def _try(self, candidate: Candidate, run: _Run) -> FetchReason | None:
        """Try one link: itself as a file, then the links its page shows.

        A link that answered with a PDF is not opened, kept or not: it is no page, and the
        link helper would only start a download and report it as broken. A download that
        failed, or whose body passed the size cap, gave no body to judge: that link is opened.

        Returns:
            The reason that ends the fetch without files, ``None`` to go on.
        """
        site = https_host(candidate.url) or ""
        run.asked.add(candidate.url)
        answered_pdf = await self._take(candidate.url, site, run)
        if run.files or answered_pdf:
            return None
        report = await self._deps.opener.open(candidate.url)
        run.opens += 1
        if report.outcome is LinkOutcome.GUARD_BLOCKED:
            run.blocked_hosts.add(site)
            return None
        if report.outcome in _BROKEN_OUTCOMES:
            run.broken += 1
            return FetchReason.TECHNICAL if run.broken >= MAX_BROKEN_OPENS else None
        if report.outcome is LinkOutcome.LINKS:
            await self._take_links(report.links, site, run)
        return None

    async def _take_links(self, links: Sequence[str], site: str, run: _Run) -> None:
        """Ask for a page's links, likely files first, under the try's and the fetch's caps."""
        taken = 0
        for link in _files_first(links):
            if run.complete or taken >= MAX_TRY_DOWNLOADS or run.downloads >= MAX_FETCH_DOWNLOADS:
                return
            if link in run.asked:
                continue
            run.asked.add(link)
            taken += 1
            run.downloads += 1
            await self._take(link, site, run)

    async def _take(self, url: str, site: str, run: _Run) -> bool:
        """Ask for ``url`` on ``site`` and keep its body when it is this receipt's file; else skip it.

        Returns:
            Whether the body is a PDF, kept or not; ``False`` when no body came.
        """
        deps = self._deps
        cap = max(deps.max_bytes.pdf, deps.max_bytes.xml)
        try:
            reply = await download(deps.http, url, lambda each: _is_on_site(each, site), cap)
        except (GuardBlocked, TooManyRedirects, BodyTooLarge, UnreadableBody, httpx.HTTPError) as err:
            logger.debug("qr link download skipped", extra={"error": type(err).__name__})
            return False
        if reply.status != httpx.codes.OK:
            logger.debug("qr link download skipped", extra={"status": reply.status})
            return False
        return await self._keep(reply.body, run) == "pdf"

    async def _keep(self, data: bytes, run: _Run) -> str | None:
        """Keep ``data`` as the receipt's PDF or XML when it is one, the first of each only.

        Returns:
            What ``classify`` says ``data`` is, kept or not; ``None`` when it knows no kind.
        """
        deps = self._deps
        kind = classify(data)
        wants_pdf = kind == "pdf" and run.pdf is None and len(data) <= deps.max_bytes.pdf
        wants_xml = kind == "xml" and run.xml is None and len(data) <= deps.max_bytes.xml
        if wants_pdf and await names_invoice(deps.reader, data, run.invoice, need_issuer=True):
            run.pdf = _written("pdf", run.out_dir / "pdf.pdf", data)
        # The thread only computes. Were it to write the file, it could do so after a timeout
        # had removed the fetch's files; so no await between its answer and the write.
        if wants_xml and await asyncio.to_thread(xml_data_reason, data, run.invoice) is None:
            run.xml = _written("xml", run.out_dir / "xml.xml", data)
        return kind


def _own_link(url: str | None, known_hosts: frozenset[str]) -> str | None:
    """Return the receipt's link when it is this fetcher's to follow; ``qr_url`` owns one on a known host."""
    if url is None or not followable(url) or is_allowed(url, known_hosts):
        return None
    return url


def _usable_template(learned: LearnedLink | None, own_host: str | None) -> LinkTemplate | None:
    """Return the learned template when it may be tried for this receipt.

    An approved one serves every receipt of the issuer. One that only worked, which is one
    its first receipt did not approve (D256), is tried for a receipt whose own link is on
    its host, so one crafted photo cannot send the issuer's later receipts there.
    """
    if learned is None or learned.template is None:
        return None
    if learned.approved:
        return learned.template
    on_its_host = own_host is not None and own_host == https_host(learned.template.base)
    return learned.template if on_its_host else None


def _followed(candidate: Candidate, own_host: str | None, invoice: FetchInvoice) -> FollowedLink | None:
    """Return what to learn from the try that got the files, ``None`` off the receipt's own host."""
    host = https_host(candidate.url)
    if host is None or host != own_host:
        return None
    template = candidate.template
    written = template is not None and filled(template, invoice) == candidate.url
    return FollowedLink(host, template, written)


def _files_first(links: Sequence[str]) -> list[str]:
    """Return the links whose address holds ``pdf`` or ``xml`` first, then the others, in page order."""
    return sorted(links, key=lambda link: not any(word in link.lower() for word in _FILE_WORDS))


def _is_on_site(url: str, site: str) -> bool:
    """Whether ``url`` is a plain https URL on ``site``'s site."""
    host = https_host(url)
    return host is not None and is_approved_host(host, site)


def _written(kind: Literal["pdf", "xml"], path: Path, data: bytes) -> FetchedFile:
    """Write a file that passed its check and return it with the bot's own digest (R-5.6)."""
    path.write_bytes(data)
    return FetchedFile(kind, path, len(data), sha256_hex(path))
