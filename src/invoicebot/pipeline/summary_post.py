"""Saves the summary's inputs and posts the routed-invoice summary once (D206).

D206 moves the summary from the validate step to the end of the fetch step, so the
sender gets one message after the files are looked for. :func:`save_summary_inputs`
keeps what validate knows (the routing rule and the SUNAT lines) in the invoice's flow
data; :func:`post_summary` builds the text from the current reading, queues it and marks
it ``posted`` so a retry or a later step never sends a second one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.config.models import Config, Extraction, Flow
from invoicebot.pipeline.key_data import has_official_pdf
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.questions import summary_buttons
from invoicebot.pipeline.summary import flow_line, review_fields, summary_text
from invoicebot.rules.messages_es import SUMMARY_MOVING, SUMMARY_MOVING_QUIET, SUMMARY_TAP_HINT
from invoicebot.states import EDITABLE
from invoicebot.store.clock import owner_today
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.store.invoices import InvoiceHead, load_flow, load_invoice_head, load_reading, lock_invoice

#: The flow-data key that holds the saved inputs and the ``posted`` mark (D206).
SUMMARY_KEY = "summary"
#: The inputs kept aside while the sender is asked about the comprobante (BR-V02, BR-V06).
HELD_KEY = "summary_held"


@dataclass(frozen=True)
class SummaryContext:
    """What building a summary needs from the config: the flows, extraction rules and the owner's timezone."""

    flows: Mapping[str, Flow]
    extraction: Extraction
    timezone: str


def moving_line(buttons: Sequence[Button]) -> str:
    """Return the summary's last line: it invites a press only when it carries buttons (D189)."""
    return SUMMARY_MOVING if buttons else SUMMARY_MOVING_QUIET


async def save_summary_inputs(
    conn: AsyncConnection[Any], invoice_id: int, *, rule_id: str, extra_lines: Sequence[str]
) -> None:
    """Save the rule and the extra lines the summary will carry; does not commit (D206)."""
    await merge_flow_data(
        conn, invoice_id, {SUMMARY_KEY: {"rule_id": rule_id, "extra_lines": list(extra_lines)}}
    )


async def hold_summary_inputs(
    conn: AsyncConnection[Any], invoice_id: int, *, rule_id: str, extra_lines: Sequence[str]
) -> None:
    """Keep the inputs aside until the sender accepts the comprobante; does not commit (BR-V02, BR-V06).

    No saved inputs remain meanwhile, so nothing posts a summary, not even a fetch still
    running from before an edit, and no earlier validation's line survives (D206).
    """
    held = {"rule_id": rule_id, "extra_lines": list(extra_lines)}
    await merge_flow_data(conn, invoice_id, {SUMMARY_KEY: None, HELD_KEY: held})


async def release_summary_inputs(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Save the held inputs once the sender accepted the comprobante; does not commit (BR-V02)."""
    held = (await load_flow_data(conn, invoice_id)).get(HELD_KEY)
    if isinstance(held, dict):
        await save_summary_inputs(conn, invoice_id, rule_id=held["rule_id"], extra_lines=held["extra_lines"])


async def post_summary(
    conn: AsyncConnection[Any], cfg: Config, invoice_id: int, *, found_lines: Sequence[str] = ()
) -> bool:
    """Queue the summary in the caller's transaction and return True, or return False (D206).

    Nothing is queued when no inputs were saved or the summary was already ``posted``.
    The invoice row is locked first, so two transactions never both post it. The buttons
    follow D189 only while an edit is still accepted: a summary that goes out with the move
    to ``DELIVERING`` carries none, since [Corregir] and [Anular] are valid only until
    delivery starts (R-3.4). With no ``found_lines`` the text ends with the moving line
    (D189); with them it ends with those lines and, when it has buttons, the tap hint.
    """
    await lock_invoice(conn, invoice_id)
    saved = (await load_flow_data(conn, invoice_id)).get(SUMMARY_KEY)
    if not isinstance(saved, dict) or saved.get("posted"):
        return False
    rule_id, text, buttons = await summary_message(
        conn,
        invoice_id,
        saved,
        SummaryContext(flows=cfg.flows, extraction=cfg.extraction, timezone=cfg.owner.timezone),
        found_lines=found_lines,
    )
    await _queue_summary(conn, invoice_id, rule_id, text, buttons)
    await merge_flow_data(conn, invoice_id, {SUMMARY_KEY: {**saved, "posted": True}})
    return True


async def repost_summary(
    conn: AsyncConnection[Any],
    invoice_id: int,
    *,
    flows: Mapping[str, Flow],
    extraction: Extraction,
    timezone: str,
) -> bool:
    """Queue the summary again without touching its ``posted`` mark (R-K46).

    The invoice row is locked first, like :func:`post_summary`. Returns False when
    no summary inputs were saved.
    """
    await lock_invoice(conn, invoice_id)
    saved = (await load_flow_data(conn, invoice_id)).get(SUMMARY_KEY)
    if not isinstance(saved, dict):
        return False
    rule_id, text, buttons = await summary_message(
        conn,
        invoice_id,
        saved,
        SummaryContext(flows=flows, extraction=extraction, timezone=timezone),
    )
    await _queue_summary(conn, invoice_id, rule_id, text, buttons)
    return True


async def summary_message(
    conn: AsyncConnection[Any],
    invoice_id: int,
    saved: Mapping[str, Any],
    ctx: SummaryContext,
    *,
    found_lines: Sequence[str] = (),
) -> tuple[str, str, list[Button]]:
    """Return the summary's rule id, text and buttons for the saved inputs (D206, R-K46)."""
    invoice = await _invoice_head(conn, invoice_id)
    reading = await load_reading(conn, invoice_id)
    flow_id = await load_flow(conn, invoice_id)
    flow = None if flow_id is None else ctx.flows.get(flow_id)
    if reading is None or flow is None:
        raise RuntimeError(f"invoice {invoice_id} has no reading or routed flow")
    rule_id = str(saved["rule_id"])
    today = await owner_today(conn, ctx.timezone)
    review = review_fields(reading, ctx.extraction, today)
    buttons = summary_buttons(invoice_id, reading, review) if invoice.state in EDITABLE else []
    tail = _tail(found_lines, buttons)
    text = summary_text(
        reading,
        flow_line(flow, rule_id),
        today,
        ctx.extraction,
        (*saved["extra_lines"], *tail),
        official_pdf=await has_official_pdf(conn, invoice_id),
    )
    return rule_id, text, buttons


async def _invoice_head(conn: AsyncConnection[Any], invoice_id: int) -> InvoiceHead:
    """Return the invoice head, raising when it is missing (D206)."""
    invoice = await load_invoice_head(conn, invoice_id)
    if invoice is None:
        raise RuntimeError(f"invoice {invoice_id} has no reading or routed flow")
    return invoice


async def _queue_summary(
    conn: AsyncConnection[Any],
    invoice_id: int,
    rule_id: str,
    text: str,
    buttons: Sequence[Button],
) -> None:
    """Queue a built summary to the invoice's sender (D206, R-K46)."""
    invoice = await _invoice_head(conn, invoice_id)
    await queue_message(
        conn,
        Addressee(invoice.origin_channel, invoice.profile_id),
        invoice_id=invoice_id,
        rule_id=rule_id,
        text=text,
        buttons=buttons,
    )


def _tail(found_lines: Sequence[str], buttons: Sequence[Button]) -> tuple[str, ...]:
    """Return the lines that close the summary (D206)."""
    if not found_lines:
        return (moving_line(buttons),)
    return (*found_lines, SUMMARY_TAP_HINT) if buttons else tuple(found_lines)
