"""Job handler that files a confirmed receipt's row before its PDF (R-5.9, D251).

:func:`make_file_pending_handler` builds the handler of the ``file_pending`` step. With the
invoice locked it first releases a row that no longer matches the invoice (BR-D30), or tells the
admins about one that SUNAT no longer confirms (BR-D31), in its own transaction. Then, when the
receipt may file early, it records the row's key and flow and runs the flow's Google sinks with
no PDF. It never changes the invoice's state, sends the sender
nothing and unlinks no file, so the later delivery updates the same row (R-6.3).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import Config
from invoicebot.logging import error_where
from invoicebot.pipeline.deliver import unaccepted_xml_buyer
from invoicebot.pipeline.deliver_google import GoogleDeliverContext, flow_sinks, load_inputs, run_sinks
from invoicebot.pipeline.flow_docs import FlowResolver, as_configured
from invoicebot.pipeline.orphan_row import release_if_stale
from invoicebot.pipeline.outgoing import queue_admin_alert
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import FILE_PENDING_STEP
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import MESSAGES, PENDING_PDF_CELL
from invoicebot.sinks.drive_files import LINK_PDF
from invoicebot.states import CANCELLED, FETCHING_DOCS, MANUAL_REQUIRED, WAITING_CAPTCHA
from invoicebot.store.flow_b import load_flow_data
from invoicebot.store.invoices import (
    get_file_path,
    load_flow,
    load_invoice_head,
    load_reading,
    lock_invoice,
    pending_row,
    set_pending_row,
    sunat_answer,
)
from invoicebot.sunat.verdict import accepted

logger = logging.getLogger(__name__)

#: The states a receipt still waits for its PDF in.
_EARLY_STATES = (FETCHING_DOCS, WAITING_CAPTCHA, MANUAL_REQUIRED)
#: The admin notice for a row that stays but is no longer confirmed (BR-D31).
_RULE_STALE_ROW = "BR-D31"
#: The cap of the release and of the write, each far under the job lease (a hung write never fails).
FILE_PENDING_TIMEOUT_S = 60.0


def make_file_pending_handler(
    context: GoogleDeliverContext, flow_resolver: FlowResolver = as_configured
) -> Handler:
    """Build the handler of the early filing step (R-5.9, D251).

    A receipt files early when its flow has ``deliver_without_docs`` and requires a PDF,
    SUNAT accepted it and no PDF is stored. A failed release or notice is retried like any job. A failed
    write, a revoked token included, is logged and completes the job: the delivery writes the
    row later as before.
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        # Outside the catch-all: this may be all that sends BR-D30 or BR-D31, so a failure is retried.
        async with (
            asyncio.timeout(FILE_PENDING_TIMEOUT_S),
            context.pool.connection() as conn,
            conn.transaction(),
        ):
            await lock_invoice(conn, job.invoice_id)
            current = await _release_stale(conn, context, job.invoice_id)
            # Not from _claim_row, which releases again and would send the notice twice.
            if current is not None and current[0] in _EARLY_STATES:
                await _warn_unconfirmed_row(conn, context, job.invoice_id)
        try:
            async with asyncio.timeout(FILE_PENDING_TIMEOUT_S):
                filed = await _file(context, flow_resolver, job)
        # A side step: whatever breaks it, the invoice goes on to its normal delivery (D251).
        except Exception as err:
            logger.error(
                "step failed: %s at %s",
                type(err).__name__,
                error_where(err),
                extra={"step": FILE_PENDING_STEP, "invoice_id": job.invoice_id},
            )
            return
        logger.info(
            "step done",
            extra={
                "step": FILE_PENDING_STEP,
                "invoice_id": job.invoice_id,
                "filed": filed,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )

    return handle


async def _file(context: GoogleDeliverContext, flow_resolver: FlowResolver, job: Job) -> bool:
    """Release a stale row, then write the early one when it is due; say whether it was written."""
    async with context.pool.connection() as conn, conn.transaction():
        await lock_invoice(conn, job.invoice_id)
        if not await _claim_row(conn, context, flow_resolver, job):
            return False
    invoice = await load_inputs(context, job, _EARLY_STATES)
    if invoice is None:
        return False
    await run_sinks(context, invoice, flow_sinks(invoice.flow), {LINK_PDF: PENDING_PDF_CELL})
    return True


async def _claim_row(
    conn: AsyncConnection[Any], context: GoogleDeliverContext, flow_resolver: FlowResolver, job: Job
) -> bool:
    """Settle the invoice's pending row and record the one to write now, if any (D251).

    The row is recorded before the sinks run, so a cancel during the Google calls sees it.
    """
    current = await _release_stale(conn, context, job.invoice_id)
    if current is None:
        return False
    state, key, flow_name = current
    # A crashed run may have been cut mid-write, so it is not repeated.
    if job.crashes or state not in _EARLY_STATES or key is None or flow_name is None:
        return False
    if not await _may_file(conn, context, flow_resolver, job.invoice_id, flow_name):
        return False
    await set_pending_row(conn, job.invoice_id, (key, flow_name))
    return True


async def _release_stale(
    conn: AsyncConnection[Any], context: GoogleDeliverContext, invoice_id: int
) -> tuple[str, str | None, str | None] | None:
    """Release a row that no longer matches, and return the invoice's (state, key, flow name) (BR-D30)."""
    head = await load_invoice_head(conn, invoice_id)
    if head is None:
        return None
    reading = await load_reading(conn, invoice_id)
    flow_name = await load_flow(conn, invoice_id)
    key = None if reading is None else natural_key(head.profile_id, reading)
    current = None if head.state == CANCELLED else (key, flow_name)
    await release_if_stale(conn, context.admins, context.cfg.flows, invoice_id, current)
    return head.state, key, flow_name


async def _warn_unconfirmed_row(
    conn: AsyncConnection[Any], context: GoogleDeliverContext, invoice_id: int
) -> None:
    """Tell the admins to check the pending row SUNAT no longer confirms (BR-D31).

    The row stays, so each run that finds it so sends one notice.
    """
    row = await pending_row(conn, invoice_id)
    if row is None:
        return
    answer = await sunat_answer(conn, invoice_id)
    if answer is not None and accepted(answer[0]):
        return
    key, flow_name = row
    # The release before this dropped any row whose flow is no longer configured.
    label = context.cfg.flows[flow_name].label
    text = MESSAGES[_RULE_STALE_ROW].format(clave=key, flow_label=label, id=invoice_id)
    await queue_admin_alert(conn, context.admins, _RULE_STALE_ROW, text, invoice_id=invoice_id)


async def _may_file(
    conn: AsyncConnection[Any],
    context: GoogleDeliverContext,
    flow_resolver: FlowResolver,
    invoice_id: int,
    flow_name: str,
) -> bool:
    """Whether the flow files early and this receipt is accepted and still has no PDF (R-5.9)."""
    flow = context.cfg.flows.get(flow_name)
    if flow is None or not flow.deliver_without_docs:
        return False
    if "pdf" not in (await flow_resolver(conn, flow_name, flow)).required_docs:
        return False
    answer = await sunat_answer(conn, invoice_id)
    if answer is None or not accepted(answer[0]):
        return False
    if await get_file_path(conn, invoice_id, "pdf") is not None:
        return False
    return not await _names_other_buyer(conn, context.cfg, invoice_id)


async def _names_other_buyer(conn: AsyncConnection[Any], cfg: Config, invoice_id: int) -> bool:
    """Whether BR-F30 is still to be asked, so nothing may be filed yet (D246)."""
    reading = await load_reading(conn, invoice_id)
    if reading is None:
        return False
    path = await get_file_path(conn, invoice_id, "xml")
    xml = None if path is None else await asyncio.to_thread(Path(path).read_bytes)
    flow_data = await load_flow_data(conn, invoice_id)
    return unaccepted_xml_buyer(cfg, reading, flow_data, xml) is not None
