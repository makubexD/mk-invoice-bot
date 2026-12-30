"""Place a PDF that no quote placed among the sender's open invoices (D262, R-1.5).

Intake queues such a PDF as a new invoice flagged ``bare_pdf``. Once it is read, its key
says where it belongs: a waiting receipt with that key takes it as its file
(:func:`fold_into_holder`), another key is an ordinary new receipt, and a PDF whose key cannot be
read keeps D102's matching (:func:`settle_unreadable`).
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.config.models import Config
from invoicebot.pipeline.flow_docs import holds_digital_pdf
from invoicebot.pipeline.key_data import awaiting_key
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import ATTACH_STEP
from invoicebot.pipeline.upload_choice_buttons import invoice_label, upload_choice_buttons
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.states import CANCELLED, FETCHING_DOCS, MANUAL_REQUIRED, WAITING_CAPTCHA
from invoicebot.store.flow_b import FOLDED_PDF_KEY, merge_flow_data
from invoicebot.store.invoices import get_file_path, load_flow, lock_invoice, set_state
from invoicebot.store.messages import link_message_to_invoice, list_fetching_invoices, list_open_invoices

logger = logging.getLogger(__name__)

#: Rule that asks which open invoice an ambiguous upload belongs to (BR-D14).
RULE_AMBIGUOUS_UPLOAD: Final = "BR-D14"
#: Rule recorded on the copy cancelled because a waiting receipt took its PDF (BR-E04, D262).
RULE_DUPLICATE: Final = "BR-E04"
#: Flow-data flag of an invoice started by a PDF that no quote placed among open invoices (D262).
BARE_PDF_KEY: Final = "bare_pdf"
#: Most invoices BR-D14 lists before ending the list with ``, …`` (BR-D14, D140).
BR_D14_MAX_ITEMS: Final = 10

_FLAG_SQL: Final = "SELECT coalesce((flow_data_json->>%s)::boolean, false) FROM invoices WHERE id = %s"


def ambiguous_upload_text(
    open_invoices: list[tuple[int, str | None, str | None]], *, ask_alone: bool = False
) -> str | None:
    """Return BR-D14's text for more than one open invoice, or ``None`` for one or none (D102).

    The list is newest first (highest id) and shows at most ``BR_D14_MAX_ITEMS``
    invoices, then ``, …`` when there are more (BR-D14, D140). With ``ask_alone`` one invoice is
    asked about too: a receipt that fetches is never given a file unasked (D270).
    """
    if len(open_invoices) <= (0 if ask_alone else 1):
        return None
    newest_first = sorted(open_invoices, key=lambda invoice: invoice[0], reverse=True)
    invoices = ", ".join(invoice_label(*invoice) for invoice in newest_first[:BR_D14_MAX_ITEMS])
    if len(newest_first) > BR_D14_MAX_ITEMS:
        invoices += ", …"
    key = RULE_AMBIGUOUS_UPLOAD if len(newest_first) > 1 else RULE_AMBIGUOUS_UPLOAD + "_one"
    return MESSAGES[key].format(invoices=invoices)


async def is_bare_pdf(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the invoice was started by a PDF that no quote placed (D262)."""
    cur = await conn.execute(_FLAG_SQL, (BARE_PDF_KEY, invoice_id))
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def holder_waits_for_files(conn: AsyncConnection[Any], holder_id: int) -> bool:
    """Return whether the invoice holding a key is a ``MANUAL_REQUIRED`` one (R-1.5)."""
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (holder_id,))
    row = await cur.fetchone()
    return row is not None and row[0] == MANUAL_REQUIRED


async def all_wait_for_files(conn: AsyncConnection[Any], invoice_ids: list[int]) -> bool:
    """Return whether every invoice is a read receipt in ``MANUAL_REQUIRED``, not a key invoice (D262)."""
    for invoice_id in invoice_ids:
        cur = await conn.execute(
            "SELECT state = %s AND fields_json IS NOT NULL FROM invoices WHERE id = %s",
            (MANUAL_REQUIRED, invoice_id),
        )
        row = await cur.fetchone()
        if row is None or not row[0] or await awaiting_key(conn, invoice_id):
            return False
    return True


def pdf_flow_ids(cfg: Config) -> frozenset[str]:
    """Return the names of the flows whose ``manual_uploads`` lists ``pdf`` (R-1.5, D262)."""
    return frozenset(name for name, flow in cfg.flows.items() if "pdf" in flow.manual_uploads)


async def holder_can_take_pdf(
    conn: AsyncConnection[Any], holder_id: int, profile_id: str, pdf_flows: Collection[str]
) -> bool:
    """Lock the holder and return whether it is the profile's receipt still waiting for a PDF (D262).

    ``pdf_flows`` are the flows whose ``manual_uploads`` lists ``pdf``. A holder that moved on,
    belongs to another profile (a defensive check), or has a flow that takes no PDF (or none
    yet) is no place for the file.
    """
    await lock_invoice(conn, holder_id)
    cur = await conn.execute("SELECT profile_id FROM invoices WHERE id = %s", (holder_id,))
    row = await cur.fetchone()
    if row is None or row[0] != profile_id:
        return False
    if not await all_wait_for_files(conn, [holder_id]):
        return False
    return await load_flow(conn, holder_id) in pdf_flows


#: States of a receipt that waits for its documents while the bot still fetches them (D269).
FETCHING_STATES: Final = (FETCHING_DOCS, WAITING_CAPTCHA)


async def holder_fetches_for_pdf(
    conn: AsyncConnection[Any], holder_id: int, profile_id: str, pdf_flows: Collection[str]
) -> bool:
    """Lock the holder and return whether it is the profile's read receipt still fetching its PDF (D269).

    ``FETCHING_DOCS`` and ``WAITING_CAPTCHA`` count, and ``MANUAL_REQUIRED`` too, since the receipt may
    have moved there while the PDF was read; a key invoice (R-S12) does not, nor does a flow whose
    ``manual_uploads`` lacks ``pdf``, nor a receipt that already holds a digital PDF (a resend is BR-E04).
    """
    await lock_invoice(conn, holder_id)
    cur = await conn.execute(
        "SELECT profile_id, state = ANY(%s) AND fields_json IS NOT NULL FROM invoices WHERE id = %s",
        ([*FETCHING_STATES, MANUAL_REQUIRED], holder_id),
    )
    row = await cur.fetchone()
    if row is None or row[0] != profile_id or not row[1] or await awaiting_key(conn, holder_id):
        return False
    if await holds_digital_pdf(conn, holder_id):
        return False
    return await load_flow(conn, holder_id) in pdf_flows


async def _stored_pdf_ref(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    """Return the media ref the invoice's stored PDF came with, or None (D269)."""
    cur = await conn.execute(
        "SELECT remote_ref FROM files WHERE invoice_id = %s AND kind = 'pdf' ORDER BY id DESC LIMIT 1",
        (invoice_id,),
    )
    row = await cur.fetchone()
    return None if row is None else row[0]


async def is_lone_digital_pdf(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Whether a text-layer PDF started the invoice, with no XML or photo and a known media ref (D269).

    The ref is what ``attach_upload`` takes on a receipt still fetching, so a PDF without one is no
    candidate: it stays a duplicate rather than being lost.
    """
    if not await holds_digital_pdf(conn, invoice_id) or await _stored_pdf_ref(conn, invoice_id) is None:
        return False
    return (
        await get_file_path(conn, invoice_id, "xml") is None
        and await get_file_path(conn, invoice_id, "photo") is None
    )


async def take_digital_pdf(
    conn: AsyncConnection[Any], invoice_id: int, holder_id: int, *, expected: str
) -> None:
    """Give a fetching holder the digital PDF message of ``invoice_id`` (D269).

    As :func:`fold_into_holder`, and the PDF's media ref is noted on the holder: ``attach_upload`` takes
    only that upload on a receipt that is not ``MANUAL_REQUIRED``, and marks the receipt as holding the
    sender's digital PDF once it is stored, so its next look asks only for what is still missing.
    The caller has checked :func:`is_lone_digital_pdf`.
    """
    ref = await _stored_pdf_ref(conn, invoice_id)
    await fold_into_holder(conn, invoice_id, holder_id, expected=expected)
    await merge_flow_data(conn, holder_id, {FOLDED_PDF_KEY: ref})


async def hand_pdf_to_fetching(conn: AsyncConnection[Any], msg: InboundMessage, holder_id: int) -> bool:
    """Give a fetching receipt the PDF of ``msg``, which the sender named or chose as its file (D270).

    The message's first PDF becomes the holder's folded ref, so ``attach_upload`` stores it, marks the
    receipt as holding the sender's PDF and delivers it when nothing else is missing, as after the
    button "📎 Te envío el PDF" (a scan the sender calls the receipt's file ends the search too).
    Returns False, changing nothing, when the message has no PDF, or when the receipt moved on while the
    caller chose it or already holds the sender's digital PDF (a second one would replace it).
    The caller owns the transaction.
    """
    ref = next((item.media_ref for item in msg.attachments if item.kind == "pdf"), None)
    if ref is None:
        return False
    await lock_invoice(conn, holder_id)
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (holder_id,))
    row = await cur.fetchone()
    if row is None or row[0] not in FETCHING_STATES or await holds_digital_pdf(conn, holder_id):
        return False
    # shortcut: the flow's ``manual_uploads`` is not checked here (intake has no config);
    # attach_upload skips a PDF the flow forbids.
    await merge_flow_data(conn, holder_id, {FOLDED_PDF_KEY: ref})
    await link_message_to_invoice(conn, msg.channel, msg.external_id, holder_id)
    await enqueue(conn, holder_id, ATTACH_STEP)
    return True


async def fold_into_holder(
    conn: AsyncConnection[Any], invoice_id: int, holder_id: int, *, expected: str
) -> None:
    """Give the holder the PDF message of ``invoice_id`` and cancel it without a message (D262).

    The copy is cancelled first, only while still in ``expected`` (D95), so an invoice the
    sender cancelled meanwhile keeps its state and moves nothing. The holder's
    ``attach_upload`` job then downloads and checks the file as any upload. The caller owns
    the transaction and has checked :func:`holder_can_take_pdf`.
    """
    await set_state(conn, invoice_id, CANCELLED, rule_id=RULE_DUPLICATE, expected=expected)
    logger.info(
        "bare PDF folded into waiting receipt", extra={"invoice_id": invoice_id, "holder_id": holder_id}
    )
    await conn.execute("UPDATE messages SET invoice_id = %s WHERE invoice_id = %s", (holder_id, invoice_id))
    await enqueue(conn, holder_id, ATTACH_STEP)


async def settle_unreadable(
    conn: AsyncConnection[Any],
    invoice_id: int,
    profile_id: str,
    addressee: Addressee,
    pdf_flows: Collection[str],
    *,
    expected: str,
) -> bool:
    """Keep D102's matching for a bare PDF whose key cannot be read (D262, D270).

    The profile's only other open invoice takes the PDF. A receipt that still fetches asked the sender for
    nothing, so it is never given the file unasked: with one, or with several candidates, BR-D14 asks the
    sender (buttons of D263) and the PDF's own invoice is cancelled. Returns whether it was settled; with
    no other open invoice, or one that cannot take a PDF, the normal failure answer stands.
    The caller owns the transaction.
    """
    await lock_invoice(conn, invoice_id)
    others = [item for item in await list_open_invoices(conn, profile_id) if item[0] != invoice_id]
    fetching = [
        item
        for item in await list_fetching_invoices(conn, profile_id)
        if await holder_fetches_for_pdf(conn, item[0], profile_id, pdf_flows)
    ]
    others = [*others, *(item for item in fetching if item[0] not in {other[0] for other in others})]
    if len(others) == 1 and not fetching:
        holder_id = others[0][0]
        if not await holder_can_take_pdf(conn, holder_id, profile_id, pdf_flows):
            return False
        await fold_into_holder(conn, invoice_id, holder_id, expected=expected)
        return True
    text = ambiguous_upload_text(others, ask_alone=bool(fetching))
    if text is None:
        return False
    await set_state(conn, invoice_id, CANCELLED, rule_id=RULE_AMBIGUOUS_UPLOAD, expected=expected)
    await queue_message(
        conn,
        addressee,
        text,
        rule_id=RULE_AMBIGUOUS_UPLOAD,
        buttons=upload_choice_buttons(others, can_start_new=True),
    )
    return True
