"""Intake: persist one inbound message, acknowledge it and queue its invoice.

This module owns the first pipeline step only (R-1.1, R-1.8, BR-S01). It never
commits: everything happens in the caller's transaction, so a later failure
leaves no message, invoice, job or outbox row.
The photo files a button press releases are deleted after that transaction (R-9.7).
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.channels.buttons import COMMAND_BUTTON_PREFIX, is_button_command
from invoicebot.config.models import MediaMaxBytes
from invoicebot.pipeline.actions import FieldAskSetup, PressResult, handle_press
from invoicebot.pipeline.bare_pdf import (
    BARE_PDF_KEY,
    RULE_AMBIGUOUS_UPLOAD,
    all_wait_for_files,
    ambiguous_upload_text,
    hand_pdf_to_fetching,
)
from invoicebot.pipeline.captcha_reply import answer as answer_captcha
from invoicebot.pipeline.captcha_reply import answer_hidden_late
from invoicebot.pipeline.commands import (
    CommandContext,
    PaymentFlow,
    Resetter,
    handle_command,
    parse_command,
)
from invoicebot.pipeline.edits import (
    RULE_NO_KEY_DOWNLOADS,
    answer_field,
    apply_edits,
    parse_edits,
)
from invoicebot.pipeline.fetch_key import RULE_BACK_PRESSURE as RULE_BACK_PRESSURE
from invoicebot.pipeline.fetch_key import (
    asked_key_pdf,
    correct_key,
    handle_key_press,
    is_key_button,
    key_invoice_fixing,
    start_key_fetch,
    take_key_upload,
)
from invoicebot.pipeline.field_ask import RULE_FIELD_ASK
from invoicebot.pipeline.gap_teach import answer as answer_gap_teach
from invoicebot.pipeline.gap_teach import handle_press as handle_gap_teach_press
from invoicebot.pipeline.gap_teach_button import is_press as is_gap_teach_press
from invoicebot.pipeline.handlers import MEGABYTE, RULE_MEDIA_REJECTED, refusal_text
from invoicebot.pipeline.link_learning import handle_press as handle_link_press
from invoicebot.pipeline.link_learning import is_link_press
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.overrides import apply_overrides, edit_target, parse_overrides
from invoicebot.pipeline.payments import PAYMENT_BUTTON_PREFIX, handle_payment_press
from invoicebot.pipeline.perunio_admin import handle_perunio_press, is_perunio_button
from invoicebot.pipeline.portal_offer import OFFER_BUTTON_PREFIX, RULE_WRITE_PORTAL, answer
from invoicebot.pipeline.portal_offer import handle_press as handle_offer_press
from invoicebot.pipeline.steps import ATTACH_STEP
from invoicebot.pipeline.steps import DOWNLOAD_STEP as DOWNLOAD_STEP
from invoicebot.pipeline.teach import (
    BUTTON_ID_PREFIX as TEACH_BUTTON_PREFIX,
)
from invoicebot.pipeline.teach import RULE_ASK_PORTAL, TeachSetup
from invoicebot.pipeline.teach import (
    handle_press as handle_teach_press,
)
from invoicebot.pipeline.unreadable import RULE_UNREADABLE
from invoicebot.pipeline.upload_choice import handle_upload_choice_press
from invoicebot.pipeline.upload_choice_buttons import (
    can_start_receipt,
    is_upload_choice_button,
    upload_choice_buttons,
)
from invoicebot.queue.jobs import enqueue
from invoicebot.queue.outbox import newest_id
from invoicebot.rules.messages_es import KEY_RUC_CHECK, KEY_RUC_LENGTH, MESSAGES, REJECTION_DESC
from invoicebot.states import CANCELLED, EDITABLE, EXTRACT_FAILED, PENDING_USER
from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import (
    count_invoices_due,
    create_invoice,
    editing_field,
    get_state_rule,
    get_waiting,
    set_state,
    touch_window,
)
from invoicebot.store.messages import (
    find_open_invoice_for_attachment,
    find_quoted_invoice,
    link_message_to_invoice,
    list_fetching_invoices,
    list_open_invoices,
    lock_retrying_keys,
    store_inbound,
)
from invoicebot.sunat.key_text import BadRuc, parse_key_text

logger = logging.getLogger(__name__)

#: The answer to an XML sent with no invoice to take it (D121, D232).
RULE_LONE_XML = "BR-E10"

#: BR-K02: the typed key's RUC is wrong (R-S8).
RULE_BAD_KEY_RUC = "BR-K02"
#: Rule that acknowledges a queued invoice (BR-S09).
RULE_ACK = "BR-S09"
#: Advisory-lock namespace that serialises one profile's intake (R-1.6, PT-2).
LOCK_PREFIX = "intake:"
#: Attachment kind that starts an invoice (R-1.1).
PHOTO_KIND = "photo"
#: Attachment kind that starts an invoice when nothing is open for it (D121).
PDF_KIND = "pdf"
#: Attachment kind that never starts an invoice (R-1.5).
XML_KIND = "xml"
#: Attachment kinds a sender may upload for a stuck invoice (R-1.5, D101).
UPLOAD_KINDS = ("pdf", "xml")

type IntakeStatus = Literal["duplicate", "queued", "back_pressure", "stored"]


@dataclass(frozen=True)
class IntakeResult:
    """What intake did with one inbound message."""

    status: IntakeStatus
    invoice_id: int | None
    #: A plain text stored with nothing done with it and nothing sent back.
    unread: bool = False


@dataclass(frozen=True)
class IntakeRoles:
    """The config-derived roles intake hands on: who is an admin and which flows are special.

    ``admins`` holds the profile ids a command may reach another profile's invoice for,
    ``payment_flow`` is the flow whose payments a command may record (R-7.12),
    ``laptop_flows`` names the flows whose mailer lists ``laptop_outlook`` (D109),
    ``review_flows`` those whose mailer is ``send: review`` (D194), and
    ``teach`` is the profiles and resolver a /portal or BR-F02 answer teaches with,
    None when ``gaps.teach_via_chat`` is off (R-11.4), and ``reprocess_min_interval_s``
    is the least time between two fetch rounds ``/reprocesar`` may start, 0 for no
    wait (D171). It has no default, as in ``CommandContext``, so roles built by hand
    cannot drop D171's brake; ``NO_ROLES`` (tests, callers without config) has none.
    ``field_ask`` is D215's field-picker setup, None for a caller without config, as ``NO_ROLES``.
    ``reset`` runs ``/reiniciar`` (D229), None where the bot has no reset wired (the console CLI).
    ``key_downloads`` is False when no document can be downloaded by its key (BR-K07, E-D660).
    ``fetch_progress_after_s`` is when [Sí] queues BR-F17's note, None for a caller without
    config (D206). ``owner_profile`` is the owner's profile, for presses only the owner may
    make (BR-S12); None for a caller without config. ``mirror_repo`` is the ops repo that
    keeps the learned links as files, None when GitHub is off (R-5.11).
    """

    reprocess_min_interval_s: int
    admins: frozenset[str] = frozenset()
    payment_flow: PaymentFlow | None = None
    laptop_flows: frozenset[str] = frozenset()
    review_flows: frozenset[str] = frozenset()
    teach: TeachSetup | None = None
    field_ask: FieldAskSetup | None = None
    reset: Resetter | None = None
    looping: Callable[[], list[str]] | None = None
    failing: Callable[[], list[str]] | None = None
    key_downloads: bool = True
    fetch_progress_after_s: int | None = None
    owner_profile: str | None = None
    mirror_repo: str | None = None


#: No admins, no payment flow, no laptop flows and no /reprocesar wait: what a caller without config passes.
NO_ROLES = IntakeRoles(reprocess_min_interval_s=0)


@dataclass(frozen=True)
class IntakeSettings:
    """The config-derived arguments intake needs for every inbound message (D165).

    ``max_queued_per_sender``, ``media_max_bytes`` and ``timezone`` are the
    per-message knobs the webhook and the console CLI share; ``roles`` carries
    the admins, payment flow, laptop flows and teaching setup
    (:class:`IntakeRoles`). ``roles`` has no default, so an entry point built from
    config cannot drop D171's brake.
    """

    max_queued_per_sender: int
    media_max_bytes: MediaMaxBytes
    timezone: str
    roles: IntakeRoles


async def handle_inbound(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    *,
    max_queued_per_sender: int,
    media_max_bytes: MediaMaxBytes,
    timezone: str,
    roles: IntakeRoles = NO_ROLES,
) -> IntakeResult:
    """Handle one inbound message inside the caller's transaction.

    A redelivered message is a ``duplicate`` (R-1.8). Every other message
    refreshes its channel window (R-1.10); a button press runs its action and is
    ``stored`` (R-3.5), except a command button (D189), a payment proposal press
    (R-7.12), a BR-S06 decision press (D118) or a BR-F14 portal offer press (D189),
    which are answered as stored without an invoice. A photo, and a PDF
    with no open invoice for the sender, becomes an invoice with its caption's overrides,
    a ``download_media`` job and a BR-S09 acknowledgement (R-1.1, D121), unless the
    sender already has ``max_queued_per_sender`` invoices with a job due now, in which case it is
    answered with BR-S01 and ``back_pressure`` (BR-S01). A pdf or xml with an open
    invoice is ``stored`` as an upload for it (R-1.5); an xml with no open invoice is
    refused with BR-E10, naming the photo and PDF size caps from
    ``media_max_bytes``, and creates nothing (D58, D121, D232). A document of an unsupported
    type gets BR-E07, and a photo quoting an unreadable invoice cancels it (spec 03 §4).
    A text-only message may also
    run a command (R-10.1), answer a BR-F15 or BR-F02 portal question (R-11.4, D191),
    apply its edits (D97) and store its overrides (D70). ``timezone`` is the owner's zone for the dates
    a command prints (S11.4), and ``roles`` carries the admins, the payment flow and
    the laptop flows (:class:`IntakeRoles`).
    """
    async with conn.transaction():
        await _lock_profile(conn, msg.profile_id)
        if not await store_inbound(conn, msg):
            return IntakeResult(status="duplicate", invoice_id=None)
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        if msg.button_id is not None:
            pressed = await _handle_press(conn, msg, msg.button_id, roles, timezone, max_queued_per_sender)
            if pressed is None:
                return IntakeResult(status="stored", invoice_id=None)
        else:
            return await _handle_non_press(conn, msg, roles, timezone, max_queued_per_sender, media_max_bytes)
    for path in pressed.photo_paths:
        await asyncio.to_thread(path.unlink, missing_ok=True)
    return IntakeResult(status="stored", invoice_id=pressed.invoice_id)


async def _handle_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    button_id: str,
    roles: IntakeRoles,
    timezone: str,
    max_queued_per_sender: int,
) -> PressResult | None:
    """Run one button press, or return None when a special prefix's press is already answered (D189).

    A command button, a payment proposal, a BR-S06 decision, a BR-S12 veto and a BR-F14
    portal offer change no invoice; every other button goes through :func:`handle_press`. Only a
    command in D190's allowlist runs; any other is logged and ignored.
    """
    if button_id.startswith(COMMAND_BUTTON_PREFIX):
        command = parse_command(button_id)
        if command is not None:
            name, arg = command
            if is_button_command(name, arg):
                await handle_command(conn, msg, name, arg, context=_command_context(roles, timezone))
            else:
                logger.info("ignored command button", extra={"profile_id": msg.profile_id})
        return None
    if await _handle_own_flow_press(conn, msg, button_id, roles, max_queued_per_sender):
        return None
    if button_id.startswith(TEACH_BUTTON_PREFIX) and roles.teach is not None:
        await handle_teach_press(conn, msg, roles.teach)
        return None
    if is_link_press(button_id):
        await handle_link_press(conn, msg, roles.owner_profile, roles.mirror_repo)
        return None
    if button_id.startswith(OFFER_BUTTON_PREFIX) and roles.teach is not None:
        await handle_offer_press(conn, msg, roles.teach)
        return None
    return await handle_press(
        conn, msg, roles.laptop_flows, roles.field_ask, answer_field, roles.fetch_progress_after_s
    )


async def _handle_own_flow_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    button_id: str,
    roles: IntakeRoles,
    max_queued_per_sender: int,
) -> bool:
    """Run a payment, Perunio, gap teach (D276), key flow or BR-D14 press; return False for any other."""
    if button_id.startswith(PAYMENT_BUTTON_PREFIX):
        await handle_payment_press(conn, msg)
    elif is_perunio_button(button_id):
        await handle_perunio_press(conn, msg, button_id, roles.admins)
    elif is_gap_teach_press(button_id) and roles.teach is not None:
        await handle_gap_teach_press(conn, msg, roles.teach)
    elif is_key_button(button_id):
        await handle_key_press(conn, msg, button_id)
    elif is_upload_choice_button(button_id):
        start_receipt = partial(_queue_or_back_pressure, max_queued_per_sender=max_queued_per_sender)
        await handle_upload_choice_press(conn, msg, button_id, start_receipt)
    else:
        return False
    return True


async def _handle_non_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    roles: IntakeRoles,
    timezone: str,
    max_queued_per_sender: int,
    media_max_bytes: MediaMaxBytes,
) -> IntakeResult:
    """Route a message with no button press: queue it, refuse it or store it (D121)."""
    if msg.refused_file:
        return await _refuse_unsupported(conn, msg, media_max_bytes)
    if any(attachment.kind == PHOTO_KIND for attachment in msg.attachments):
        return await _queue_or_back_pressure(conn, msg, max_queued_per_sender)
    quoted = await _quoted_fetching_receipt(conn, msg)
    if quoted is not None and await hand_pdf_to_fetching(conn, msg, quoted):
        return IntakeResult(status="stored", invoice_id=quoted)
    if await _upload_without_open_invoice(conn, msg):
        return await _start_receipt_or_refuse(conn, msg, max_queued_per_sender, media_max_bytes)
    if await _is_bare_pdf(conn, msg):
        return await _queue_or_back_pressure(conn, msg, max_queued_per_sender, bare_pdf=True)
    return await _store_with_overrides(conn, msg, roles, timezone, max_queued_per_sender)


async def _start_receipt_or_refuse(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    max_queued_per_sender: int,
    media_max_bytes: MediaMaxBytes,
) -> IntakeResult:
    """Start a receipt from a PDF with no open invoice, or refuse a lone XML (D121).

    A PDF flagged bare while a receipt still fetches has a place to go even when its key cannot be
    read (D271).
    """
    kinds = {attachment.kind for attachment in msg.attachments}
    if PDF_KIND not in kinds:
        return await _refuse_lone_xml(conn, msg, media_max_bytes)
    fetching = XML_KIND not in kinds and bool(await list_fetching_invoices(conn, msg.profile_id))
    if fetching and msg.reply_to_external_id is not None:
        # The quote wins (R-1.5): a PDF that names another receipt is no one's unplaced file.
        fetching = (
            await find_quoted_invoice(conn, msg.profile_id, (msg.channel, msg.reply_to_external_id)) is None
        )
    return await _queue_or_back_pressure(conn, msg, max_queued_per_sender, bare_pdf=fetching)


async def _lock_profile(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Serialise intake of one profile until the transaction ends (PT-2)."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))",
        (LOCK_PREFIX + profile_id,),
    )


async def _quoted_fetching_receipt(conn: AsyncConnection[Any], msg: InboundMessage) -> int | None:
    """Return the receipt still fetching whose notice a lone PDF quotes, else None (R-1.5, D271).

    The quote wins, as it does for a receipt in ``MANUAL_REQUIRED``: the sender said whose file it is.
    """
    kinds = {attachment.kind for attachment in msg.attachments}
    if kinds != {PDF_KIND} or msg.reply_to_external_id is None:
        return None
    fetching = [invoice_id for invoice_id, _, _ in await list_fetching_invoices(conn, msg.profile_id)]
    if not fetching:
        return None
    reply_to = (msg.channel, msg.reply_to_external_id)
    return await find_quoted_invoice(conn, msg.profile_id, reply_to, among=fetching)


async def _is_bare_pdf(conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
    """Return whether a PDF has open invoices but no quote or R-S12 claim to place it (D262).

    Such a PDF is read first: its key says which waiting receipt it belongs to, if any.
    """
    kinds = {attachment.kind for attachment in msg.attachments}
    # An XML keeps D102's matching (R-1.5), so a PDF sent with one is no bare PDF.
    if PDF_KIND not in kinds or XML_KIND in kinds:
        return False
    open_ids = [invoice_id for invoice_id, _, _ in await list_open_invoices(conn, msg.profile_id)]
    # shortcut: a key invoice (R-S12) is no receipt waiting for files; any of them keeps D102's matching.
    if not open_ids or not await all_wait_for_files(conn, open_ids):
        return False
    if msg.reply_to_external_id is not None:
        reply_to = (msg.channel, msg.reply_to_external_id)
        if await find_quoted_invoice(conn, msg.profile_id, reply_to, among=open_ids) is not None:
            return False
    return await asked_key_pdf(conn, msg.profile_id) is None


async def _queue_or_back_pressure(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    max_queued_per_sender: int,
    *,
    bare_pdf: bool = False,
) -> IntakeResult:
    """Create the invoice and its job, or send BR-S01 when the queue is full.

    The photo's caption overrides are stored in the new invoice's flow data (D70).
    A ``bare_pdf`` is flagged there so a later step can match it to a waiting receipt (D262).
    """
    invoices_due = await count_invoices_due(conn, msg.profile_id)
    if invoices_due >= max_queued_per_sender:
        text = MESSAGES[RULE_BACK_PRESSURE].format(n=invoices_due)
        await _add_outbox(conn, msg, RULE_BACK_PRESSURE, text)
        return IntakeResult(status="back_pressure", invoice_id=None)
    invoice_id = await create_invoice(conn, msg.profile_id, msg.channel)
    overrides = parse_overrides(msg.text)
    if overrides:
        await merge_flow_data(conn, invoice_id, {"overrides": overrides})
    if bare_pdf:
        await merge_flow_data(conn, invoice_id, {BARE_PDF_KEY: True})
    await link_message_to_invoice(conn, msg.channel, msg.external_id, invoice_id)
    await _close_replaced(conn, msg)
    await enqueue(conn, invoice_id, DOWNLOAD_STEP)
    await _add_outbox(conn, msg, RULE_ACK, MESSAGES[RULE_ACK].format(id=invoice_id))
    return IntakeResult(status="queued", invoice_id=invoice_id)


async def _close_replaced(conn: AsyncConnection[Any], msg: InboundMessage) -> None:
    """Cancel the unreadable invoice a new photo quotes, which this photo replaces (spec 03 §4).

    Only a quote says which invoice a photo retakes; a photo without one closes nothing.
    """
    if msg.reply_to_external_id is None or not any(a.kind == PHOTO_KIND for a in msg.attachments):
        return
    reply_to = (msg.channel, msg.reply_to_external_id)
    quoted = await find_quoted_invoice(conn, msg.profile_id, reply_to)
    if quoted is None:
        return
    state = await get_state_rule(conn, quoted)
    if state is None:
        return
    current = state[0]
    if current == PENDING_USER:
        waiting = await get_waiting(conn, quoted)
        if waiting is None or waiting[0] != EXTRACT_FAILED:
            return
    elif current != EXTRACT_FAILED:
        return
    # shortcut: spec 06 has no replaced-photo rule, so this records BR-E01, the usual failure.
    await set_state(conn, quoted, CANCELLED, rule_id=RULE_UNREADABLE, expected=current)


async def _upload_without_open_invoice(conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
    """Return whether a pdf/xml has no open invoice to attach to (D121).

    With no open invoice there is no quote that could resolve to one, so the
    PDF starts a new invoice and the XML is refused. With an open invoice the
    upload stays an upload for it (R-1.5). The key invoices with a queued retry
    are locked first, so their fetch cannot file a PDF while this one is matched (R-S12).
    """
    if not any(attachment.kind in UPLOAD_KINDS for attachment in msg.attachments):
        return False
    await lock_retrying_keys(conn, msg.profile_id)
    return not await list_open_invoices(conn, msg.profile_id)


async def _refuse_lone_xml(
    conn: AsyncConnection[Any], msg: InboundMessage, media_max_bytes: MediaMaxBytes
) -> IntakeResult:
    """Answer BR-E10 for an XML sent on its own and create nothing (D58, D121, D232).

    The text quotes the photo and PDF size caps from ``media_max_bytes``.
    """
    text = MESSAGES[RULE_LONE_XML].format(
        image_mb=media_max_bytes.image // MEGABYTE,
        pdf_mb=media_max_bytes.pdf // MEGABYTE,
    )
    await _add_outbox(conn, msg, RULE_LONE_XML, text)
    return IntakeResult(status="stored", invoice_id=None)


async def _refuse_unsupported(
    conn: AsyncConnection[Any], msg: InboundMessage, media_max_bytes: MediaMaxBytes
) -> IntakeResult:
    """Answer BR-E07 for a file of a type the bot does not keep and create nothing.

    The file is not processed, so its caption's commands, edits and overrides are not either.
    """
    text = refusal_text(REJECTION_DESC["unsupported_type"], media_max_bytes)
    await _add_outbox(conn, msg, RULE_MEDIA_REJECTED, text)
    return IntakeResult(status="stored", invoice_id=None)


def _command_context(roles: IntakeRoles, timezone: str) -> CommandContext:
    """Build the context a command runs with, shared by a typed command and a command button (D189)."""
    return CommandContext(
        admins=roles.admins,
        timezone=timezone,
        payment_flow=roles.payment_flow,
        teach=roles.teach,
        review_flows=roles.review_flows,
        reprocess_min_interval_s=roles.reprocess_min_interval_s,
        reset=roles.reset,
        looping=roles.looping,
        failing=roles.failing,
        perunio_runs=roles.key_downloads,
        field_ask=roles.field_ask,
    )


async def _store_with_overrides(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    roles: IntakeRoles,
    timezone: str,
    max_queued_per_sender: int,
) -> IntakeResult:
    """Store a non-photo text, running its command or applying its edits and overrides.

    A text starting with ``/`` is a command and is answered before anything else
    (R-10.1). A text that answers the sender's newest BR-F15 or BR-F02 question is taken
    by the portal answer, and one answering a captcha ask by the captcha answer, unless it is an edit (R-11.4,
    D191, D192, D209): it holds
    ``campo=valor`` fields, a known field whose value was rejected, or a
    ``motivo``/``descripcion`` override (D70, D90, D97). An unknown key (an error with no field) is not an
    edit and still reaches the portal answer. Each edit and override is applied
    independently to the invoice it targets, and the result names the invoice the edits
    first touched. A pdf/xml upload is linked to the stuck invoice it belongs to
    (R-1.5); another attachment kind, or a text with neither, changes nothing. A text that is
    wholly a document key, with no edit or override in it, starts a fetch by key, after the
    answers above and before the edits (R-S8, R-S9, E-D019).
    """
    if msg.attachments:
        return IntakeResult(status="stored", invoice_id=await _link_upload(conn, msg))
    command = parse_command(msg.text)
    if command is not None:
        await handle_command(conn, msg, command[0], command[1], context=_command_context(roles, timezone))
        return IntakeResult(status="stored", invoice_id=None)
    edits = parse_edits(msg.text)
    overrides = parse_overrides(msg.text)
    is_edit = bool(edits.fields or overrides) or any(error.field is not None for error in edits.errors)
    answered = await _answer_open_question(conn, msg, roles, is_edit=is_edit)
    if answered is not None:
        return answered
    if not (edits.fields or edits.errors or overrides):
        keyed = await _answer_key_text(conn, msg, roles, max_queued_per_sender, timezone)
        if keyed is not None:
            return keyed
        late = await answer_hidden_late(conn, msg.profile_id, msg)
        return IntakeResult(status="stored", invoice_id=None, unread=not late)
    invoice_id = None
    if edits.fields or edits.errors:
        invoice_id = await apply_edits(conn, msg, edits, timezone=timezone, key_downloads=roles.key_downloads)
    if overrides:
        invoice_id = await apply_overrides(conn, msg, overrides) or invoice_id
    return IntakeResult(status="stored", invoice_id=invoice_id)


async def _answer_open_question(
    conn: AsyncConnection[Any], msg: InboundMessage, roles: IntakeRoles, *, is_edit: bool
) -> IntakeResult | None:
    """Let a pending captcha ask, a pinned field or a teach question take the text, else return None."""
    if not is_edit and await answer_captcha(conn, msg.profile_id, msg):
        return IntakeResult(status="stored", invoice_id=None)
    pinned = await _answer_pinned_field(conn, msg)
    if pinned is not None:
        return IntakeResult(status="stored", invoice_id=pinned)
    if roles.teach is not None and not is_edit and await answer_gap_teach(conn, roles.teach, msg):
        return IntakeResult(status="stored", invoice_id=None)
    if roles.teach is not None and not is_edit and await answer(conn, roles.teach, msg):
        return IntakeResult(status="stored", invoice_id=None)
    return None


async def _answer_key_text(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    roles: IntakeRoles,
    max_queued_per_sender: int,
    timezone: str,
) -> IntakeResult | None:
    """Answer a text that is a document key: BR-K02 for a bad RUC, else start the fetch (R-S8, R-S9).

    Where nothing can be downloaded by key the answer is BR-K07 and nothing changes (E-D660).

    Returns None when the text is not wholly a key, so it is handled as before (E-D019).
    """
    key = parse_key_text(msg.text)
    if key is None:
        return None
    if isinstance(key, BadRuc):
        reason = KEY_RUC_CHECK if key.check_digit else KEY_RUC_LENGTH.format(n=key.digits)
        await _add_outbox(conn, msg, RULE_BAD_KEY_RUC, MESSAGES[RULE_BAD_KEY_RUC].format(reason=reason))
        return IntakeResult(status="stored", invoice_id=None)
    if not roles.key_downloads:
        await _add_outbox(conn, msg, RULE_NO_KEY_DOWNLOADS, MESSAGES[RULE_NO_KEY_DOWNLOADS])
        return IntakeResult(status="stored", invoice_id=None)
    fixing = await key_invoice_fixing(conn, msg.profile_id)
    if fixing is not None:
        await correct_key(conn, msg, fixing, key, timezone)
        return IntakeResult(status="stored", invoice_id=fixing)
    started = await start_key_fetch(conn, msg, key, max_queued_per_sender, timezone)
    return IntakeResult(status=started.status, invoice_id=started.invoice_id)


async def _answer_pinned_field(conn: AsyncConnection[Any], msg: InboundMessage) -> int | None:
    """Take a bare text as the answer to the field BR-E09 pinned and return its invoice (D215).

    A text with ``=`` is an edit, and a target with no pinned field leaves the text to the
    portal answer: both return None. So does a stale pin: an invoice that left ``EDITABLE``, or
    one whose BR-E09 is older than the sender's newest BR-F02 or BR-F15 question, which that
    question's answer takes instead.
    """
    if "=" in msg.text:
        return None
    invoice_id = await edit_target(conn, msg)
    if invoice_id is None:
        return None
    field = await editing_field(conn, invoice_id)
    if field is None:
        return None
    current = await get_state_rule(conn, invoice_id)
    if current is None or current[0] not in EDITABLE:
        return None
    if not await _field_ask_is_newest(conn, msg.profile_id, invoice_id):
        return None
    await answer_field(conn, msg, invoice_id, field, msg.text)
    return invoice_id


async def _field_ask_is_newest(conn: AsyncConnection[Any], profile_id: str, invoice_id: int) -> bool:
    """Return whether the invoice's BR-E09 is newer than the sender's newest BR-F02 or BR-F15 (D215).

    With no such portal question the pin is current, as is one asked since it.
    """
    portal = await newest_id(conn, profile_id, (RULE_ASK_PORTAL, RULE_WRITE_PORTAL))
    if portal is None:
        return True
    asked = await newest_id(conn, profile_id, (RULE_FIELD_ASK,), invoice_id=invoice_id)
    return asked is not None and asked > portal


async def _link_upload(conn: AsyncConnection[Any], msg: InboundMessage) -> int | None:
    """Link a pdf/xml upload to the stuck invoice it belongs to (R-1.5, S7.5, D102).

    The invoice is the one the message quotes, else the profile's only open
    one, else the key invoice the bot last asked a PDF for (R-S12). With several
    open invoices and none of these nothing is linked:
    BR-D14 lists them and asks the sender to reply to the right photo. The
    link, the reply and the ``attach_upload`` job join the caller's
    transaction; no invoice (or another attachment kind) links nothing.
    """
    if not any(attachment.kind in UPLOAD_KINDS for attachment in msg.attachments):
        return None
    reply_to = None if msg.reply_to_external_id is None else (msg.channel, msg.reply_to_external_id)
    invoice_id = await find_open_invoice_for_attachment(conn, msg.profile_id, reply_to)
    if invoice_id is None:
        invoice_id = await asked_key_pdf(conn, msg.profile_id)
    if invoice_id is None:
        await _ask_which_invoice(conn, msg)
        return None
    if await take_key_upload(conn, msg, invoice_id):
        return invoice_id
    await link_message_to_invoice(conn, msg.channel, msg.external_id, invoice_id)
    await enqueue(conn, invoice_id, ATTACH_STEP)
    return invoice_id


async def _ask_which_invoice(conn: AsyncConnection[Any], msg: InboundMessage) -> None:
    """Queue BR-D14 when the sender has more than one open invoice to choose from (D102)."""
    open_invoices = await list_open_invoices(conn, msg.profile_id)
    text = ambiguous_upload_text(open_invoices)
    if text is None:
        return
    buttons = upload_choice_buttons(open_invoices, can_start_new=can_start_receipt(msg.attachments))
    await queue_message(
        conn, Addressee(msg.channel, msg.profile_id), text, rule_id=RULE_AMBIGUOUS_UPLOAD, buttons=buttons
    )


async def _add_outbox(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    rule_id: str,
    text: str,
) -> None:
    """Queue one reply to the message's sender in the caller's transaction."""
    await queue_message(conn, Addressee(msg.channel, msg.profile_id), text, rule_id=rule_id)
