"""Send a stuck or parked invoice back to its step (S4.9, R-11.9, BR-D01)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.pipeline.deliver import DELIVER_STEP
from invoicebot.pipeline.fetch import FETCH_STEP
from invoicebot.pipeline.fetch_key import retry_key_fetch
from invoicebot.pipeline.handlers import document_message
from invoicebot.pipeline.key_data import awaiting_key
from invoicebot.pipeline.steps import DOWNLOAD_STEP, EXTRACT_STEP
from invoicebot.pipeline.validate import ask_sunat_again
from invoicebot.queue.jobs import enqueue
from invoicebot.states import BATCHED, DELIVERING, FAILED, FETCHING_DOCS, MANUAL_REQUIRED, RECEIVED
from invoicebot.store.flow_b import FAILED_BATCH_STATE, end_perunio_choice, get_batch_state
from invoicebot.store.invoices import (
    has_file,
    load_flow,
    resume_pending_auth,
    set_state,
    start_fetch_round,
)
from invoicebot.store.resends import release_resends


async def retry_documents(conn: AsyncConnection[Any], invoice_id: int, state: str) -> bool:
    """Send a failed, manual or fetching invoice back to its fetch step in a new round, if it has a flow.

    A receipt SUNAT never registered goes back to ask SUNAT again instead (BR-V01, D260).

    A key invoice with no file has nothing to fetch documents for: its key is fetched again (R-S12).
    The sender's Perunio choice ends here: a retry never pays unsaid (R-S5). S4.9, D96, D166, D226.
    """
    await end_perunio_choice(conn, invoice_id)  # the press that asks Perunio sets it again after this (R-S5)
    if await awaiting_key(conn, invoice_id) is not None:
        return await retry_key_fetch(conn, invoice_id, state)
    if state == FAILED and await load_flow(conn, invoice_id) is None:
        return False
    if state == MANUAL_REQUIRED and await ask_sunat_again(conn, invoice_id):
        return True
    await set_state(conn, invoice_id, FETCHING_DOCS, expected=state)
    await start_fetch_round(conn, invoice_id)
    await enqueue(conn, invoice_id, FETCH_STEP)
    return True


async def retry_reading(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Send a failed invoice that never got a flow back to its download or extract step (BR-S03, D190).

    A key invoice with no file and no PDF from the sender fetches its key again instead (R-S12).
    """
    if await awaiting_key(conn, invoice_id) is not None and await document_message(conn, invoice_id) is None:
        await retry_key_fetch(conn, invoice_id, FAILED)
        return
    await set_state(conn, invoice_id, RECEIVED, expected=FAILED)
    step = EXTRACT_STEP if await has_file(conn, invoice_id) else DOWNLOAD_STEP
    await enqueue(conn, invoice_id, step)


async def retry_delivery(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Send an invoice whose batch failed back to deliver, which resends it (S4.9, D96)."""
    if await get_batch_state(conn, invoice_id) != FAILED_BATCH_STATE:
        return False
    await set_state(conn, invoice_id, DELIVERING, expected=BATCHED)
    await enqueue(conn, invoice_id, DELIVER_STEP)
    return True


async def resume_delivery(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Send a manual invoice back to deliver, which resends its batch (R-11.9)."""
    await set_state(conn, invoice_id, DELIVERING, expected=MANUAL_REQUIRED)
    await enqueue(conn, invoice_id, DELIVER_STEP)


async def resume_waiting(conn: AsyncConnection[Any], provider: str, account: str) -> int:
    """Queue the account's work that waited for sign-in: parked deliveries and resends (BR-D01).

    A parked invoice moves to ``DELIVERING`` with a deliver job; a filed invoice's waiting resend
    is queued again. Return how many. The caller owns the transaction, so no invoice is left
    without its job.
    """
    invoice_ids = await resume_pending_auth(conn, provider, account)
    for invoice_id in invoice_ids:
        await enqueue(conn, invoice_id, DELIVER_STEP)
    resends = await release_resends(conn, provider, account)
    for invoice_id, step in resends:
        await enqueue(conn, invoice_id, step)
    return len(invoice_ids) + len(resends)
