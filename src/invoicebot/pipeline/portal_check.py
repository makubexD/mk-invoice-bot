"""Try the portal addresses a ticket may mean and offer one (BR-F14, BR-F15, D192).

:func:`make_portal_check_handler` builds the handler of the ``portal_check`` job step. It
derives the addresses the ticket may mean, asks which one answers or is busy outside any
transaction, and in one transaction offers it as BR-F14; a busy address is offered as
``BR-F14_busy``; when none answers it offers the first guess as ``BR-F14_unverified``; a
strip that yields no address at all falls back to the QR link, or asks BR-F15 with the
unread strip. The offer is stored so [Sí] teaches exactly the URL the sender saw (D191). An
invoice whose state left ``FETCHING_DOCS``/``MANUAL_REQUIRED`` meanwhile, or one with no
reading, writes nothing and ends the job quietly.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from psycopg import AsyncConnection

from invoicebot.extract.fields import Reading
from invoicebot.fetchers.provider_portals import is_provider_page
from invoicebot.net.taught_url import taught_url_refusal
from invoicebot.net.url_probe import Probed, first_answering
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.pipeline.portal_guess import MAX_CANDIDATES, candidate_urls
from invoicebot.pipeline.portal_offer import (
    MESSAGE_BUSY,
    MESSAGE_UNVERIFIED,
    ask_unread,
    ask_write_portal,
    offer_candidate,
    offer_other_host,
    qr_offer,
)
from invoicebot.pipeline.steps import PORTAL_CHECK_STEP
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.states import FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store import portal_candidates, taught_links
from invoicebot.store.db import Pool
from invoicebot.store.invoices import load_invoice_head, load_reading, lock_invoice

logger = logging.getLogger(__name__)

#: The states the portal is offered in (D192).
_CHECKED_STATES = frozenset({FETCHING_DOCS, MANUAL_REQUIRED})


@dataclass(frozen=True)
class _Check:
    """The invoice a check offers a portal to and what its ticket says (D192)."""

    invoice_id: int
    addressee: Addressee
    reading: Reading
    text: str
    hosts: frozenset[str]


def make_portal_check_handler(pool: Pool, http: httpx.AsyncClient) -> Handler:
    """Build the handler that offers the portal in ``portal_check`` (BR-F14, BR-F15, D192).

    It reads the invoice, its reading and the approved hosts, then probes the candidate
    addresses with no connection held. In one transaction it locks the row, rereads it
    and writes nothing when the state left ``FETCHING_DOCS``/``MANUAL_REQUIRED``; otherwise
    it offers the answering URL as BR-F14, a busy one as ``BR-F14_busy``, the first guess
    as unverified, the QR link, or asks BR-F15 with the unread strip. It writes nothing
    when a candidate is already stored, so a later check never overwrites one (D228).
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        check = await _read(pool, job.invoice_id)
        if check is None:
            return
        candidates = _candidates(check)
        probed = await first_answering(http, candidates) if candidates else None
        async with pool.connection() as conn, conn.transaction():
            await _record(conn, check, candidates, probed)
        logger.info(
            "step done",
            extra={
                "step": PORTAL_CHECK_STEP,
                "invoice_id": job.invoice_id,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )

    return handle


def _candidates(check: _Check) -> tuple[str, ...]:
    """Return the URLs to try, a printed URL first and as printed (D192).

    The repair is made for a strip: it drops a query string and any top level it does not
    expect, and bends the path to the issuer's name; a printed URL needs none of that (D189).
    """
    # A provider's own page is tried by the fetch without a question (D267).
    candidates = tuple(
        url
        for url in candidate_urls(check.text, check.reading.value("razon_social"), check.hosts)
        if not is_provider_page(url)
    )
    printed = check.reading.printed_url
    if printed is None or is_provider_page(printed) or taught_url_refusal(printed) is not None:
        return candidates
    return tuple(dict.fromkeys((printed, *candidates)))[:MAX_CANDIDATES]


async def _read(pool: Pool, invoice_id: int) -> _Check | None:
    """Load what the check needs, or None when there is nothing to offer (D192).

    A missing invoice, one in another state, one without a reading, or one whose ticket
    carries neither a printed URL nor a strip ends the job quietly.
    """
    async with pool.connection() as conn:
        head = await load_invoice_head(conn, invoice_id)
        if head is None or head.state not in _CHECKED_STATES:
            return None
        reading = await load_reading(conn, invoice_id)
        if reading is None:
            return None
        text = reading.printed_url or reading.url_strip
        if text is None:
            return None
        hosts = await taught_links.approved_hosts(conn)
        return _Check(
            invoice_id=invoice_id,
            addressee=Addressee(head.origin_channel, head.profile_id),
            reading=reading,
            text=text,
            hosts=hosts,
        )


async def _record(
    conn: AsyncConnection[Any],
    check: _Check,
    candidates: tuple[str, ...],
    probed: Probed | None,
) -> None:
    """Offer the portal in the caller's transaction, or write nothing when the state moved (D192).

    A busy probe is offered as ``BR-F14_busy`` and an answering one as BR-F14, or as
    ``BR-F14_other_host`` when its host is not the first candidate's; without a
    probe the first guess is offered unverified, then the QR link, then BR-F15 (``BR-F15_unread`` only
    when no URL was printed: a refused printed URL is never echoed, D226). It locks
    the row first: an invoice cancelled or settled after :func:`_read`, or one moved to
    another state, is left untouched and nothing is queued. An invoice that already holds
    a candidate keeps it and gets no new offer, so a typed correction survives (D228).
    """
    await lock_invoice(conn, check.invoice_id)
    head = await load_invoice_head(conn, check.invoice_id)
    if head is None or head.state not in _CHECKED_STATES:
        return
    if await portal_candidates.get(conn, check.invoice_id) is not None:
        return
    if probed is not None and probed.busy:
        await offer_candidate(
            conn,
            check.addressee,
            check.invoice_id,
            check.reading,
            probed.url,
            message=MESSAGE_BUSY,
        )
        return
    if probed is not None:
        await _offer_answering(conn, check, candidates[0], probed.url)
        return
    if candidates:
        await offer_candidate(
            conn,
            check.addressee,
            check.invoice_id,
            check.reading,
            candidates[0],
            message=MESSAGE_UNVERIFIED,
        )
        return
    link = qr_offer(check.reading)
    if link is not None:
        await offer_candidate(conn, check.addressee, check.invoice_id, check.reading, link)
        return
    if check.reading.printed_url is None:
        await ask_unread(conn, check.addressee, check.invoice_id, check.reading, check.text)
    else:
        await ask_write_portal(conn, check.addressee, check.invoice_id, check.reading)


async def _offer_answering(conn: AsyncConnection[Any], check: _Check, first: str, url: str) -> None:
    """Offer the answering ``url``, naming the host as read when it is another one (BR-F14, D193)."""
    read_host = urlsplit(first).hostname
    if read_host is None or read_host == urlsplit(url).hostname:
        await offer_candidate(conn, check.addressee, check.invoice_id, check.reading, url)
        return
    await offer_other_host(conn, check.addressee, check.invoice_id, check.reading, url, read_host)
