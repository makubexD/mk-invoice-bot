"""Job handler that rewrites a filed receipt's Sheets row after a resend corrected it (D264).

The route step stored the corrected reading on the receipt (``DONE``), cancelled the resent
copy with BR-E04 and left on the copy the receipt's id and the amounts it corrected. This step
rewrites only the cells of those amounts in the receipt's row, so the links to its files and
every other cell stay as filed. It needs no file: the copy's are never read. Flow B (OneDrive)
receipts are never corrected: the route step only corrects a flow with a Sheets sink.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from invoicebot.pipeline.deliver_google import GoogleDeliverContext, flow_sinks
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import CORRECT_ROW_STEP
from invoicebot.pipeline.values import invoice_values
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.sinks.sheet_rows import amend_row
from invoicebot.states import DONE
from invoicebot.store.flow_b import load_flow_data
from invoicebot.store.invoices import load_flow, load_invoice_head, load_reading, load_sunat_status

logger = logging.getLogger(__name__)

#: The copy's flow data key that carries the receipt's id and the corrected amounts.
FLOW_DATA_KEY = "correct_row"


def make_correct_row_handler(context: GoogleDeliverContext) -> Handler:
    """Build the handler of the ``correct_row`` step (D264).

    A receipt that is gone, no longer ``DONE`` or whose key has no row leaves a warning and
    nothing written: the reading is already corrected and the sheet is not touched. A Google
    failure, a revoked token included, raises so the queue retries.
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        async with context.pool.connection() as conn:
            data = (await load_flow_data(conn, job.invoice_id)).get(FLOW_DATA_KEY)
            receipt_id, changed = _target(data)
            head = None if receipt_id is None else await load_invoice_head(conn, receipt_id)
            reading = None if receipt_id is None else await load_reading(conn, receipt_id)
            flow_name = None if receipt_id is None else await load_flow(conn, receipt_id)
            status = None if receipt_id is None else await load_sunat_status(conn, receipt_id)
        flow = None if flow_name is None else context.cfg.flows.get(flow_name)
        if head is None or reading is None or flow is None or head.state != DONE:
            _skipped(job, "the receipt is gone or no longer filed")
            return
        key = natural_key(head.profile_id, reading)
        if key is None:
            _skipped(job, "the receipt has no natural key")
            return
        sinks = flow_sinks(flow)
        sheet = context.sheets[sinks.sheets.account]
        values = invoice_values(reading, None, status)
        if not await amend_row(sinks.sheets, sheet, key, values, changed):
            _skipped(job, "the receipt's row is not in the sheet")
            return
        logger.info(
            "step done",
            extra={
                "step": CORRECT_ROW_STEP,
                "invoice_id": job.invoice_id,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )

    return handle


def _target(data: Any) -> tuple[int | None, tuple[str, ...]]:
    """Return the receipt's id and the corrected amounts the copy carries, or (None, ())."""
    if not isinstance(data, dict):
        return None, ()
    receipt = data.get("receipt")
    changed = data.get("changed")
    if not isinstance(receipt, int) or not isinstance(changed, list):
        return None, ()
    return receipt, tuple(str(name) for name in changed)


def _skipped(job: Job, reason: str) -> None:
    """Warn that the sheet was left as it is, naming no data of the receipt."""
    logger.warning(
        "correct_row left the sheet unchanged: %s",
        reason,
        extra={"step": CORRECT_ROW_STEP, "invoice_id": job.invoice_id},
    )
