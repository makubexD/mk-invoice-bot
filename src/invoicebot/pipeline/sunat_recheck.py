"""Job handler that asks SUNAT again and alerts the owner when the answer changed (BR-V01, D125).

:func:`make_sunat_recheck_handler` builds the handler of the ``sunat_recheck`` job step.
The validate step and each earlier recheck enqueue it after a BR-V01 (missing) or BR-V04
(unavailable) verdict. It asks SUNAT outside any transaction, stores the answer with an
incremented ``rechecks`` count, schedules another recheck while the count is below
:data:`MAX_RECHECKS`, and — when a later answer turns into BR-V02 or BR-V06 — tells the
admins without moving the invoice: the sender already accepted or answered it (D125). An invoice
still waiting in ``VALIDATING`` (code 0 at validation, D260) is moved on by the answer instead: a
found receipt starts the fetch chain, and one SUNAT never registers after the last re-check goes to
``MANUAL_REQUIRED``.
A cancelled invoice, one with no reading, an incomplete reading or one another check
superseded meanwhile writes nothing and makes the job end quietly. With the validez API
off, :func:`make_apiperu_recheck_handler` asks apiperu about its own BR-V01 answers (R-4.4);
with both off, :func:`skip_recheck` serves the step so a queued recheck never fails its invoice.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

import httpx
from psycopg import AsyncConnection

from invoicebot.config.models import Config
from invoicebot.extract.confirm import CONFLICT, NUMBER_PAIR
from invoicebot.extract.fields import FULL_CONFIDENCE, REQUIRED, Field, Reading
from invoicebot.pipeline.outgoing import queue_admin_alert
from invoicebot.pipeline.questions import PRINTED_SOURCES
from invoicebot.pipeline.steps import SUNAT_RECHECK_STEP
from invoicebot.pipeline.validate import (
    ask_sunat,
    give_up_waiting,
    qualifies,
    recheck_run_after,
    resume_validation,
)
from invoicebot.queue.jobs import Job, enqueue, is_superseded
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import MESSAGES, fields_desc
from invoicebot.secrets import Secrets
from invoicebot.states import CANCELLED, VALIDATING
from invoicebot.store.db import Pool
from invoicebot.store.invoices import (
    CpStatus,
    bump_rechecks,
    load_invoice_head,
    load_reading,
    lock_sunat_rechecks,
    save_reading,
    set_sunat_status,
    sunat_answer,
    sunat_rechecks,
)
from invoicebot.sunat.validator import Validator
from invoicebot.sunat.verdict import RULE_ANNULLED, RULE_MISSING, RULE_NOT_AUTHORIZED, Verdict, decide

logger = logging.getLogger(__name__)

#: How many times SUNAT is asked again before the recheck stops (BR-V01, D125).
MAX_RECHECKS = 3

#: What judges an apiperu recheck that got no answer: the receipt is still missing (D244).
_STILL_MISSING = CpStatus(estado_cp=0, estado_ruc=None, cond_domi_ruc=None)

#: The admin rule that reports a question verdict a recheck can flip to (BR-V02, BR-V06).
_ADMIN_RULES: Mapping[str, str] = MappingProxyType(
    {RULE_ANNULLED: "BR-V02_admin", RULE_NOT_AUTHORIZED: "BR-V06_admin"}
)


@dataclass(frozen=True)
class _Recheck:
    """The invoice a recheck asks about and the count it carries when it starts (D125)."""

    invoice_id: int
    reading: Reading
    rechecks: int


async def skip_recheck(job: Job) -> None:
    """End a queued recheck quietly because validation is off (D125)."""
    logger.info(
        "sunat recheck skipped: validation is off",
        extra={"step": SUNAT_RECHECK_STEP, "invoice_id": job.invoice_id},
    )


def make_sunat_recheck_handler(pool: Pool, http: httpx.AsyncClient, secrets: Secrets, cfg: Config) -> Handler:
    """Build the handler that asks SUNAT again in ``sunat_recheck`` (BR-V01, D125).

    It reads the invoice and its count, asks SUNAT with no transaction held, then in one
    transaction stores the answer with the count incremented and, depending on the
    verdict, schedules the next recheck or alerts the admins. It changes the state
    only of an invoice waiting in ``VALIDATING`` (D260); any other state is left alone, so a state
    change another handler committed meanwhile is harmless.
    A cancelled invoice, one with no reading, or an incomplete reading ends the job
    quietly; so does another check that committed a new count first.
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        async with pool.connection() as conn:
            recheck = await _read(conn, job.invoice_id)
        if recheck is None:
            return
        try:
            status = await ask_sunat(pool, http, secrets, cfg, recheck.reading)
        except ValueError:
            logger.warning(
                "sunat recheck skipped: incomplete reading",
                extra={"step": SUNAT_RECHECK_STEP, "invoice_id": job.invoice_id},
            )
            return
        verdict = decide(status, None)
        async with pool.connection() as conn, conn.transaction():
            await _record(conn, recheck, cfg, status, verdict)
        _log_done(job, started)

    return handle


def make_apiperu_recheck_handler(pool: Pool, cfg: Config, validator: Validator) -> Handler:
    """Build the handler that asks apiperu again about a receipt SUNAT did not have (R-4.4).

    It calls only while the stored code is 0, fewer than :data:`MAX_RECHECKS` checks were
    made, the receipt still qualifies and no newer recheck is queued, so an edit never
    leaves a second chain of paid calls. No answer counts as a check and leaves the code
    at 0. Nothing is written when a value SUNAT was asked about changed during the call.
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        recheck = await _due(pool, cfg, job)
        if recheck is None:
            return
        status = await validator.check(recheck.reading)
        verdict = decide(status or _STILL_MISSING, None)
        async with pool.connection() as conn, conn.transaction():
            # Both locks come before the comparison, so no edit can land after it.
            if await is_superseded(conn, job) or await lock_sunat_rechecks(conn, job.invoice_id) is None:
                return
            reading = await load_reading(conn, job.invoice_id)
            if reading is None or _asked(reading) != _asked(recheck.reading):
                return
            await _record(conn, recheck, cfg, status, verdict)
        _log_done(job, started)

    return handle


def _log_done(job: Job, started: float) -> None:
    """Log that the recheck ran, with its duration."""
    logger.info(
        "step done",
        extra={
            "step": SUNAT_RECHECK_STEP,
            "invoice_id": job.invoice_id,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )


def _asked(reading: Reading) -> tuple[str | None, ...]:
    """Return the values apiperu is asked about."""
    return tuple(reading.value(name) for name in REQUIRED)


async def _due(pool: Pool, cfg: Config, job: Job) -> _Recheck | None:
    """Load what an apiperu recheck asks about, or None when no call is due."""
    async with pool.connection() as conn, conn.transaction():
        if await is_superseded(conn, job):
            return None
        recheck = await _read(conn, job.invoice_id)
        if recheck is None or recheck.rechecks >= MAX_RECHECKS:
            return None
        if await sunat_answer(conn, job.invoice_id) != (0,) or not qualifies(recheck.reading, cfg):
            return None
        return recheck


async def _read(conn: AsyncConnection[Any], invoice_id: int) -> _Recheck | None:
    """Load the invoice's reading and recheck count, or None when there is nothing to do.

    A missing invoice, a cancelled one or one without a reading ends the job quietly.
    """
    invoice = await load_invoice_head(conn, invoice_id)
    if invoice is None or invoice.state == CANCELLED:
        return None
    reading = await load_reading(conn, invoice_id)
    if reading is None:
        return None
    return _Recheck(
        invoice_id=invoice_id,
        reading=reading,
        rechecks=await sunat_rechecks(conn, invoice_id),
    )


async def _record(
    conn: AsyncConnection[Any],
    recheck: _Recheck,
    cfg: Config,
    status: CpStatus | None,
    verdict: Verdict,
) -> None:
    """Store the answer and act on the verdict in the caller's transaction (D125).

    It locks the row first: a cancelled invoice, or one whose count another check
    changed after :func:`_read`, is left untouched and nothing is enqueued.
    """
    locked = await lock_sunat_rechecks(conn, recheck.invoice_id)
    if locked is None:
        return
    state, stored_rechecks = locked
    if state == CANCELLED or stored_rechecks != recheck.rechecks:
        return
    count = stored_rechecks + 1
    if status is None:
        await bump_rechecks(conn, recheck.invoice_id, count)
    else:
        await set_sunat_status(conn, recheck.invoice_id, status, rechecks=count)
    if status is None and state == VALIDATING and await sunat_answer(conn, recheck.invoice_id) == (0,):
        # A silent SUNAT must not shorten the wait of a receipt it reported missing: tomorrow, not minutes.
        verdict = replace(verdict, rule_id=RULE_MISSING)
    # D260: an invoice waiting in VALIDATING resumes on an answer; the chain starts once, under the lock.
    if await resume_validation(conn, cfg, recheck.invoice_id, recheck.reading, verdict):
        return
    if verdict.ask:
        await _alert(conn, cfg, recheck, verdict.rule_id)
    elif verdict.recheck and count < MAX_RECHECKS:
        run_after = await recheck_run_after(conn, verdict, count + 1)
        await enqueue(conn, recheck.invoice_id, SUNAT_RECHECK_STEP, run_after)
    if count >= MAX_RECHECKS and await _still_unregistered(conn, recheck.invoice_id, status):
        await _flag_unproven(conn, cfg, recheck)
        await give_up_waiting(conn, recheck.invoice_id)


async def _still_unregistered(conn: AsyncConnection[Any], invoice_id: int, status: CpStatus | None) -> bool:
    """Return whether the latest answer, or with none the stored one, is that SUNAT lacks it (BR-V01)."""
    if status is not None:
        return status.estado_cp == 0
    return await sunat_answer(conn, invoice_id) == (0,)


async def _flag_unproven(conn: AsyncConnection[Any], cfg: Config, recheck: _Recheck) -> None:
    """Flag the required fields nothing proves and tell the admins to review them (BR-V01, D246).

    The caller holds the row lock. Nothing is written or sent when a value SUNAT was asked
    about changed during the call. The state does not change.
    """
    reading = await load_reading(conn, recheck.invoice_id)
    if reading is None or _asked(reading) != _asked(recheck.reading):
        return
    unproven = {
        name: _doubted(name, field)
        for name in REQUIRED
        if (field := reading.fields.get(name)) is not None and _unproven(field)
    }
    if unproven:
        await save_reading(conn, recheck.invoice_id, replace(reading, fields={**reading.fields, **unproven}))
    text = MESSAGES["BR-V01_admin"].format(
        id=recheck.invoice_id,
        serie=reading.value("serie") or "",
        numero=reading.value("numero") or "",
        fields_desc=fields_desc(list(unproven)) if unproven else "ninguno",
    )
    await queue_admin_alert(conn, cfg.profiles, "BR-V01_admin", text)


def _doubted(name: str, field: Field) -> Field:
    """Return ``field`` marked for review.

    A conflict on the number outlives SUNAT finding the document, so a number the readers
    agreed on only loses its confidence, which that answer gives back (D246).
    """
    if name in NUMBER_PAIR and field.flag != CONFLICT:
        return replace(field, confidence=0.0)
    return replace(field, flag=CONFLICT)


def _unproven(field: Field) -> bool:
    """Return whether only the print was read, and doubtfully, or the field is already flagged."""
    if field.flag is not None:
        return True
    return field.source in PRINTED_SOURCES and field.confidence < FULL_CONFIDENCE


async def _alert(conn: AsyncConnection[Any], cfg: Config, recheck: _Recheck, rule_id: str | None) -> None:
    """Tell the admins that a recheck found BR-V02 or BR-V06; the state stays put (D125)."""
    if rule_id is None:
        raise RuntimeError("a recheck ask verdict has no rule")
    admin_rule = _ADMIN_RULES[rule_id]
    text = MESSAGES[admin_rule].format(
        id=recheck.invoice_id,
        serie=recheck.reading.value("serie") or "",
        numero=recheck.reading.value("numero") or "",
    )
    await queue_admin_alert(conn, cfg.profiles, admin_rule, text)
