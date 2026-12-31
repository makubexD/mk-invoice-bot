"""Job handler that fetches an invoice's documents through its fetcher chain (S7.1, R-5.1).

:func:`make_fetch_handler` builds the handler of the ``fetch`` job step. The flow's
registry and its fetcher order feed the chain in :mod:`invoicebot.fetchers.chain`; the
handler runs the chosen fetcher and, in one transaction, records the attempt and either
stores the files with the deliver job, schedules the next try, or moves the invoice on.
Each fetcher retries on the flow's schedule: the inbox's, its portal's, or the default.
A chain with nothing left moves the invoice to ``MANUAL_REQUIRED`` with BR-F07's message.
A flow with no fetchers and no required documents goes straight to ``DELIVERING`` (D144).
``qr_link``, like Perunio, is left out of a job's registry until SUNAT accepted the receipt (D254).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, Link
from invoicebot.channels.buttons import command_button_id
from invoicebot.channels.media_limits import DIRECTORY_MODE
from invoicebot.config.checks import MANUAL_PORTAL
from invoicebot.config.digest import config_digest
from invoicebot.config.models import (
    DEFAULT_RETRY_SCHEDULE,
    EMAIL_INBOX_FETCHER,
    PERUNIO_FETCHER,
    Config,
    Flow,
    Portal,
    StoreDirectory,
)
from invoicebot.extract.confirm import confirmed_by_xml, confirmed_names
from invoicebot.extract.fields import Reading
from invoicebot.extract.ubl import XmlRejected, parse_invoice_xml
from invoicebot.fetchers.base import (
    TECHNICAL_REASONS,
    Fetcher,
    FetchInvoice,
    FetchReason,
    FetchResult,
)
from invoicebot.fetchers.browser.protocol import CaptchaForm
from invoicebot.fetchers.chain import (
    FIRST_LOOK_THEN,
    WAIT_REASONS,
    Attempt,
    Exhausted,
    Run,
    Wait,
    after_no_portal,
    captcha_tries_left,
    decide,
    retry_delay,
    technical_retry_delay,
)
from invoicebot.fetchers.link_template import FollowedLink
from invoicebot.fetchers.perunio import paid_files_kept
from invoicebot.fetchers.portal_draft import LEARNED_KEY_PREFIX, learned_ruc, loggable_portal_key
from invoicebot.fetchers.provider_portals import (
    BIZLINKS_URL,
    PROVIDER_LINK_VERSION,
    is_provider_page,
    provider_portal_for,
    resolve_provider_entry,
)
from invoicebot.fetchers.qr_link import QR_LINK_FETCHER
from invoicebot.fetchers.qr_url import QR_URL_FETCHER
from invoicebot.gaps.kinds import fingerprint
from invoicebot.github.issue_text import IssueFields
from invoicebot.pipeline.captcha import AskContext, AskedInvoice, CaptchaResumer, ask, drop_image
from invoicebot.pipeline.deliver import AUTH_PROVIDER_SLUGS, RULE_AUTH_ADMIN
from invoicebot.pipeline.docs_help import asked_portal
from invoicebot.pipeline.flow_docs import (
    FlowResolver,
    as_configured,
    perunio_inflight_of_another_job,
    perunio_offerable,
    perunio_unconfirmed,
    with_chosen_perunio,
    without_held_pdf,
    without_inflight_perunio,
    without_unconfirmed_perunio,
)
from invoicebot.pipeline.gaps import (
    GapContext,
    GapSighting,
    close_if_fixed,
    close_open,
    close_served,
    raise_gap,
)
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.link_learning import FoundByLink, mirror_repo, record_found
from invoicebot.pipeline.manual_message import PORTAL_FETCHER as PORTAL_FETCHER
from invoicebot.pipeline.manual_message import (
    RULE_EXHAUSTED,
    LookTimes,
    StoreFacts,
    docs_needed_text,
    manual_message,
    portal_for,
)
from invoicebot.pipeline.outgoing import (
    Addressee,
    outbound,
    queue_admin_alert,
    queue_outbound,
    queue_rate_limited_alert,
)
from invoicebot.pipeline.person_only import person_only_reason
from invoicebot.pipeline.portal_guess import candidate_urls
from invoicebot.pipeline.portal_link import open_portal_link, portal_offer
from invoicebot.pipeline.questions import (
    RULE_DOCS_NEEDED,
    RULE_LINK_BLOCKED,
    RULE_REPROCESS,
    XML_SEEN_KEY,
    ask_portal_buttons,
    docs_needed_buttons,
    other_xml_buyer,
    retry_button,
)
from invoicebot.pipeline.steps import DELIVER_STEP
from invoicebot.pipeline.steps import FETCH_STEP as FETCH_STEP
from invoicebot.pipeline.summary import review_fields
from invoicebot.pipeline.summary_post import post_summary
from invoicebot.queue.jobs import Job, enqueue, is_superseded
from invoicebot.queue.outbox import newest_rule
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import (
    BUTTON_PERUNIO,
    BUTTON_VOID,
    CONFIRMED_LINE,
    FETCH_WAITING,
    FOUND_LINE,
    GAP_LINE_PORTAL,
    KIND_SUBJECT,
    MESSAGES,
    PERUNIO_OFFER_LINE,
    PERUNIO_RETRY_LINE,
    UNKNOWN_ISSUER,
    docs_desc,
    fields_desc,
)
from invoicebot.states import DELIVERING, FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store import captchas, learned_portals, taught_links
from invoicebot.store.captchas import PendingCaptcha
from invoicebot.store.clock import owner_today
from invoicebot.store.db import Pool
from invoicebot.store.fetch_attempts import (
    list_attempts,
    record_attempt,
    record_attempt_before_round,
    technical_streak,
)
from invoicebot.store.flow_b import (
    PERUNIO_CHOSEN,
    PERUNIO_INFLIGHT,
    PERUNIO_TRIED,
    end_perunio_choice,
    load_flow_data,
    merge_flow_data,
)
from invoicebot.store.gaps import GapRow, get_gap
from invoicebot.store.invoices import (
    FileRecord,
    InvoiceHead,
    add_file,
    fetch_round_start,
    load_flow,
    load_invoice_head,
    load_reading,
    lock_invoice,
    save_reading,
    set_state,
    sunat_answer,
)
from invoicebot.store.taught_links import TaughtLink
from invoicebot.sunat.verdict import accepted

logger = logging.getLogger(__name__)

#: The gap kind raised when no fetcher knows the issuer's portal (BR-F02, spec 06 §3).
PORTAL_MISSING = "PORTAL_MISSING"
#: The gap kind raised when the portal fails technically too many times in a row (BR-F03).
PORTAL_BROKEN = "PORTAL_BROKEN"
#: The gap states in which the issuer's portal is still known to be broken (BR-F03).
_BROKEN_GAP_STATES = frozenset({"open", "reported"})
#: The rule id of the question asking the sender for an unknown issuer's portal (BR-F02).
RULE_ASK_PORTAL = "BR-F02"
#: The rule id of the notice that the captcha tries are used up (BR-F23, D226).
RULE_TRIES_RAN_OUT = "BR-F23"
#: How often one mailbox that needs a sign-in alerts in a flow with several (BR-D01, D278).
SIGN_IN_ALERT_EVERY = timedelta(days=1)
#: The longest link an admin notice carries (BR-F31).
_LINK_SHOWN_MAX = 300
#: The characters a shown link keeps as they are; ``quote`` also keeps letters, digits and ``_.-~``.
#: ``@`` is not one of them, so a name part cannot disguise the host of a link an admin can tap (D253).
_URL_SAFE = ":/?#[]!$&'()+,;=%"
#: The fetchers that run only once SUNAT accepted the receipt (D250, D254).
_SUNAT_GATED = (PERUNIO_FETCHER, QR_LINK_FETCHER)
#: The results of a Perunio call that was surely or maybe charged (R-S5).
_PAID_REASONS = frozenset({FetchReason.MISSING_DOCS, FetchReason.OK})
#: How long a Perunio call may run before its in-flight marker is ignored (R-S5, D268).
PERUNIO_INFLIGHT_SECONDS = 600
#: How one fetcher's retry delays are chosen from its flow and invoice (D65, D98).
type Schedule = Callable[[Flow, FetchInvoice], tuple[timedelta, ...]]


@dataclass(frozen=True)
class _Inputs:
    """One invoice's fetch inputs, shared by every decision branch."""

    pool: Pool
    cfg: Config
    job: Job
    head: InvoiceHead
    flow: Flow
    invoice: FetchInvoice
    attempts: Sequence[Attempt]
    directory: StoreDirectory
    #: Fetchers that get no D167 retry because their portal has an open broken gap (D170).
    no_retry: frozenset[str]
    #: Each fetcher's retry schedule, keyed by fetcher name (D65, D98).
    schedules: Mapping[str, Schedule]
    data_dir: Path
    #: ``qr_link`` is registered for this job, after the SUNAT gate (D254).
    link_follows: bool
    #: Perunio may go right after the portal lookup: it is registered, the issuer has no taught
    #: link and the receipt has no QR link for the free ``qr_link`` (D259). It goes early only once
    #: the lookup found no portal (``_perunio_early``).
    perunio_may_go_early: bool = False
    #: Perunio is registered and has not run: the mailbox's first wait lets it try at once (D260).
    perunio_in_turn: bool = False
    #: BR-F07 offers the sender [Probar con Perunio]: a digital PDF is in hand, Perunio can run for this
    #: flow without listing it, SUNAT accepted the receipt and the sender has not chosen it yet (D261).
    perunio_offer: bool = False
    #: The sender chose Perunio and this round runs it alone; when it ends the choice is spent (BR-F33).
    perunio_chosen: bool = False
    #: The chosen Perunio is the on-choice fetcher no flow lists: it asks for the XML only (D261).
    perunio_xml_only: bool = False
    #: When this job's fetch round started; a different value at commit means a newer round began (R-S5).
    round_at: datetime | None = None


@dataclass(frozen=True)
class _Call:
    """How one run reaches its fetcher: a fresh fetch, or the resume of an answered captcha (D209)."""

    fetcher: str
    start: Callable[[Path], Awaitable[FetchResult]]
    #: The answered captcha this run resumes; its row and image go once the result is recorded.
    answered: PendingCaptcha | None = None


@dataclass(frozen=True)
class _Ran:
    """What one run produced: the result, the retry delay chosen for it and how long it took."""

    result: FetchResult
    delay: timedelta | None
    duration_ms: int
    #: The refused answer used the last captcha try, so BR-F23 goes with the attempt.
    tries_ran_out: bool
    xml_seen: str | None


@dataclass(frozen=True)
class _Outcome:
    """The values the ``step done`` log line carries for one decision (R-9.16)."""

    fetcher: str | None
    portal_key: str | None
    reason: str | None


@dataclass(frozen=True)
class FetchOptions:
    """Beyond its pool and config, the fetch handler takes retry schedules and the flow resolver."""

    schedules: Mapping[str, Schedule] = field(default_factory=dict)
    flow_resolver: FlowResolver = as_configured


def make_fetch_handler(
    pool: Pool,
    cfg: Config,
    directory: StoreDirectory,
    registries: Mapping[str, Mapping[str, Fetcher]],
    data_dir: Path,
    options: FetchOptions | None = None,
) -> Handler:
    """Build the handler that fetches documents for an invoice in ``FETCHING_DOCS`` (S7.1).

    Each flow has its own registry and fetcher order; both, with the recorded attempts,
    feed the chain decision (D65, D98). ``options.schedules`` holds the retry schedule of each
    fetcher that has its own; a fetcher without an entry uses ``DEFAULT_RETRY_SCHEDULE``.
    ``options.flow_resolver`` gives the flow as the owner chose its documents (Q48).
    A missing reading, an unrouted invoice or an unknown flow raises, so the queue retries
    the job.
    """
    retry_schedules = (options or FetchOptions()).schedules
    flow_resolver = (options or FetchOptions()).flow_resolver

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        async with pool.connection() as conn:
            head = await load_invoice_head(conn, job.invoice_id)
            if head is None or head.state != FETCHING_DOCS:
                return
            # A redelivered job whose next job already ran is stale (R-5.1).
            if await is_superseded(conn, job):
                return
            reading = await load_reading(conn, job.invoice_id)
            flow_name = await load_flow(conn, job.invoice_id)
            rows = await list_attempts(conn, job.invoice_id)
            pending = await captchas.get(conn, job.invoice_id)
            broken = reading is not None and await _portal_is_broken(conn, reading, directory)
            configured = None if flow_name is None else cfg.flows.get(flow_name)
            resolved = (
                None
                if configured is None or flow_name is None
                else await flow_resolver(conn, flow_name, configured)
            )
            flow = (
                None
                if resolved is None
                else await without_inflight_perunio(
                    conn,
                    job.invoice_id,
                    await with_chosen_perunio(
                        conn,
                        job.invoice_id,
                        await without_unconfirmed_perunio(
                            conn, job.invoice_id, await without_held_pdf(conn, job.invoice_id, resolved)
                        ),
                    ),
                    job.id,
                )
            )
            gate = {} if flow is None else await _sunat_gate(conn, job.invoice_id, flow.fetchers)
            ruc_emisor = None if reading is None else reading.value("ruc_emisor")
            has_taught_link = ruc_emisor is not None and await taught_links.exists(conn, int(ruc_emisor))
            perunio_chosen = bool((await load_flow_data(conn, job.invoice_id)).get(PERUNIO_CHOSEN))
            round_at = await fetch_round_start(conn, job.invoice_id)
            offer_perunio = (
                PERUNIO_FETCHER in registries.get(flow_name or "", {})
                and resolved is not None
                and PERUNIO_FETCHER not in resolved.fetchers
                and await perunio_offerable(conn, job.invoice_id)
            )
            # A press that committed while the reads above ran leaves this job stale: it must not call
            # Perunio on what it half-read, or the paid call would happen twice (R-S5).
            if await is_superseded(conn, job):
                return
        if reading is None:
            raise RuntimeError(f"invoice {job.invoice_id} has no reading")
        if flow_name is None:
            raise RuntimeError(f"invoice {job.invoice_id} was not routed")
        if flow is None:
            raise RuntimeError(f"invoice {job.invoice_id} has unknown flow {flow_name!r}")
        registry = {
            name: each
            for name, each in registries.get(flow_name, {}).items()
            if f"{name}_gated" not in gate and (name != PERUNIO_FETCHER or name in flow.fetchers)
        }
        if _needs_no_fetch(flow) or _pdf_is_all_it_needs(flow, cast(Flow, resolved)):
            await _nothing_to_fetch(pool, cfg, job)
            logger.info(
                "step done",
                extra={
                    "step": FETCH_STEP,
                    "invoice_id": job.invoice_id,
                    "fetcher": None,
                    "portal_key": None,
                    "reason": None,
                    "outcome": "nothing_to_fetch",
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                },
            )
            return

        no_retry = frozenset({PORTAL_FETCHER}) if broken else frozenset()
        attempts = _attempts(rows)
        inputs = _Inputs(
            pool=pool,
            cfg=cfg,
            job=job,
            head=head,
            flow=flow,
            invoice=fetch_invoice(
                reading,
                job.invoice_id,
                xml_required="xml" in flow.required_docs,
                pdf_required="pdf" in flow.required_docs,
            ),
            attempts=attempts,
            directory=directory,
            no_retry=no_retry,
            schedules=retry_schedules,
            data_dir=data_dir,
            link_follows=QR_LINK_FETCHER in registry,
            perunio_may_go_early=(
                PERUNIO_FETCHER in registry and not has_taught_link and reading.document_url is None
            ),
            perunio_in_turn=PERUNIO_FETCHER in registry
            and not any(attempt.fetcher == PERUNIO_FETCHER for attempt in attempts),
            perunio_offer=offer_perunio,
            perunio_chosen=perunio_chosen,
            perunio_xml_only=perunio_chosen
            and resolved is not None
            and PERUNIO_FETCHER not in resolved.fetchers,
            round_at=round_at,
        )
        outcome = await _step(inputs, reading, registry, pending)
        logger.info(
            "step done",
            extra={
                "step": FETCH_STEP,
                "invoice_id": job.invoice_id,
                "fetcher": outcome.fetcher,
                "portal_key": loggable_portal_key(outcome.portal_key),
                "reason": outcome.reason,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                **gate,
            },
        )

    return handle


async def _sunat_gate(
    conn: AsyncConnection[Any], invoice_id: int, fetchers: Sequence[str]
) -> dict[str, int | None]:
    """Return nothing when SUNAT accepted the receipt, else one log field per gated fetcher (D250, D254).

    Only the gated fetchers the flow lists count: each gives ``"<fetcher>_gated"`` with SUNAT's
    code. The answer is not read for a flow that lists none of them.
    """
    gated = [name for name in _SUNAT_GATED if name in fetchers]
    if not gated:
        return {}
    answer = await sunat_answer(conn, invoice_id)
    code = None if answer is None else answer[0]
    return {} if accepted(code) else {f"{name}_gated": code for name in gated}


def _needs_no_fetch(flow: Flow) -> bool:
    """Return True when the flow lists no fetchers and requires no documents (D144)."""
    return not flow.fetchers and not flow.required_docs


def _pdf_is_all_it_needs(flow: Flow, original: Flow) -> bool:
    """Return True when the sender's digital PDF was the only document the flow needed (R-5.1, D261)."""
    return bool(original.required_docs) and not flow.required_docs


async def _nothing_to_fetch(pool: Pool, cfg: Config, job: Job) -> None:
    """Move an invoice whose flow has nothing to fetch to ``DELIVERING`` with its deliver job (D144).

    A Perunio choice made for it ends here. The summary goes out in the same transaction (D206).
    """
    async with pool.connection() as conn, conn.transaction():
        await set_state(conn, job.invoice_id, DELIVERING, expected=FETCHING_DOCS)
        await end_perunio_choice(
            conn, job.invoice_id
        )  # a chosen round that needs no call ends its press (R-S5)
        await post_summary(conn, cfg, job.invoice_id)
        await enqueue(conn, job.invoice_id, DELIVER_STEP)


async def _step(
    inputs: _Inputs, reading: Reading, registry: Mapping[str, Fetcher], pending: PendingCaptcha | None
) -> _Outcome:
    """Resume an answered captcha, else decide the chain's next move and make it (R-5.1, D209)."""
    schedule_for = _schedule_for(inputs.flow, inputs.invoice, inputs.schedules)
    if pending is not None and pending.answer is not None:
        return await _run(
            inputs, reading, _resume_call(inputs, registry, pending, pending.answer), schedule_for
        )
    order = (
        after_no_portal(inputs.flow.fetchers, inputs.attempts, PERUNIO_FETCHER)
        if inputs.perunio_may_go_early
        else inputs.flow.fetchers
    )
    decision = decide(
        order,
        registry.keys(),
        inputs.attempts,
        schedule_for,
        no_retry=inputs.no_retry,
        captcha_tries=inputs.cfg.retrieval.captcha.ask_user_tries,
    )
    # A Wait means the latest try ended with a wait reason or a first technical failure and a retry
    # remains; this job is the retry, since its run_after already held the delay (D65, D167).
    if isinstance(decision, Run | Wait):
        return await _run(inputs, reading, _fresh_call(inputs, registry, decision.fetcher), schedule_for)
    if isinstance(decision, Exhausted):
        return await _exhausted(inputs, reading)
    # Done: the ok attempt, the DELIVERING commit and the deliver job happen together
    # (R-5.1), so an invoice that still fetches has no ok attempt; the queue retries
    # or parks this job.
    raise RuntimeError(f"invoice {inputs.job.invoice_id} has an ok attempt but is still fetching")


def _fresh_call(inputs: _Inputs, registry: Mapping[str, Fetcher], fetcher: str) -> _Call:
    """Return the call of a new fetch by ``fetcher`` (S7.1)."""

    async def start(out_dir: Path) -> FetchResult:
        return await registry[fetcher].fetch(inputs.invoice, out_dir)

    return _Call(fetcher, start)


def _resume_call(
    inputs: _Inputs, registry: Mapping[str, Fetcher], pending: PendingCaptcha, answer: str
) -> _Call:
    """Return the call that resumes the portal fetcher with the sender's ``answer`` (D209)."""
    portal = registry.get(PORTAL_FETCHER)
    if not isinstance(portal, CaptchaResumer):
        raise RuntimeError(f"invoice {inputs.job.invoice_id} has an answered captcha but no resumable portal")
    form = CaptchaForm.model_validate(pending.form)

    async def start(out_dir: Path) -> FetchResult:
        return await portal.resume(inputs.invoice, form, answer, out_dir)

    return _Call(PORTAL_FETCHER, start, pending)


async def _run(
    inputs: _Inputs,
    reading: Reading,
    call: _Call,
    schedule_for: Callable[[str], Sequence[timedelta]],
) -> _Outcome:
    """Run one fetcher and record its result in one transaction (S7.1, R-5.7)."""
    # One folder per run: a duplicate run's cleanup cannot remove the files another run stored.
    out_dir = (
        inputs.data_dir / TMP_DIRECTORY / str(inputs.job.invoice_id) / f"{inputs.job.id}-{uuid.uuid4().hex}"
    )
    out_dir.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
    if call.fetcher == PERUNIO_FETCHER and not await _mark_perunio_inflight(inputs):
        shutil.rmtree(out_dir, ignore_errors=True)
        return _Outcome(fetcher=None, portal_key=None, reason="superseded")
    started = time.perf_counter()
    try:
        result = await call.start(out_dir)
    except BaseException as error:
        # R-9.2: a fetcher that raises leaves no partial files behind.
        shutil.rmtree(out_dir, ignore_errors=True)
        await _drop_perunio_inflight(inputs, call, error)
        raise
    duration_ms = int((time.perf_counter() - started) * 1000)
    xml_seen = await asyncio.to_thread(_dropped_buyer, result, inputs.flow.required_docs, inputs.cfg, reading)
    result = await asyncio.to_thread(
        _without_unneeded_xml,
        _with_required_docs(result, inputs.flow.required_docs),
        inputs.flow,
        inputs.cfg,
        reading,
        confirming=call.fetcher in CONFIRMING_FETCHERS,
    )
    # An asked captcha's PNG sits in out_dir until the ask moves it, so that folder goes after the commit.
    if not result.ok and result.challenge is None:
        # R-9.2: a failed fetch, a helper killed on timeout included, leaves nothing.
        shutil.rmtree(out_dir, ignore_errors=True)
    tries_ran_out = result.reason is FetchReason.CAPTCHA_WRONG and not _asks_left(inputs, call.fetcher)
    if tries_ran_out:
        # D209(4): the refused last try reads as unsolvable, so BR-F07 says captcha, not "not found".
        result = replace(result, reason=FetchReason.CAPTCHA_UNSOLVABLE)
    schedule = schedule_for(call.fetcher)
    delay = (
        technical_retry_delay(call.fetcher, inputs.attempts, schedule, no_retry=inputs.no_retry)
        if result.reason in TECHNICAL_REASONS
        else retry_delay(call.fetcher, inputs.attempts, schedule)
    )
    await _commit_run(
        inputs, reading, call, _Ran(result, delay, duration_ms, tries_ran_out, xml_seen), out_dir
    )
    return _Outcome(fetcher=call.fetcher, portal_key=result.portal_key, reason=result.reason.value)


async def _commit_run(inputs: _Inputs, reading: Reading, call: _Call, ran: _Ran, out_dir: Path) -> None:
    """Record ``ran`` in one transaction, and clean up the folders and files the run leaves (R-9.2, D209)."""
    committed = False
    try:
        async with inputs.pool.connection() as conn:
            async with conn.transaction():
                # Two runs of one job serialize on the job's row lock; the loser writes nothing (R-5.1).
                current = await _is_current(conn, inputs.job)
                if call.fetcher == PERUNIO_FETCHER:
                    await _clear_perunio_inflight(conn, inputs)
                if not current:
                    if not await _found_file_overtaken_by_press(conn, inputs, ran):
                        # R-9.2: this run stored nothing, so its files must not stay.
                        shutil.rmtree(out_dir, ignore_errors=True)
                        await _record_lost_perunio_try(conn, inputs, call, ran)
                        return
                    # A press that landed after the file was found asks for a call nobody needs (R-S5).
                    await end_perunio_choice(conn, inputs.job.invoice_id)
                await _record_run(conn, inputs, reading, call, ran)
            # D228: set once the COMMIT went through, before the connection goes back to the pool.
            committed = True
    except BaseException as error:
        # R-9.2: a run that did not commit leaves no files behind; a committed run keeps them.
        # shortcut: a connection that drops during COMMIT after the server committed leaves `committed`
        # False and removes out_dir; rare against local Postgres, accepted (D228). Then a paid Perunio try
        # may be written twice (the commit's and the fresh one); a duplicate `missing_docs` row is harmless.
        if not committed:
            shutil.rmtree(out_dir, ignore_errors=True)
            await _keep_perunio_try_after_failed_commit(inputs, call, ran)
            await _drop_perunio_inflight(inputs, call, error)
        raise
    if ran.result.challenge is not None:
        shutil.rmtree(out_dir, ignore_errors=True)
    if call.answered is not None:
        await drop_image(inputs.data_dir, call.answered.image_path)


async def _found_file_overtaken_by_press(conn: AsyncConnection[Any], inputs: _Inputs, ran: _Ran) -> bool:
    """Return whether this run found its files and a Perunio press landed meanwhile (R-S5).

    The press set the choice and queued a newer job, which exits on the state the filing then sets, so
    the paid call never runs for a file the bot already has. The reading must be the one the run used:
    an edit meanwhile means the files may belong to other values.
    """
    if not ran.result.ok or inputs.perunio_chosen:
        return False
    head = await load_invoice_head(conn, inputs.job.invoice_id)
    if head is None or head.state != FETCHING_DOCS:
        return False
    current = await load_reading(conn, inputs.job.invoice_id)
    if current is None or fetch_invoice(
        current,
        inputs.job.invoice_id,
        xml_required=inputs.invoice.xml_required,
        pdf_required=inputs.invoice.pdf_required,
    ) != (inputs.invoice):
        return False
    return bool((await load_flow_data(conn, inputs.job.invoice_id)).get(PERUNIO_CHOSEN))


async def _mark_perunio_inflight(inputs: _Inputs) -> bool:
    """Write the in-flight marker before a Perunio call; False when the job is superseded (R-S5, D268).

    The invoice lock orders this write against a press that commits: either the press came first and
    this job stops here, or the marker commits first and the new round leaves Perunio out.
    """
    async with inputs.pool.connection() as conn, conn.transaction():
        if not await _is_current(conn, inputs.job):
            return False
        live = await perunio_inflight_of_another_job(conn, inputs.job.invoice_id, inputs.job.id)
        if live:
            # A guard that should be unreachable (a newer job saw the marker in its own chain): retry (D268).
            raise RuntimeError(f"invoice {inputs.job.invoice_id} has a Perunio call in flight")
        marker = {"job": inputs.job.id, "until": time.time() + PERUNIO_INFLIGHT_SECONDS}
        await merge_flow_data(conn, inputs.job.invoice_id, {PERUNIO_INFLIGHT: marker})
    return True


async def _drop_perunio_inflight(inputs: _Inputs, call: _Call, error: BaseException) -> None:
    """Clear the marker of a Perunio call that raised or failed to commit, so the next run may call (D268).

    Best effort: a cancelled run, or a database that is down, leaves it to its expiry.
    """
    if call.fetcher != PERUNIO_FETCHER or not isinstance(error, Exception):
        return
    try:
        async with inputs.pool.connection() as conn, conn.transaction():
            await _clear_perunio_inflight(conn, inputs)
    except Exception as clearing:
        logger.warning(
            "perunio in-flight marker not cleared",
            extra={
                "invoice_id": inputs.job.invoice_id,
                "job_id": inputs.job.id,
                "error": type(clearing).__name__,
            },
        )


async def _clear_perunio_inflight(conn: AsyncConnection[Any], inputs: _Inputs) -> None:
    """Drop the in-flight marker when it is this job's own; another job's stays (R-S5, D268)."""
    marker = (await load_flow_data(conn, inputs.job.invoice_id)).get(PERUNIO_INFLIGHT)
    if isinstance(marker, dict) and marker.get("job") == inputs.job.id:
        await merge_flow_data(conn, inputs.job.invoice_id, {PERUNIO_INFLIGHT: None})


#: How long the failed-commit fallback may wait for a connection and its write before it gives up.
_KEEP_TRY_TIMEOUT_S = 10


async def _keep_perunio_try_after_failed_commit(inputs: _Inputs, call: _Call, ran: _Ran) -> None:
    """Best effort: keep a failed-commit Perunio try on its own connection (R-S5).

    The call was made and maybe charged, but its transaction rolled back, so the retried job would find no
    attempt and call Perunio again; it is written as an unconfirmed `missing_docs` try. An `ok` whose files
    are all kept in ``perunio-paid/`` is not: the retry reads them without a second call. An `ok` whose
    keep failed is still written, or the retry would pay again.
    Never raises over the original error. It cannot cover a database that is down right now; a commit that
    did go through before the error leaves a second attempt row, which is harmless.
    """
    if call.fetcher != PERUNIO_FETCHER or ran.result.reason not in _PAID_REASONS:
        return
    if ran.result.reason is FetchReason.OK and await _files_are_kept(inputs, ran):
        return
    try:
        async with asyncio.timeout(_KEEP_TRY_TIMEOUT_S), inputs.pool.connection() as conn, conn.transaction():
            await lock_invoice(
                conn, inputs.job.invoice_id
            )  # as the superseded path: a newer press commits first
            await _record_lost_perunio_try(conn, inputs, call, ran)
    # shortcut: log and go on outside a boundary, since the caller re-raises the original error right after.
    except Exception:
        logger.exception(
            "could not keep the Perunio try after a failed commit (R-S5)",
            extra={"invoice_id": inputs.job.invoice_id, "job_id": inputs.job.id},
        )


async def _files_are_kept(inputs: _Inputs, ran: _Ran) -> bool:
    """Return whether every kind of an ``ok`` result waits in ``perunio-paid/``; any error means no (R-S5)."""
    # The kinds the fetcher may have asked for, not only those it returned: a held PDF hides "pdf" from the
    # chain's flow but not from Perunio, and a missing kept kind would be paid for again on the retry.
    # Only the on-choice fetcher no flow lists is known to ask for the XML alone.
    kinds = frozenset(file.kind for file in ran.result.files)
    if not inputs.perunio_xml_only:
        kinds |= {"pdf"}
        if inputs.invoice.xml_required:
            kinds |= {"xml"}
    # else Perunio runs on the sender's choice and asks for the XML only (D261): the sent PDF stays.
    folder = inputs.data_dir / TMP_DIRECTORY / str(inputs.job.invoice_id)
    try:
        return await asyncio.to_thread(paid_files_kept, folder, inputs.invoice, kinds)
    except Exception:
        logger.warning("kept Perunio files not checked", extra={"invoice_id": inputs.job.invoice_id})
        return False


async def _record_lost_perunio_try(
    conn: AsyncConnection[Any], inputs: _Inputs, call: _Call, ran: _Ran
) -> None:
    """Keep the attempt of a paid Perunio call whose result is not stored, as ``missing_docs`` (R-S5).

    That is a call ended by ``missing_docs`` or ``ok`` whose job was superseded, whose invoice moved on, or
    whose commit failed. It may have been charged (an ``ok`` surely), so it is
    recorded as an unconfirmed try: the next round asks no second call and only a press can pay again. A
    chosen round's choice is spent with it. If a newer round began meanwhile its press asked its own call:
    that choice stays and the old try is dated before the round, so the round does not count it. Nothing
    else of the run is written, and nothing at all when the invoice is gone (``forget`` during the call).
    """
    if call.fetcher != PERUNIO_FETCHER or ran.result.reason not in _PAID_REASONS:
        return
    if await load_invoice_head(conn, inputs.job.invoice_id) is None:
        return
    newer_round = (
        inputs.perunio_chosen and await fetch_round_start(conn, inputs.job.invoice_id) != inputs.round_at
    )
    write = record_attempt_before_round if newer_round else record_attempt
    await write(
        conn,
        inputs.job.invoice_id,
        call.fetcher,
        ran.result.portal_key,
        FetchReason.MISSING_DOCS.value,
        ran.duration_ms,
    )
    if not newer_round:
        await _spend_perunio_choice(conn, inputs)


async def _record_run(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, call: _Call, ran: _Ran
) -> None:
    """Write the attempt and its consequences in the caller's transaction (S7.1, R-5.7, D209)."""
    invoice_id = inputs.job.invoice_id
    result = ran.result
    if ran.tries_ran_out:
        await _notify(conn, inputs, RULE_TRIES_RAN_OUT, MESSAGES[RULE_TRIES_RAN_OUT])
    await record_attempt(
        conn, invoice_id, call.fetcher, result.portal_key, result.reason.value, ran.duration_ms
    )
    await _raise_early_gap(conn, inputs, reading, result)
    if await _link_not_followed(conn, inputs, reading, call.fetcher, ran):
        await _report_blocked_link(conn, inputs, reading)
    if call.answered is not None:
        # Before a new ask's put, so a resume that asks again keeps the new row.
        await captchas.delete(conn, invoice_id)
    if ran.xml_seen is not None:
        await _remember_buyer(conn, invoice_id, ran.xml_seen)
    delay = ran.delay
    if await _raise_broken_gap(conn, inputs, reading, result) and call.fetcher == PORTAL_FETCHER:
        # D170: the failure that raises the gap gets no retry; the next job's
        # handle sees the open gap, so decide agrees with this at-once enqueue.
        delay = None
    await _record_result(conn, inputs, reading, call.fetcher, result, delay)


#: The portal reasons that mean no form was run on the receipt's link (D267): there was no entry, no
#: label for the document type, a manual or inactive portal, or a captcha nobody can answer.
_FORM_NOT_RUN = frozenset(
    {
        FetchReason.NO_URL,
        FetchReason.NO_PORTAL,
        FetchReason.NO_WEBSITE,
        FetchReason.PORTAL_INACTIVE,
        FetchReason.CAPTCHA_UNSOLVABLE,
    }
)


async def _provider_entry_in_play(conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading) -> bool:
    """Whether the portal fetcher runs the provider's entry for a receipt whose link is its page (D267).

    It does not when the store has its own portal elsewhere, or the issuer has a learned entry that
    is not the provider's, or was rejected: that run followed nothing on the QR link.
    Mirrors ``PortalFetcher._portal_for``.
    """
    if not is_provider_page(reading.document_url):
        return False
    ruc = inputs.invoice.ruc_emisor
    store = inputs.directory.stores.get(ruc)
    own = None if store is None or store.portal is None else inputs.directory.portals.get(store.portal)
    if store is not None and store.portal == MANUAL_PORTAL:
        return False
    if own is not None:
        return is_provider_page(own.url)
    row = await learned_portals.get(conn, int(ruc))
    if row is not None and row.state == learned_portals.REJECTED:
        return False
    return row is None or is_provider_page(row.entry.url)


async def _link_not_followed(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, fetcher: str, ran: _Ran
) -> bool:
    """Whether this run leaves the receipt's QR link followed by nothing (BR-F31, D254).

    Either ``qr_url`` was just blocked and no ``qr_link`` will take the link, or ``qr_link``
    ended for good without files in a round where ``qr_url`` was blocked. No ``qr_link`` will
    take it when none follows links here, or when the round already holds its attempt: the
    flow lists it before ``qr_url``, which runs only once every earlier fetcher is used up.
    A provider's page is also followed by the portal fetcher's form (D267): while that run is
    still to come the link is not given up, and a run that did fill the form followed it. A
    form that ended without running (``_FORM_NOT_RUN``) leaves the link as unfollowed as before.
    """
    result = ran.result
    if fetcher not in (QR_URL_FETCHER, QR_LINK_FETCHER, PORTAL_FETCHER):
        return False
    attempts = [*inputs.attempts, Attempt(fetcher, result.reason)]
    if await _provider_form_holds_the_link(conn, inputs, reading, fetcher, attempts):
        return False
    if fetcher == QR_URL_FETCHER:
        if result.reason is not FetchReason.GUARD_BLOCKED:
            return False
    elif result.ok or (result.reason in TECHNICAL_REASONS and ran.delay is not None):
        # It found the files, or its one retry is still to come (D167).
        return False
    blocked = any(
        attempt.fetcher == QR_URL_FETCHER and attempt.reason is FetchReason.GUARD_BLOCKED
        for attempt in attempts
    )
    qr_link_is_over = any(attempt.fetcher == QR_LINK_FETCHER for attempt in attempts)
    return blocked and (not inputs.link_follows or qr_link_is_over)


async def _provider_form_holds_the_link(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, fetcher: str, attempts: Sequence[Attempt]
) -> bool:
    """Whether the provider's form decides the link's fate, so this run reports nothing yet (D267).

    True when the form ran on the link, or is still to run in this round. A portal run that is
    not the provider's form is no step of the link, so it reports nothing either.
    """
    if not await _provider_entry_in_play(conn, inputs, reading):
        return fetcher == PORTAL_FETCHER
    portal_reasons = [attempt.reason for attempt in attempts if attempt.fetcher == PORTAL_FETCHER]
    if any(reason not in _FORM_NOT_RUN for reason in portal_reasons):
        return True
    return not portal_reasons and PORTAL_FETCHER in inputs.flow.fetchers


async def _report_blocked_link(conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading) -> None:
    """Send the admins the QR link that nothing followed, as plain text (BR-F31, D253, D254)."""
    if not reading.document_url:
        return
    invoice_id = inputs.job.invoice_id
    text = MESSAGES[RULE_LINK_BLOCKED].format(id=invoice_id, link=_shown_link(reading.document_url))
    await queue_admin_alert(conn, inputs.cfg.profiles, RULE_LINK_BLOCKED, text, invoice_id=invoice_id)


def _shown_link(link: str) -> str:
    """Return the untrusted ``link`` as one word an admin can tap or copy (BR-F31, D253).

    The link comes from a QR code, so it can hold any text: everything outside the characters
    of a URL is percent-encoded, ``@`` included, so that a name part cannot disguise the host,
    and an inner ``://`` is encoded so that no second ``://`` stays live. A chat app may still
    link a bare domain inside the word (D253, known limits). The channels ask for no preview.
    """
    printable = "".join(filter(str.isprintable, link))
    encoded = quote(printable, safe=_URL_SAFE)
    scheme, separator, rest = encoded.partition("://")
    shown = scheme + separator + rest.replace("://", "%3A//")
    return shown if len(shown) <= _LINK_SHOWN_MAX else shown[:_LINK_SHOWN_MAX] + "…"


async def _remember_buyer(conn: AsyncConnection[Any], invoice_id: int, buyer: str) -> None:
    """Keep the buyer a dropped XML named, for delivery's BR-F30 question (D246)."""
    stored = (await load_flow_data(conn, invoice_id)).get("answers")
    answers: dict[str, Any] = dict(stored) if isinstance(stored, dict) else {}
    await merge_flow_data(conn, invoice_id, {"answers": {**answers, XML_SEEN_KEY: buyer}})


async def _is_current(conn: AsyncConnection[Any], job: Job) -> bool:
    """Return True when ``job`` may write; the loser of two runs writes nothing (R-5.1).

    The invoice is locked first, so a press or an edit that is still committing either finished
    (this job is superseded) or waits for this write (R-S5); ``is_superseded`` then takes the job's
    row lock, so two runs of one job serialize before the invoice state is read.
    """
    await lock_invoice(conn, job.invoice_id)
    if await is_superseded(conn, job):
        return False
    head = await load_invoice_head(conn, job.invoice_id)
    return head is not None and head.state == FETCHING_DOCS


async def _raise_broken_gap(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, result: FetchResult
) -> bool:
    """Raise PORTAL_BROKEN after the portal's newest attempts all failed technically (BR-F03).

    Return True when the portal is now broken, so the run that raises the gap gets
    no D167 retry (D170). An ignored gap is not broken: ``_portal_is_broken`` says
    the same, so the retry still waits.
    """
    if result.portal_key is None or result.reason not in TECHNICAL_REASONS:
        return False
    if not await technical_streak(conn, result.portal_key, inputs.cfg.gaps.broken_after):
        return False
    ctx = GapContext(profiles=inputs.cfg.profiles, gaps_cfg=inputs.cfg.gaps)
    ruc = learned_ruc(result.portal_key)
    portal = (
        inputs.directory.portals.get(result.portal_key)
        if ruc is None
        else await learned_portals.usable_entry(conn, ruc)
    )
    if ruc is not None and (portal is None or is_provider_page(portal.url)):
        # The run used the code's provider entry, so the gap is raised and closed against that one (D267).
        portal = (
            resolve_provider_entry(
                inputs.invoice.provider_page, None if portal is None else portal.url, ruc_emisor=str(ruc)
            )
            or portal
        )
    sighting = _broken_sighting(inputs, reading, result.portal_key, portal, result.reason)
    gap = await raise_gap(conn, ctx, sighting)
    return gap.state in _BROKEN_GAP_STATES


def _broken_sighting(
    inputs: _Inputs, reading: Reading, portal_key: str, portal: Portal | None, reason: FetchReason
) -> GapSighting:
    """Build one PORTAL_BROKEN sighting from the result and the reading (BR-F03, R-11.12, D157)."""
    ruc_emisor = reading.value("ruc_emisor")
    return GapSighting(
        kind=PORTAL_BROKEN,
        parts=(portal_key,),
        subject=KIND_SUBJECT[PORTAL_BROKEN].format(portal_key=portal_key),
        invoice_id=inputs.job.invoice_id,
        fields=IssueFields(
            kind=PORTAL_BROKEN,
            fingerprint=fingerprint(PORTAL_BROKEN, portal_key),
            ruc_emisor=None if ruc_emisor is None else int(ruc_emisor),
            razon_social=reading.value("razon_social"),
            tipo=reading.value("tipo"),
            reasons=(reason,),
            portal_key=portal_key,
            hint_url=None,
        ),
        raised_with=None if portal is None else config_digest(portal),
    )


async def _record_result(
    conn: AsyncConnection[Any],
    inputs: _Inputs,
    reading: Reading,
    fetcher: str,
    result: FetchResult,
    delay: timedelta | None,
) -> None:
    """Store an ``ok`` result's files and enqueue deliver, or schedule the next try, in one transaction.

    A ``captcha_asked`` result goes to the sender and the invoice waits (D209). A technical
    failure gets one retry on its first schedule entry (D167); every other failure, and a
    technical one with no retry left, moves the chain on at once. A Perunio miss while the mailbox
    waits starts the mailbox's wait instead, notice included, and a Perunio technical failure then
    waits out the mailbox schedule before its retry (D260). The summary goes out first
    in every outcome that does not move straight on (D206).
    """
    if result.reason is FetchReason.CAPTCHA_ASKED:
        await _record_ask(conn, inputs, fetcher, result)
    elif result.ok:
        await _record_found(conn, inputs, reading, fetcher, result)
    elif result.reason in WAIT_REASONS:
        await _record_wait(conn, inputs, reading, fetcher, delay)
    elif fetcher == PERUNIO_FETCHER and (mailbox_delay := _mailbox_delay(inputs)) is not None:
        # D260: Perunio had no file, so the mailbox's wait begins now, with the notice it held back.
        run_after = await run_after_delay(conn, mailbox_delay)
        await enqueue(conn, inputs.job.invoice_id, FETCH_STEP, run_after)
        await post_summary(conn, inputs.cfg, inputs.job.invoice_id)
        await _wait_notice(conn, inputs, reading, EMAIL_INBOX_FETCHER, run_after)
    elif result.reason in TECHNICAL_REASONS and delay is not None:
        # D167: a technical retry sends no notice and no admin alert.
        await post_summary(conn, inputs.cfg, inputs.job.invoice_id)
        await enqueue(conn, inputs.job.invoice_id, FETCH_STEP, await run_after_delay(conn, delay))
    else:
        await enqueue(conn, inputs.job.invoice_id, FETCH_STEP)
    await _alert_sign_ins(conn, inputs, fetcher, result)


def _asks_left(inputs: _Inputs, fetcher: str) -> bool:
    """Return whether ``fetcher`` may ask another captcha in this round (BR-F23, D209)."""
    history = [attempt for attempt in inputs.attempts if attempt.fetcher == fetcher]
    return captcha_tries_left(history, inputs.cfg.retrieval.captcha.ask_user_tries) > 0


async def _record_ask(conn: AsyncConnection[Any], inputs: _Inputs, fetcher: str, result: FetchResult) -> None:
    """Send the portal's captcha to the sender and park the invoice; the summary goes first (D206, D209)."""
    await post_summary(conn, inputs.cfg, inputs.job.invoice_id)
    ctx = AskContext(
        data_dir=inputs.data_dir,
        directory=inputs.directory,
        timeout_s=inputs.cfg.retrieval.captcha.ask_user_timeout_s,
        to=Addressee(inputs.head.origin_channel, inputs.head.profile_id),
    )
    invoice = AskedInvoice(
        invoice_id=inputs.job.invoice_id,
        ruc_emisor=inputs.invoice.ruc_emisor,
        after_wrong=_after_wrong(inputs.attempts, fetcher),
    )
    await ask(conn, ctx, invoice, result)


def _after_wrong(attempts: Sequence[Attempt], fetcher: str) -> bool:
    """Return True when ``fetcher``'s latest earlier attempt was a refused captcha answer (BR-F20)."""
    history = [attempt.reason for attempt in attempts if attempt.fetcher == fetcher]
    return bool(history) and history[-1] is FetchReason.CAPTCHA_WRONG


async def _record_found(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, fetcher: str, result: FetchResult
) -> None:
    """Store an ``ok`` result's files, say so, and move the invoice on to deliver (R-5.1, D257).

    A receipt the ``qr_link`` fetcher served closes its issuer's portal gap when the link is approved.
    """
    # shortcut: a fetched file's local_path stays under tmp/ until deliver moves it.
    for fetched in result.files:
        await add_file(
            conn,
            inputs.job.invoice_id,
            FileRecord(
                kind=fetched.kind,
                local_path=str(fetched.path),
                remote_ref=None,
                sha256=fetched.sha256,
                size=fetched.size,
            ),
        )
    await set_state(conn, inputs.job.invoice_id, DELIVERING, expected=FETCHING_DOCS)
    await _spend_perunio_choice(conn, inputs)
    await _prove_learned_entry(conn, result.portal_key, inputs.invoice.provider_page)
    if result.link is not None:
        await _prove_followed_link(conn, inputs, reading, result.link)
    repo = inputs.cfg.gaps.github.repo
    if fetcher == QR_LINK_FETCHER:
        # When the issuer's learned link is approved, a qr_link receipt ends its portal gap (D257).
        await close_served(conn, int(inputs.invoice.ruc_emisor), repo)
    await _found_notice(conn, inputs, reading, fetcher, result)
    await enqueue(conn, inputs.job.invoice_id, DELIVER_STEP)
    if fetcher == PERUNIO_FETCHER and _perunio_early(inputs):
        await _ask_to_teach(conn, inputs, reading)
    # The invoice got past the fetch step, so its fixed portal gaps close (R-11.9).
    # D259: an open gap stays open when Perunio brought the file; only a fixed one closes here.
    await close_if_fixed(conn, inputs.job.invoice_id, PORTAL_MISSING, repo)
    await close_if_fixed(conn, inputs.job.invoice_id, PORTAL_BROKEN, repo)


async def _prove_followed_link(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, link: FollowedLink
) -> None:
    """Count the receipt as a proof of the QR link that got its files, and tell the admins (BR-S12, D254).

    A proof that approves the link is also queued for the ops repo, when GitHub
    is on (R-5.11). The caller owns the transaction.
    """
    invoice = inputs.invoice
    numero = invoice.numero.lstrip("0") or "0"
    found = FoundByLink(
        invoice_id=inputs.job.invoice_id,
        ruc_emisor=int(invoice.ruc_emisor),
        razon_social=reading.value("razon_social"),
        receipt=f"{invoice.tipo}-{invoice.serie}-{numero}",
        link=link,
    )
    await record_found(conn, inputs.cfg.profiles, found, mirror_repo(inputs.cfg.gaps))


async def _prove_learned_entry(
    conn: AsyncConnection[Any], portal_key: str | None, provider_page: str | None
) -> None:
    """Move the learned entry a found fetch ran through from ``trial`` to ``worked`` (D219).

    An entry in any other state keeps it, and a directory entry has no learned row. A learned
    key with no row is a fetch through a provider's page (D267): the issuer is remembered as
    that provider's store, so its next receipt needs no link. The caller owns the transaction.
    ``provider_page`` is the provider page the receipt's link points to, if any.
    """
    ruc_emisor = None if portal_key is None else learned_ruc(portal_key)
    if ruc_emisor is None:
        return
    row = await learned_portals.get(conn, ruc_emisor)
    if row is not None:
        await learned_portals.set_state(
            conn, row.ruc_emisor, row.link_version, (learned_portals.TRIAL,), learned_portals.WORKED
        )
        return
    entry = provider_portal_for(provider_page, str(ruc_emisor))
    if entry is not None:
        await learned_portals.save_if_absent(
            conn, ruc_emisor, PROVIDER_LINK_VERSION, entry, learned_portals.WORKED
        )


async def _record_wait(
    conn: AsyncConnection[Any],
    inputs: _Inputs,
    reading: Reading,
    fetcher: str,
    delay: timedelta | None,
) -> None:
    """Schedule the retry of a wait and send its first notice; a wait with no delay moves on (D100, D206)."""
    run_after = None if delay is None else await run_after_delay(conn, delay)
    # D260: the mailbox's first look is followed at once by Perunio's try; its wait resumes after.
    perunio_next = FIRST_LOOK_THEN.get(fetcher) == PERUNIO_FETCHER and inputs.perunio_in_turn
    await enqueue(conn, inputs.job.invoice_id, FETCH_STEP, None if perunio_next else run_after)
    if run_after is not None and not perunio_next:
        await post_summary(conn, inputs.cfg, inputs.job.invoice_id)
        if _is_first_attempt(inputs.attempts, fetcher, WAIT_REASONS):
            await _wait_notice(conn, inputs, reading, fetcher, run_after)


#: The fetchers whose XML confirms the reading: the issuer's portal and the printed QR link;
#: a mailbox XML is unsigned until BR-F10 (D202), and the XML ``qr_link`` found on a host nobody
#: approved confirms nothing (D254).
CONFIRMING_FETCHERS = frozenset({PORTAL_FETCHER, QR_URL_FETCHER})


async def _found_notice(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, fetcher: str, result: FetchResult
) -> None:
    """Post the summary with BR-F16's lines, or queue BR-F16 when the summary is already out (D206, BR-F16).

    The lines come from :func:`_found_lines`; the summary carries them when it goes out
    with this ``ok`` fetch, otherwise BR-F16 is a message of its own.
    """
    text = await _found_lines(conn, inputs, reading, fetcher, result)
    if not await post_summary(conn, inputs.cfg, inputs.job.invoice_id, found_lines=text.split("\n")):
        await _notify(conn, inputs, "BR-F16", text)


async def _found_lines(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, fetcher: str, result: FetchResult
) -> str:
    """Confirm the reading with the fetched XML and return BR-F16's text for an ``ok`` fetch (D202, BR-F16).

    Only an XML from the issuer's portal or the printed QR link confirms the reading: a
    mailbox XML is unsigned until BR-F10, so it is filed but changes nothing (D202). The
    XML was matched to the invoice by R-5.6, so a parse failure here is a bug and raises, except for
    one the flow dropped (D242), which then confirms nothing.
    The second line names the fields the summary's ⚠️ Revisa named that are no longer doubtful.
    """
    invoice_id = inputs.job.invoice_id
    text = FOUND_LINE.format(docs_desc=docs_desc(sorted({fetched.kind for fetched in result.files})))
    xml_file = next((fetched for fetched in result.files if fetched.kind == "xml"), None)
    data = result.confirming_xml
    if xml_file is not None and fetcher in CONFIRMING_FETCHERS:
        data = await asyncio.to_thread(xml_file.path.read_bytes)
    # An XML naming another buyer confirms nothing: delivery asks about it (BR-F30, D246).
    if data is not None:
        try:
            buyer = other_xml_buyer(inputs.cfg, reading, data)
            xml_reading = parse_invoice_xml(data)
        except XmlRejected:
            if result.confirming_xml is None:
                raise
            return text  # a dropped XML that cannot be read must not fail the PDF
        if buyer is not None:
            return text
        confirmed = confirmed_by_xml(reading, xml_reading)
        await save_reading(conn, invoice_id, confirmed)
        today = await owner_today(conn, inputs.cfg.owner.timezone)
        still = review_fields(confirmed, inputs.cfg.extraction, today)
        named = set(confirmed_names(reading, confirmed))
        cleared = [
            name
            for name in review_fields(reading, inputs.cfg.extraction, today)
            if name in named and name not in still
        ]
        if cleared:
            text += "\n" + CONFIRMED_LINE.format(fields_desc=fields_desc(cleared))
    return text


def _mailbox_delay(inputs: _Inputs) -> timedelta | None:
    """Return the rest of the mailbox's wait when its latest try waits, else None (D260).

    The same delay ``_record_wait`` would have queued, now that Perunio has had its turn.
    shortcut: Perunio registered only after a gated first look runs at the first due job, so the
    first delay is served twice (a few minutes); accepted, as it is rare.
    """
    history = [attempt for attempt in inputs.attempts if attempt.fetcher == EMAIL_INBOX_FETCHER]
    if not history or history[-1].reason not in WAIT_REASONS:
        return None
    schedule = _schedule_entries(EMAIL_INBOX_FETCHER, inputs.flow, inputs.invoice, inputs.schedules)
    return retry_delay(EMAIL_INBOX_FETCHER, history[:-1], schedule)


def _is_first_attempt(attempts: Sequence[Attempt], fetcher: str, reasons: Collection[FetchReason]) -> bool:
    """Return True when ``fetcher`` has no earlier attempt whose reason is in ``reasons`` (D100)."""
    return not any(attempt.fetcher == fetcher and attempt.reason in reasons for attempt in attempts)


async def _wait_notice(
    conn: AsyncConnection[Any],
    inputs: _Inputs,
    reading: Reading,
    fetcher: str,
    next_at: datetime,
) -> None:
    """Queue the first wait's message: the inbox's BR-F13, else the portal line (D215, D232).

    BR-F13 goes once per invoice, so an edit's new round sends nothing (D215); a round
    after ``/reprocesar`` sends it again (D232).
    """
    invoice_id = inputs.job.invoice_id
    if fetcher != EMAIL_INBOX_FETCHER:
        await _notify(conn, inputs, None, FETCH_WAITING.format(id=invoice_id))
        return
    if await newest_rule(conn, invoice_id, (RULE_DOCS_NEEDED, RULE_REPROCESS)) == RULE_DOCS_NEEDED:
        return
    owner_timezone = ZoneInfo(inputs.cfg.owner.timezone)
    inbox_schedule = _schedule_entries(EMAIL_INBOX_FETCHER, inputs.flow, inputs.invoice, inputs.schedules)
    last_at = next_at + sum(inbox_schedule[1:], timedelta())
    today = await owner_today(conn, inputs.cfg.owner.timezone)
    looks = LookTimes(last_at.astimezone(owner_timezone), today)
    taught = await _approved_link(conn, reading)
    taught_url = None if taught is None else taught.url
    facts = StoreFacts(
        inputs.directory,
        taught_url is not None,
        person_only=await person_only_reason(conn, taught) is not None,
        ask_pdf=_open_link(inputs, reading, taught_url) is not None,
    )
    text = docs_needed_text(invoice_id, reading, inputs.flow, inputs.attempts, facts, looks)
    offer_portal = await _offer_portal(conn, inputs, reading)
    retry_perunio = await perunio_unconfirmed(conn, invoice_id)
    if retry_perunio:
        text = f"{text}\n{PERUNIO_RETRY_LINE}"
    text, links = _portal_links(text, inputs, reading, taught_url)
    buttons = docs_needed_buttons(invoice_id, offer_portal, perunio=retry_perunio)
    await _notify(conn, inputs, RULE_DOCS_NEEDED, text, buttons, links)


async def _approved_link(conn: AsyncConnection[Any], reading: Reading) -> TaughtLink | None:
    """Return the issuer's approved taught link, or None when it has none (D208)."""
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is None:
        return None
    link = await taught_links.get(conn, int(ruc_emisor))
    return link if link is not None and link.state == "approved" else None


def _store_portal(inputs: _Inputs, reading: Reading) -> Portal | None:
    """Return the issuer's configured portal, or None when it has none (R-5.8)."""
    ruc_emisor = reading.value("ruc_emisor")
    return None if ruc_emisor is None else portal_for(ruc_emisor, inputs.directory)


def _open_link(inputs: _Inputs, reading: Reading, taught_url: str | None) -> Link | None:
    """Return the "open the portal" link D208 offers, or None when it offers none."""
    return open_portal_link(inputs.attempts, _store_portal(inputs, reading), taught_url)


def _portal_links(
    text: str, inputs: _Inputs, reading: Reading, taught_url: str | None
) -> tuple[str, Sequence[Link]]:
    """Return ``text`` and the "open the portal" link D208 offers, with BR-F21's line when there is one."""
    return portal_offer(text, inputs.attempts, _store_portal(inputs, reading), taught_url, reading)


async def _offer_portal(conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading) -> bool:
    """Return True when BR-F13 offers [🔗] (D189, D232).

    Teaching is on, the issuer has no portal or link, and the invoice was not asked about its
    portal yet, so a BR-F13 after ``/reprocesar`` never carries a stale button.
    A provider's page the receipt points to changes nothing: its entry is built from code per
    receipt, so the issuer still has no portal entry of its own (BR-F13, D267).
    """
    ruc_emisor = reading.value("ruc_emisor")
    if not inputs.cfg.gaps.teach_via_chat or ruc_emisor is None:
        return False
    if await asked_portal(conn, inputs.job.invoice_id):
        return False
    if portal_for(ruc_emisor, inputs.directory) is not None:
        return False
    return not await taught_links.exists(conn, int(ruc_emisor))


async def _alert_sign_ins(
    conn: AsyncConnection[Any], inputs: _Inputs, fetcher: str, result: FetchResult
) -> None:
    """Alert the admins about each mailbox that needs a sign-in (BR-D01, D98, D100, D278).

    A flow with one mailbox alerts at the invoice's first such attempt. With several, the stored
    reason does not tell which one failed, so each account alerts once per ``SIGN_IN_ALERT_EVERY``
    whatever the invoice.
    """
    inbox_cfg = inputs.flow.email_inbox
    several = inbox_cfg is not None and len(inbox_cfg.mailboxes) > 1
    if not several and not _is_first_attempt(inputs.attempts, fetcher, {FetchReason.AUTH_REQUIRED}):
        return
    profiles = inputs.cfg.profiles
    for inbox in result.sign_ins:
        slug = AUTH_PROVIDER_SLUGS[inbox.provider]
        text = MESSAGES[RULE_AUTH_ADMIN].format(provider=slug, account=inbox.account)
        if several:
            key = f"{RULE_AUTH_ADMIN}:{slug}:{inbox.account}"
            await queue_rate_limited_alert(conn, profiles, key, SIGN_IN_ALERT_EVERY, RULE_AUTH_ADMIN, text)
        else:
            await queue_admin_alert(conn, profiles, RULE_AUTH_ADMIN, text)


async def _spend_perunio_choice(conn: AsyncConnection[Any], inputs: _Inputs) -> None:
    """End the sender's Perunio choice when this round was the chosen one (BR-F33, R-S5).

    Later rounds use the flow as configured, so none runs Perunio alone again.
    """
    if inputs.perunio_chosen:
        await merge_flow_data(conn, inputs.job.invoice_id, {PERUNIO_CHOSEN: False, PERUNIO_TRIED: True})


async def _exhausted(inputs: _Inputs, reading: Reading) -> _Outcome:
    """Move the invoice to MANUAL_REQUIRED with BR-F07's message (BR-F07)."""
    async with inputs.pool.connection() as conn, conn.transaction():
        if not await _is_current(conn, inputs.job):
            return _Outcome(fetcher=None, portal_key=None, reason=RULE_EXHAUSTED)
        await post_summary(conn, inputs.cfg, inputs.job.invoice_id)
        taught = await _approved_link(conn, reading)
        taught_url = None if taught is None else taught.url
        person_only = await person_only_reason(conn, taught) is not None
        if person_only:
            await _close_person_only_gap(conn, inputs, reading)
        gap = None if person_only else await _raise_portal_gap(conn, inputs, reading)
        own_company = reading.value("num_doc_adq") == inputs.cfg.owner.ruc
        text = manual_message(
            reading,
            inputs.flow,
            inputs.attempts,
            StoreFacts(
                inputs.directory,
                taught_url is not None,
                await _portal_is_broken(conn, reading, inputs.directory),
                own_company,
                person_only,
            ),
            gap_line=_gap_line(gap),
            # shortcut: Gastos also needs a kept photo; the buyer, the type and the total are checked here.
            registered=own_company
            and _is_factura_or_boleta(reading)
            and await _registered_with_photo(conn, inputs.job.invoice_id),
        )
        await set_state(
            conn, inputs.job.invoice_id, MANUAL_REQUIRED, rule_id=RULE_EXHAUSTED, expected=FETCHING_DOCS
        )
        unconfirmed = await perunio_unconfirmed(conn, inputs.job.invoice_id)
        await _spend_perunio_choice(conn, inputs)
        if unconfirmed:
            text = f"{text}\n{PERUNIO_RETRY_LINE}"
        elif inputs.perunio_offer:
            text = f"{text}\n{PERUNIO_OFFER_LINE}"
        text, links = _portal_links(text, inputs, reading, taught_url)
        await _notify(conn, inputs, RULE_EXHAUSTED, text, _exhausted_buttons(inputs, unconfirmed), links)
        await _ask_for_portal(conn, inputs, gap, reading)
    return _Outcome(fetcher=None, portal_key=None, reason=RULE_EXHAUSTED)


def _is_factura_or_boleta(reading: Reading) -> bool:
    """Return True for a factura or boleta with a total, the receipts Gastos takes (R-G57)."""
    total = reading.amount("total")
    return reading.value("tipo") in {"01", "03"} and total is not None and total > 0


async def _registered_with_photo(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return True when SUNAT confirmed the receipt: Gastos then registers it with its photo (D260)."""
    answer = await sunat_answer(conn, invoice_id)
    return answer is not None and accepted(answer[0])


def _exhausted_buttons(inputs: _Inputs, unconfirmed: bool = False) -> list[Button]:
    """Return BR-F07's buttons: retry, Perunio when offered (BR-F32) or retried (R-S5), then cancel."""
    invoice_id = str(inputs.job.invoice_id)
    perunio = (
        [Button(id=command_button_id("perunio", invoice_id), title=BUTTON_PERUNIO)]
        if inputs.perunio_offer or unconfirmed
        else []
    )
    return [
        retry_button(inputs.job.invoice_id),
        *perunio,
        Button(id=command_button_id("cancelar", invoice_id), title=BUTTON_VOID),
    ]


async def _portal_is_broken(conn: AsyncConnection[Any], reading: Reading, directory: StoreDirectory) -> bool:
    """Return True when the issuer's portal has an open or reported PORTAL_BROKEN gap (BR-F03)."""
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is None:
        return False
    portal = portal_for(ruc_emisor, directory)
    # An issuer with no configured portal is served by its learned entry (D219).
    portal_key = f"{LEARNED_KEY_PREFIX}{ruc_emisor}" if portal is None else portal.key
    gap = await get_gap(conn, fingerprint(PORTAL_BROKEN, portal_key))
    return gap is not None and gap.state in _BROKEN_GAP_STATES


async def _raise_portal_gap(conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading) -> GapRow | None:
    """Raise PORTAL_MISSING for an unknown portal and return its gap, or None (BR-F02, R-11.2)."""
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is None or not _saw_no_portal(inputs.attempts) or reading.document_url is not None:
        return None
    if _perunio_early(inputs):
        # D259: the gap was raised when the lookup found no portal; read it, do not count it again.
        return await get_gap(conn, fingerprint(PORTAL_MISSING, ruc_emisor))
    ctx = GapContext(profiles=inputs.cfg.profiles, gaps_cfg=inputs.cfg.gaps)
    return await raise_gap(conn, ctx, _portal_sighting(inputs, reading, ruc_emisor))


def _gap_line(gap: GapRow | None) -> str:
    """Return BR-F07's portal line when ``gap`` was raised and is not ignored (R-11.3)."""
    return "" if gap is None or gap.state == "ignored" else GAP_LINE_PORTAL


async def _ask_for_portal(
    conn: AsyncConnection[Any], inputs: _Inputs, gap: GapRow | None, reading: Reading
) -> None:
    """Ask the sender for the issuer's portal when BR-F02 is due (BR-F02, D190, D259).

    Due when this call raised the gap; for an unknown store Perunio ran first and raised it at
    once (D259), so it is due while the invoice was not asked yet.
    """
    if gap is None or not (gap.raised_now or _perunio_early(inputs)):
        return
    await _ask_to_teach(conn, inputs, reading)


async def _ask_to_teach(conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading) -> None:
    """Queue BR-F02 once per invoice while the issuer has no taught link (BR-F02, D190, D259)."""
    ruc_emisor = reading.value("ruc_emisor")
    if not inputs.cfg.gaps.teach_via_chat or ruc_emisor is None:
        return
    if await taught_links.exists(conn, int(ruc_emisor)) or await asked_portal(conn, inputs.job.invoice_id):
        return
    gap = await get_gap(conn, fingerprint(PORTAL_MISSING, ruc_emisor))
    if gap is not None and gap.state == "ignored":
        return
    razon_social = reading.value("razon_social") or UNKNOWN_ISSUER
    text = MESSAGES[RULE_ASK_PORTAL].format(razon_social=razon_social, ruc_emisor=ruc_emisor)
    await _notify(conn, inputs, RULE_ASK_PORTAL, text, ask_portal_buttons(inputs.job.invoice_id))


async def _close_person_only_gap(conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading) -> None:
    """Close the person-only issuer's gap, if one is still open, and its issue (D270).

    Covers a store that was person-only before D270 was deployed. A no-op when the gap is closed
    or was never raised. Does not commit.
    """
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is None:
        return
    github = inputs.cfg.gaps.github
    await close_open(conn, fingerprint(PORTAL_MISSING, ruc_emisor), github.repo if github.enabled else None)


async def _raise_early_gap(
    conn: AsyncConnection[Any], inputs: _Inputs, reading: Reading, result: FetchResult
) -> None:
    """Open the issuer's PORTAL_MISSING gap as soon as the portal lookup finds none (BR-F02, D259).

    Only where Perunio runs at once, which needs no taught link, so a person-only store (an approved
    link) never reaches this and BR-F07 is where its gap is closed (D270). One gap per issuer.
    """
    ruc_emisor = reading.value("ruc_emisor")
    if not inputs.perunio_may_go_early or result.reason is not FetchReason.NO_PORTAL or ruc_emisor is None:
        return
    ctx = GapContext(profiles=inputs.cfg.profiles, gaps_cfg=inputs.cfg.gaps)
    await raise_gap(conn, ctx, _portal_sighting(inputs, reading, ruc_emisor))


def _perunio_early(inputs: _Inputs) -> bool:
    """Return True when Perunio went right after a portal lookup that found no portal (D259)."""
    return inputs.perunio_may_go_early and _saw_no_portal(inputs.attempts)


def _saw_no_portal(attempts: Sequence[Attempt]) -> bool:
    """Return True when a fetcher reported that it found no portal (BR-F02)."""
    return any(attempt.reason is FetchReason.NO_PORTAL for attempt in attempts)


def _portal_sighting(inputs: _Inputs, reading: Reading, ruc_emisor: str) -> GapSighting:
    """Build one PORTAL_MISSING sighting from the reading and the attempts (BR-F02, R-11.12)."""
    razon_social = reading.value("razon_social")
    return GapSighting(
        kind=PORTAL_MISSING,
        parts=(ruc_emisor,),
        subject=KIND_SUBJECT[PORTAL_MISSING].format(ruc_emisor=ruc_emisor),
        invoice_id=inputs.job.invoice_id,
        fields=IssueFields(
            kind=PORTAL_MISSING,
            fingerprint=fingerprint(PORTAL_MISSING, ruc_emisor),
            ruc_emisor=int(ruc_emisor),
            razon_social=razon_social,
            tipo=reading.value("tipo"),
            reasons=tuple(attempt.reason for attempt in inputs.attempts),
            portal_key=None,
            hint_url=None,
        ),
    )


async def _notify(
    conn: AsyncConnection[Any],
    inputs: _Inputs,
    rule_id: str | None,
    text: str,
    buttons: Sequence[Button] = (),
    links: Sequence[Link] = (),
) -> None:
    """Queue ``text`` with its buttons and links for the invoice's sender in the caller's transaction."""
    head = inputs.head
    message = outbound(
        Addressee(head.origin_channel, head.profile_id), text, rule_id=rule_id, buttons=buttons, links=links
    )
    await queue_outbound(conn, message, invoice_id=inputs.job.invoice_id)


async def run_after_delay(conn: AsyncConnection[Any], delay: timedelta) -> datetime:
    """Return the database clock plus ``delay``; the caller owns the transaction (D65)."""
    cur = await conn.execute("SELECT now() + %s", (delay,))
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT now() + delay yielded no row")
    return cast(datetime, row[0])


def fetch_invoice(
    reading: Reading, invoice_id: int, *, xml_required: bool = True, pdf_required: bool = True
) -> FetchInvoice:
    """Return the fields a fetcher needs, or raise when the reading lacks one (R-5.1)."""
    ruc_emisor = reading.value("ruc_emisor")
    tipo = reading.value("tipo")
    serie = reading.value("serie")
    numero = reading.value("numero")
    fecha = reading.fecha()
    total = reading.amount("total")
    if (
        ruc_emisor is None
        or tipo is None
        or serie is None
        or numero is None
        or fecha is None
        or total is None
    ):
        raise RuntimeError(f"invoice {invoice_id} lacks the fields to fetch documents")
    return FetchInvoice(
        ruc_emisor=ruc_emisor,
        tipo=tipo,
        serie=serie,
        numero=numero,
        fecha=fecha,
        total=total,
        tipo_doc_adq=reading.value("tipo_doc_adq"),
        num_doc_adq=reading.value("num_doc_adq"),
        document_url=reading.document_url,
        provider_page=_provider_page(reading),
        xml_required=xml_required,
        pdf_required=pdf_required,
    )


def _provider_page(reading: Reading) -> str | None:
    """Return the provider's query page the receipt's link points to, or ``None`` (D267).

    The QR link counts when it is the page itself. A printed address or strip counts when it
    snaps to that page (BR-F14's repair), so a photo that lost half the address still finds it.
    """
    if is_provider_page(reading.document_url):
        return BIZLINKS_URL
    for text in (reading.printed_url, reading.url_strip):
        if text is None:
            continue
        for url in candidate_urls(text, None, frozenset()):
            if is_provider_page(url):
                return BIZLINKS_URL
    return None


def _attempts(rows: Sequence[tuple[str, str]]) -> list[Attempt]:
    """Return the stored ``(fetcher, reason)`` rows as chain attempts (R-5.7)."""
    return [Attempt(fetcher, FetchReason(reason)) for fetcher, reason in rows]


def _with_required_docs(result: FetchResult, required_docs: Sequence[str]) -> FetchResult:
    """Turn an ``ok`` fetch that lacks a required kind into ``missing_docs`` (R-5.1)."""
    if not result.ok:
        return result
    if not set(required_docs) - {fetched.kind for fetched in result.files}:
        return result
    for fetched in result.files:
        # the run folder's cleanup removes it; a raise here would retry and pay again (R-S5)
        with contextlib.suppress(OSError):
            fetched.path.unlink(missing_ok=True)
    return FetchResult(FetchReason.MISSING_DOCS, (), result.portal_key, sign_ins=result.sign_ins)


def _without_unneeded_xml(
    result: FetchResult, flow: Flow, cfg: Config, reading: Reading, *, confirming: bool = False
) -> FetchResult:
    """Drop an ``ok`` fetch's XML when the flow does not require one (D242).

    It is not stored or delivered or asked for. From a ``confirming`` fetcher (the issuer's portal
    or the printed QR link) its bytes ride on the result so BR-F16 can still confirm the reading
    with them, for nothing extra. One that names another buyer is kept, so delivery asks BR-F30 (D246).
    """
    if not result.ok or not flow.required_docs or "xml" in flow.required_docs:
        return result
    if any(fetched.kind == "xml" and _other_buyer_in(cfg, reading, fetched.path) for fetched in result.files):
        return result
    data = None
    for fetched in result.files:
        if fetched.kind == "xml":
            if confirming and data is None:
                # a file that cannot be read confirms nothing; it must not fail the PDF
                with contextlib.suppress(OSError):
                    data = fetched.path.read_bytes()
            # best effort: the file only lingers until the invoice's folder is removed
            with contextlib.suppress(OSError):
                fetched.path.unlink(missing_ok=True)
    kept = tuple(fetched for fetched in result.files if fetched.kind != "xml")
    return replace(result, files=kept, confirming_xml=data)


def _other_buyer_in(cfg: Config, reading: Reading, path: Path) -> str | None:
    """Return the other buyer the XML at ``path`` names (BR-F30); an unreadable one names none."""
    try:
        return other_xml_buyer(cfg, reading, path.read_bytes())
    except (OSError, XmlRejected):
        return None


def _dropped_buyer(
    result: FetchResult, required_docs: Sequence[str], cfg: Config, reading: Reading
) -> str | None:
    """Return the other buyer named by an XML that :func:`_with_required_docs` is about to drop."""
    if not result.ok or not set(required_docs) - {fetched.kind for fetched in result.files}:
        return None
    named = (_other_buyer_in(cfg, reading, fetched.path) for fetched in result.files if fetched.kind == "xml")
    return next((buyer for buyer in named if buyer is not None), None)


def _schedule_for(
    flow: Flow, invoice: FetchInvoice, schedules: Mapping[str, Schedule]
) -> Callable[[str], Sequence[timedelta]]:
    """Return each fetcher's retry schedule as parsed delays (D65, D98)."""

    def schedule(fetcher: str) -> Sequence[timedelta]:
        return _schedule_entries(fetcher, flow, invoice, schedules)

    return schedule


def _schedule_entries(
    fetcher: str, flow: Flow, invoice: FetchInvoice, schedules: Mapping[str, Schedule]
) -> Sequence[timedelta]:
    """Return a fetcher's delays from ``schedules``, or the D65 default when it has none (D65, D98)."""
    schedule = schedules.get(fetcher)
    return DEFAULT_RETRY_SCHEDULE if schedule is None else schedule(flow, invoice)
