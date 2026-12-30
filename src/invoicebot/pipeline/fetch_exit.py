"""How a receipt leaves its fetch round when the sender's own PDF settles it (D262, D269).

One home for the clean-up the button "📎 Te envío el PDF" and a PDF dropped while the receipt is
still fetching share: the editing pin, a Perunio choice and an open captcha all belong to the
round that ends.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import Config
from invoicebot.pipeline.steps import DELIVER_STEP
from invoicebot.pipeline.summary_post import post_summary
from invoicebot.queue.jobs import enqueue
from invoicebot.states import DELIVERING
from invoicebot.store import captchas
from invoicebot.store.flow_b import end_perunio_choice
from invoicebot.store.invoices import clear_editing, set_state


async def end_round(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Clear the editing pin, end a Perunio choice and remove an open captcha; does not commit."""
    await clear_editing(conn, invoice_id)
    await end_perunio_choice(conn, invoice_id)  # an unfinished chosen call keeps no press (R-S5)
    # shortcut: the captcha image stays until housekeeping removes the invoice's folder (as edits.py does).
    await captchas.delete(conn, invoice_id)


async def deliver_with_pdf(
    conn: AsyncConnection[Any], cfg: Config, invoice_id: int, *, expected: str
) -> None:
    """Move a receipt whose last missing document just arrived to ``DELIVERING`` (D262, D269).

    The summary goes out in the same transaction when it is not out yet (D206); a fetch job that runs
    later finds the state moved and does nothing (D95). The caller owns the transaction.
    """
    await end_round(conn, invoice_id)
    await set_state(conn, invoice_id, DELIVERING, expected=expected)
    await post_summary(conn, cfg, invoice_id)
    await enqueue(conn, invoice_id, DELIVER_STEP)
