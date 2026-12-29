"""Job handler that rewrites a filed receipt's Sheets row after a resend corrected it (D264).

The route step stored the corrected reading on the receipt (``DONE``) and cancelled the resent
copy with BR-E04. This step runs on that copy: it finds the receipt by the copy's natural key
and runs the receipt's Google sinks again with the copy's files. Drive reuses its names and
Sheets upserts by key (R-6.3), so the same row and the same files are written, never a second
one. Flow B (OneDrive) receipts are never corrected: the route step only corrects a flow with a
Sheets sink.
"""

from __future__ import annotations

import dataclasses
import logging
import time

from invoicebot.pipeline.deliver_google import GoogleDeliverContext, flow_sinks, load_inputs, run_sinks
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import CORRECT_ROW_STEP
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.states import DONE
from invoicebot.store.invoices import live_key_holder, load_invoice_head, load_reading

logger = logging.getLogger(__name__)


def make_correct_row_handler(context: GoogleDeliverContext) -> Handler:
    """Build the handler of the ``correct_row`` step (D264).

    A copy with no live holder of its key, or a holder no longer ``DONE``, has nothing to
    rewrite. A revoked token raises like any delivery, so the queue retries.
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        async with context.pool.connection() as conn, conn.transaction():
            copy = await load_reading(conn, job.invoice_id)
            head = await load_invoice_head(conn, job.invoice_id)
            key = None if copy is None or head is None else natural_key(head.profile_id, copy)
            holder = None if key is None else await live_key_holder(conn, key, excluding=job.invoice_id)
        if holder is None:
            return
        receipt = await load_inputs(
            context, dataclasses.replace(job, invoice_id=holder[0]), (DONE,), files_of=job.invoice_id
        )
        if receipt is None:
            return
        await run_sinks(context, receipt, flow_sinks(receipt.flow))
        logger.info(
            "step done",
            extra={
                "step": CORRECT_ROW_STEP,
                "invoice_id": job.invoice_id,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )

    return handle
