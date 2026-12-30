"""Open a taught portal link once for an invoice and file what it gives (D193, R-11.5, D273).

:func:`make_portal_probe_handler` builds the handler of the ``portal_probe`` job step. It reads
the queued probe, the approved link and the invoice, probes the link with no connection held,
and in one transaction with the invoice locked records the outcome. A matching file set that
covers the flow's documents is filed and the invoice moves to ``DELIVERING``; a captcha
probe whose report drafts an image-captcha entry saves it as ``trial`` and sends the invoice
back to the fetch with no admin message (D219); otherwise the admins hear what the portal
looks like (BR-S06). Either way the held issue is released and its
draft report queued. A busy portal is tried again after 15 minutes, 1 hour and 6 hours. A probe
that is gone writes nothing; a link that moved, an invoice that is neither waiting nor filed or an
error ends the probe as ``technical`` and releases the issue. On a filed receipt (``DONE``, ``BATCHED``) the
probe is a look only: nothing is filed, moved or sent to its sender, yet a working portal is learned (D273).
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

from psycopg import AsyncConnection

from invoicebot.channels.media_limits import DIRECTORY_MODE
from invoicebot.config.models import (
    JOB_LEASE_MARGIN_S,
    JOB_LEASE_S,
    Config,
    Flow,
    Portal,
    PortalCaptcha,
)
from invoicebot.fetchers.base import FetchedFile, FetchInvoice
from invoicebot.fetchers.browser.probe_protocol import ProbeOutcome, ProbeReport, person_only
from invoicebot.fetchers.portal_draft import draft_portal
from invoicebot.fetchers.portal_probe import Probe
from invoicebot.gaps.kinds import portal_gap_fingerprint
from invoicebot.logging import error_where
from invoicebot.net.taught_url import without_session
from invoicebot.pipeline.fetch import fetch_invoice, run_after_delay
from invoicebot.pipeline.flow_docs import FlowResolver, as_configured
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.outgoing import Addressee, outbound, queue_admin_alert, queue_outbound, safe_links
from invoicebot.pipeline.person_only import close_gap_if_person_only
from invoicebot.pipeline.portal_link import with_values_line
from invoicebot.pipeline.probe_files import PdfReader, pdf_matches
from invoicebot.pipeline.probe_report import add_probe_report
from invoicebot.pipeline.resume import retry_documents
from invoicebot.pipeline.steps import DELIVER_STEP, PORTAL_PROBE_STEP
from invoicebot.queue import outbox
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import (
    LINK_OPEN_PORTAL,
    MESSAGES,
    PERSON_ONLY_MOTIVO,
    PERSON_ONLY_REQUEST,
    PERSON_ONLY_SENDER,
    PROBE_DRAFT_KEPT,
    PROBE_DRAFT_POSTED,
    PROBE_FIELD_DESC,
    PROBE_LEARNED_APPROVED,
    PROBE_LEARNED_WORKED,
    PROBE_LOOKED,
    PROBE_OUTCOME_DESC,
    UNKNOWN_ISSUER,
)
from invoicebot.states import DELIVERING, FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store import learned_portals, portal_probes, taught_links
from invoicebot.store.db import Pool
from invoicebot.store.gaps import get_gap
from invoicebot.store.invoices import (
    PROBEABLE_STATES,
    FileRecord,
    InvoiceHead,
    add_file,
    load_flow,
    load_invoice_head,
    load_reading,
    lock_invoice,
    set_state,
)

logger = logging.getLogger(__name__)

#: The states a probe may still file into (D193).
_WAITING = frozenset({FETCHING_DOCS, MANUAL_REQUIRED})
#: A filed receipt may be probed as a look only: nothing is filed, moved or sent to its sender (D273).
_LOOKABLE = _WAITING | set(PROBEABLE_STATES)
#: The probe outcomes after which the sender is sent to the portal themselves (BR-F22, D219).
_QUIET_OUTCOMES = frozenset({ProbeOutcome.BUSY, ProbeOutcome.TECHNICAL})
#: How long a busy portal waits before each new try; after the last one the probe ends as busy (D193).
PROBE_RETRY_DELAYS: tuple[timedelta, ...] = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=6))
#: The rule of the admins' answers to a probe (BR-S06).
RULE_PROBE_FILED = "BR-S06_probe_filed"
RULE_PROBE_FORM = "BR-S06_probe_form"
RULE_PROBE_FAILED = "BR-S06_probe_failed"
#: BR-S06's answer to the admins when the report is a person-only verdict, not a failure (D270).
RULE_PROBE_PERSON_ONLY = "BR-S06_probe_person_only"
#: The rule of the message that sends the sender to the portal (BR-F22).
RULE_PROBE_SENDER = "BR-F22"


class ProbePort(Protocol):
    """Opens one portal link for an invoice (D193).

    An implementation keeps every file it returns inside ``out_dir`` and deletes the rest;
    it reports expected failures as an outcome and never raises for them.
    """

    async def probe(self, url: str, invoice: FetchInvoice, out_dir: Path) -> Probe:
        """Probe ``url`` for ``invoice`` into ``out_dir``."""
        ...


@dataclass(frozen=True)
class ProbeDeps:
    """What the probe handler needs, passed in by the composition root (D193)."""

    pool: Pool
    cfg: Config
    prober: ProbePort
    pdf_reader: PdfReader
    data_dir: Path
    flow_resolver: FlowResolver = as_configured


@dataclass(frozen=True)
class _Target:
    """The queued probe and what it needs to run, read before probing (D193)."""

    probe: portal_probes.PortalProbe
    url: str
    invoice: FetchInvoice
    flow: Flow


def make_portal_probe_handler(deps: ProbeDeps) -> Handler:
    """Build the handler of the ``portal_probe`` step (D193).

    The handler ends quietly when no probe is queued for the invoice. An invoice that is neither
    waiting (``FETCHING_DOCS``/``MANUAL_REQUIRED``) nor filed (``DONE``/``BATCHED``: a look, D273), a
    link no longer approved at the probe's version, or a missing reading or flow ends the probe as
    ``technical`` and releases its issue. Any other error also ends it as ``technical`` and tells the
    admins, so the optional probe never fails
    the invoice (BR-S03). The folder the probe wrote into is deleted unless its files were filed.
    """

    async def handle(job: Job) -> None:
        async with deps.pool.connection() as conn:
            queued = await portal_probes.get_for_invoice(conn, job.invoice_id)
        if queued is None:
            return
        try:
            # Ended here, short of the lease: the worker's own cut would fail the job and the invoice.
            async with asyncio.timeout(JOB_LEASE_S - JOB_LEASE_MARGIN_S):
                await _run(deps, job, queued)
        # The probe is a side job: whatever breaks it ends the probe, never the invoice (D193, BR-S03).
        except Exception as err:
            logger.error(
                "portal probe failed: %s at %s",
                type(err).__name__,
                error_where(err),
                extra={"invoice_id": job.invoice_id},
            )
            await _end_technical(deps, queued, job.invoice_id, tell_admins=True)

    return handle


async def _run(deps: ProbeDeps, job: Job, queued: portal_probes.PortalProbe) -> None:
    """Probe the link, record the outcome and log the step (D193)."""
    started = time.perf_counter()
    target = await _read_target(deps, job, queued)
    if target is None:
        await _end_technical(deps, queued, job.invoice_id, tell_admins=False)
        return
    out_dir = deps.data_dir / TMP_DIRECTORY / str(job.invoice_id) / f"{job.id}-{uuid.uuid4().hex}"
    out_dir.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
    stored = False
    try:
        probe = await _probed(deps, target, out_dir)
        async with deps.pool.connection() as conn, conn.transaction():
            filed = await _conclude(conn, deps, job, target, probe)
        stored = filed
    finally:
        if not stored:
            shutil.rmtree(out_dir, ignore_errors=True)
    logger.info(
        "step done",
        extra={
            "step": PORTAL_PROBE_STEP,
            "invoice_id": job.invoice_id,
            "outcome": probe.report.outcome.value,
            "filed": stored,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )


async def _read_target(deps: ProbeDeps, job: Job, queued: portal_probes.PortalProbe) -> _Target | None:
    """Return what the probe needs, or None when the probe can no longer run (D193)."""
    async with deps.pool.connection() as conn:
        head = await load_invoice_head(conn, job.invoice_id)
        url = await taught_links.probe_url(conn, queued.ruc_emisor, queued.link_version)
        reading = await load_reading(conn, job.invoice_id)
        flow_name = await load_flow(conn, job.invoice_id)
        configured = None if flow_name is None else deps.cfg.flows.get(flow_name)
        flow = (
            None
            if flow_name is None or configured is None
            else await deps.flow_resolver(conn, flow_name, configured)
        )
    if head is None or head.state not in _LOOKABLE or url is None or reading is None or flow is None:
        return None
    return _Target(queued, without_session(url), fetch_invoice(reading, job.invoice_id), flow)


async def _end_technical(
    deps: ProbeDeps, queued: portal_probes.PortalProbe, invoice_id: int, *, tell_admins: bool
) -> None:
    """End a probe as ``technical``, release its issue and, if asked, tell the admins (D193)."""
    async with deps.pool.connection() as conn, conn.transaction():
        await lock_invoice(conn, invoice_id)
        report = ProbeReport(outcome=ProbeOutcome.TECHNICAL)
        finished = await portal_probes.finish(
            conn, queued.ruc_emisor, queued.link_version, report.outcome.value, report.model_dump(mode="json")
        )
        if not finished:
            return
        await outbox.release_issue(conn, portal_gap_fingerprint(queued.ruc_emisor))
        if tell_admins:
            rule_id, text = _answer(queued.ruc_emisor, invoice_id, report, filed=False, posted=False)
            await queue_admin_alert(conn, deps.cfg.profiles, rule_id, text)


async def _probed(deps: ProbeDeps, target: _Target, out_dir: Path) -> Probe:
    """Probe the link; a lone PDF that is not this invoice is dropped as ``not_found`` (D193, R-5.6)."""
    probe = await deps.prober.probe(target.url, target.invoice, out_dir)
    if probe.files and not any(file.kind == "xml" for file in probe.files):
        for file in probe.files:
            if not await pdf_matches(file.path, target.invoice, deps.pdf_reader):
                return Probe(probe.report.model_copy(update={"outcome": ProbeOutcome.NOT_FOUND}), ())
    return probe


async def _conclude(
    conn: AsyncConnection[Any], deps: ProbeDeps, job: Job, target: _Target, probe: Probe
) -> bool:
    """Record the probe in the caller's transaction and return whether its files were filed (D193).

    The invoice is locked and the probe row read again, so a probe that ended, a link that moved
    or a second run of the same job writes nothing.
    """
    invoice_id = job.invoice_id
    # Link before invoice, as teach() locks them, and before any outbox row: an [Aprobar] in
    # flight is then either seen here or finds the finished probe (D219).
    await taught_links.hold(conn, target.probe.ruc_emisor)
    await lock_invoice(conn, invoice_id)
    current = await portal_probes.get_for_invoice(conn, invoice_id)
    if current is None or (current.ruc_emisor, current.link_version) != (
        target.probe.ruc_emisor,
        target.probe.link_version,
    ):
        return False
    head = await load_invoice_head(conn, invoice_id)
    waiting_state = None if head is None or head.state not in _WAITING else head.state
    looked_at = head is not None and head.state in _LOOKABLE
    report = probe.report
    if report.outcome is ProbeOutcome.BUSY and looked_at and current.tries < len(PROBE_RETRY_DELAYS):
        await _retry_later(conn, job, current)
        return False
    ruc = current.ruc_emisor
    stored_report = report.model_copy(update={"files": ()}).model_dump(mode="json")
    if not await portal_probes.finish(conn, ruc, current.link_version, report.outcome.value, stored_report):
        return False
    issue_key = portal_gap_fingerprint(ruc)
    await outbox.release_issue(conn, issue_key)
    posted = await _queue_report(conn, deps.cfg, current, stored_report)
    if (
        report.outcome is ProbeOutcome.CAPTCHA
        and waiting_state is not None
        and await _hand_to_fetch(conn, invoice_id, target, current, report, waiting_state)
    ):
        return False
    covered = _covers(target.flow, probe.files)
    filed = waiting_state is not None and covered
    if filed and waiting_state is not None:
        await _file(conn, invoice_id, probe.files, waiting_state)
    # A look at a filed receipt files nothing but still teaches the fetch what worked (D273).
    # An unapproved link is learned only from a receipt that waited: a look must not make the fetch use a
    # host nobody approved (security audit 2026-12-30).
    may_learn = waiting_state is not None or await taught_links.approved_url(conn, ruc, current.link_version)
    learned = await _learn(conn, target, current, report) if covered and may_learn else None
    reading = await load_reading(conn, invoice_id)
    link = await taught_links.get(conn, ruc)
    rule_id, text = _answer(
        ruc,
        invoice_id,
        report,
        filed=filed,
        posted=posted,
        learned=learned,
        razon_social=reading.value("razon_social") if reading is not None else None,
        approved=link is not None and link.state == "approved",
    )
    if covered and waiting_state is None:
        rule_id, text = RULE_PROBE_FORM, _looked_text(ruc, invoice_id, learned)
    await queue_admin_alert(conn, deps.cfg.profiles, rule_id, text)
    if link is not None:
        github = deps.cfg.gaps.github
        await close_gap_if_person_only(conn, link, github.repo if github.enabled else None)
    if head is not None and waiting_state is not None and not filed:
        await _offer_to_sender(conn, invoice_id, target, head, report)
    return filed


async def _offer_to_sender(
    conn: AsyncConnection[Any], invoice_id: int, target: _Target, head: InvoiceHead, report: ProbeReport
) -> None:
    """Send the sender BR-F22 with the portal link and BR-F21's line after a probe that filed nothing (D219).

    Does nothing for an outcome in :data:`_QUIET_OUTCOMES`, nor for a link its proposer's profile did not
    send while the owner has not approved it (D270). A page only a person can use says so and, when the
    flow takes a PDF upload, asks for the PDF. Does not commit.
    """
    reading = await load_reading(conn, invoice_id)
    portal_links = safe_links([(LINK_OPEN_PORTAL, target.url)])
    if report.outcome in _QUIET_OUTCOMES or reading is None or not portal_links:
        return
    if not await _may_hear(conn, target.probe.ruc_emisor, head):
        return
    razon_social = reading.value("razon_social") or UNKNOWN_ISSUER
    text, links = with_values_line(_sender_text(razon_social, report, target.flow), portal_links, reading)
    message = outbound(
        Addressee(head.origin_channel, head.profile_id), text, rule_id=RULE_PROBE_SENDER, links=links
    )
    await queue_outbound(conn, message, invoice_id=invoice_id)


async def _may_hear(conn: AsyncConnection[Any], ruc_emisor: int, head: InvoiceHead) -> bool:
    """Return True when the link is approved or the invoice's sender proposed it (BR-F22, D270)."""
    link = await taught_links.get(conn, ruc_emisor)
    return link is not None and (link.state == "approved" or link.profile_id == head.profile_id)


def _sender_text(razon_social: str, report: ProbeReport, flow: Flow) -> str:
    """Return BR-F22's text for the sender: the person-only variant when the report says so (D270)."""
    only = person_only(report)
    if only is None:
        return MESSAGES[RULE_PROBE_SENDER].format(razon_social=razon_social)
    text = PERSON_ONLY_SENDER.format(razon_social=razon_social, motivo=PERSON_ONLY_MOTIVO[only.value])
    return f"{text} {PERSON_ONLY_REQUEST}" if "pdf" in flow.manual_uploads else text


async def _learn(
    conn: AsyncConnection[Any], target: _Target, current: portal_probes.PortalProbe, report: ProbeReport
) -> str | None:
    """Save the entry a filed probe shows and return the admins' extra line, or None (D219).

    The entry is ``approved`` when the taught link already is, else ``worked``; a report that
    gives no entry saves nothing. Does not commit.
    """
    entry = draft_portal(report, target.url, str(current.ruc_emisor))
    if entry is None:
        return None
    approved = await _save_entry(conn, current, entry, learned_portals.WORKED)
    return PROBE_LEARNED_APPROVED if approved else PROBE_LEARNED_WORKED


async def _save_entry(
    conn: AsyncConnection[Any], current: portal_probes.PortalProbe, entry: Portal, unapproved_state: str
) -> bool:
    """Save ``entry`` as ``approved`` if the link is, else as ``unapproved_state``; return which (D219)."""
    ruc = current.ruc_emisor
    approved = await taught_links.approved_url(conn, ruc, current.link_version) is not None
    state = learned_portals.APPROVED if approved else unapproved_state
    await learned_portals.save(conn, ruc, current.link_version, entry, state)
    return approved


async def _hand_to_fetch(
    conn: AsyncConnection[Any],
    invoice_id: int,
    target: _Target,
    current: portal_probes.PortalProbe,
    report: ProbeReport,
    waiting_state: str,
) -> bool:
    """Save a captcha probe's entry as ``trial`` and send the invoice back to the fetch (D219, BR-F18).

    Returns False, changing nothing, when the report gives no image-captcha entry (reCAPTCHA,
    missing selectors). The fetch then runs the entry and asks the sender for the captcha. Does
    not commit.
    """
    entry = draft_portal(report, target.url, str(current.ruc_emisor))
    if entry is None or not isinstance(entry.captcha, PortalCaptcha):
        return False
    await _save_entry(conn, current, entry, learned_portals.TRIAL)
    await retry_documents(conn, invoice_id, waiting_state)
    return True


async def _retry_later(conn: AsyncConnection[Any], job: Job, current: portal_probes.PortalProbe) -> None:
    """Count the try and enqueue the probe again after its next delay (D193)."""
    await portal_probes.count_try(conn, current.ruc_emisor, current.link_version)
    run_after = await run_after_delay(conn, PROBE_RETRY_DELAYS[current.tries])
    await enqueue(conn, job.invoice_id, PORTAL_PROBE_STEP, run_after)


async def _queue_report(
    conn: AsyncConnection[Any],
    cfg: Config,
    current: portal_probes.PortalProbe,
    report: dict[str, Any],
) -> bool:
    """Queue the report when GitHub is on, the gap exists and the link is approved, and say so (D193).

    Otherwise the report waits in ``portal_probes`` for [Aprobar] or for the issue the gap opens later.
    """
    ruc = current.ruc_emisor
    if not cfg.gaps.github.enabled or await get_gap(conn, portal_gap_fingerprint(ruc)) is None:
        return False
    return await add_probe_report(conn, cfg.gaps.github.repo, ruc, current.link_version, report)


def _covers(flow: Flow, files: tuple[FetchedFile, ...]) -> bool:
    """Return True when ``files`` hold every document kind the flow requires (D193)."""
    return bool(files) and set(flow.required_docs) <= {file.kind for file in files}


async def _file(
    conn: AsyncConnection[Any],
    invoice_id: int,
    files: tuple[FetchedFile, ...],
    state: str,
) -> None:
    """Store the files, move the invoice to ``DELIVERING`` and enqueue deliver (D193, R-5.1)."""
    # shortcut: a probed file's local_path stays under tmp/ until deliver moves it, as a fetched one's does.
    for file in files:
        record = FileRecord(
            kind=file.kind, local_path=str(file.path), remote_ref=None, sha256=file.sha256, size=file.size
        )
        await add_file(conn, invoice_id, record)
    await set_state(conn, invoice_id, DELIVERING, expected=state)
    await enqueue(conn, invoice_id, DELIVER_STEP)


def _answer(  # noqa: PLR0913 - the ids, the report, what was done and the two optional lines travel together
    ruc_emisor: int,
    invoice_id: int,
    report: ProbeReport,
    *,
    filed: bool,
    posted: bool,
    learned: str | None = None,
    razon_social: str | None = None,
    approved: bool = False,
) -> tuple[str, str]:
    """Return BR-S06's rule and answer to the admins: filed, a form was read, or not checked (D193).

    A report that is a person-only verdict says so, in D270's words, instead of warning of a failure.

    ``posted`` says whether the report went to an existing issue; ``learned`` is the line that
    says an entry was saved (D219).
    """
    only = None if filed or report.fields else person_only(report)
    if only is not None:
        verdict = PERSON_ONLY_SENDER.format(
            razon_social=razon_social or f"RUC {ruc_emisor}", motivo=PERSON_ONLY_MOTIVO[only.value]
        )
        step = MESSAGES[f"{RULE_PROBE_PERSON_ONLY}_{'approved' if approved else 'pending'}"]
        rule_id, text = (
            RULE_PROBE_PERSON_ONLY,
            MESSAGES[RULE_PROBE_PERSON_ONLY].format(verdict=verdict, next_step=step),
        )
        return rule_id, text if learned is None else f"{text}\n{learned}"
    rule_id = RULE_PROBE_FILED if filed else RULE_PROBE_FORM if report.fields else RULE_PROBE_FAILED
    text = MESSAGES[rule_id].format(
        ruc_emisor=ruc_emisor,
        id=invoice_id,
        outcome_desc=_outcome_desc(report),
        draft_note=PROBE_DRAFT_POSTED if posted else PROBE_DRAFT_KEPT,
    )
    if learned is not None:
        text = f"{text}\n{learned}"
    return rule_id, text


def _looked_text(ruc_emisor: int, invoice_id: int, learned: str | None) -> str:
    """Return the admins' answer to a look whose files cover the flow on a receipt already filed (D273)."""
    text = PROBE_LOOKED.format(ruc_emisor=ruc_emisor, id=invoice_id)
    return text if learned is None else f"{text}\n{learned}"


def _outcome_desc(report: ProbeReport) -> str:
    """Return how the probe ended, naming the field an ``unmatched_field`` probe stopped at (D193)."""
    if report.stopped_at:
        return PROBE_FIELD_DESC.format(field=report.stopped_at)
    return PROBE_OUTCOME_DESC[report.outcome.value]
