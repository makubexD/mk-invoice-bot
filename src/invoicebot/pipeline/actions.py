"""Button actions: apply one press to its invoice inside the caller's transaction.

A button id names the invoice and the action (R-3.5). :func:`handle_press` checks the
press against :data:`VALID_STATES` and runs the handler in :data:`ACTIONS`; adding an
action is a new entry in both mappings, not a new branch; an action that needs the
field-ask setup is bound to it in :func:`handle_press` instead (D215). ``replies.resolve_reply``
answers a stale or foreign press with BR-S02 (BR-S02).

A routing question's answer is stored in the invoice's flow data under ``answers``; the
action puts the invoice back in ``ROUTING`` and enqueues the route step, which validates
the answer again on its next run (D92). [Continuar] answers BR-D06's cap question,
[Confirmar] accepts the routed summary before validation (D126), [Cancelar] cancels the
invoice from any cancellable state (R-3.4), [Sí] accepts a
BR-V02/BR-V06 comprobante and fetches its documents (D125), and [Ya lo envié] closes a
prepared batch as sent (R-7.8, BR-D08). A press that answers the question a
``PENDING_USER`` invoice was parked on resumes the waiting state before its action runs:
:data:`ASKED_RULES` names the rule each action answers for ``resolve_reply`` to check (D94).

Everything here happens in the caller's transaction. The photo files [Ya lo envié]
releases are returned, not deleted: the caller removes them after committing (R-9.7).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, cast

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, ButtonPress, InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.config.models import Extraction, Flow
from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading
from invoicebot.extract.validate import RULE_BAD_DATE, buyer_number_fits
from invoicebot.pipeline.docs_help import send_pdf, teach_portal, wait_mail
from invoicebot.pipeline.done import RULE_DONE, done_links, done_text
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.field_ask import (
    ASK_ACTION,
    ASKABLE_FIELDS,
    EDIT_ACTION,
    FIELD_CHOICES_KEY,
    FIELD_MENU_KEY,
    RULE_FIELD_ASK,
    SUMMARY_ACTION,
    VALUE_ACTION,
    field_prompt,
    likely_values,
    picker,
)
from invoicebot.pipeline.flow_docs import FlowResolver, as_configured, without_held_pdf
from invoicebot.pipeline.orphan_row import queue_row_check
from invoicebot.pipeline.outgoing import (
    RULE_STALE_BUTTON,
    Addressee,
    outbound,
    queue_message,
    queue_outbound,
    queue_stale,
)
from invoicebot.pipeline.questions import (
    BRAND_ACTION,
    CANCEL_ACTION,
    CAP_ASKED_KEY,
    CAP_TOTAL_KEY,
    CHANGE_ACTION,
    CONFIRM_ACTION,
    CONTINUE_ACTION,
    DOCS_ACTION,
    FIX_BUYER_ACTION,
    INVALID_OK_ACTION,
    LATER_ACTION,
    PICK_ACTION,
    RULE_BRAND,
    RULE_BUYER,
    RULE_CAP,
    RULE_CONFIRM,
    RULE_MISSING_DOCS,
    RULE_OTHER_COMPANY,
    RULE_TIPO,
    RULE_XML_BUYER,
    SEND_PDF_ACTION,
    STATUS_ACTION,
    TEACH_PORTAL_ACTION,
    WAIT_MAIL_ACTION,
    XML_BUYER_KEY,
    XML_OK_ACTION,
    YES_ACTION,
    Action,
    next_menu,
    unreadable_buttons,
)
from invoicebot.pipeline.replies import ask_press_is_live, choice_at, resolve_reply
from invoicebot.pipeline.review import REVIEWED_KEY
from invoicebot.pipeline.status import status_text
from invoicebot.pipeline.steps import (
    DELIVER_STEP,
    FETCH_PROGRESS_STEP,
    FETCH_STEP,
    FOLDER_STATUS_STEP,
    RESEND_EML_STEP,
    RESEND_LAPTOP_STEP,
    SEND_DOCUMENTS_STEP,
)
from invoicebot.pipeline.summary import review_fields
from invoicebot.pipeline.summary_post import SUMMARY_KEY, release_summary_inputs, repost_summary
from invoicebot.pipeline.unreadable import RULE_UNREADABLE, unreadable_text
from invoicebot.queue.jobs import db_now_plus, enqueue
from invoicebot.queue.outbox import last_rule
from invoicebot.routing.router import RULE_ASK
from invoicebot.rules.messages_es import (
    BUTTON_ARRIVED,
    BUTTON_SELF_SEND,
    BUTTON_SEND,
    BUTTON_VIA_LAPTOP,
    CANCELLED_BY_USER,
    MESSAGES,
    docs_desc,
)
from invoicebot.states import (
    ALL_STATES,
    BATCHED,
    CANCELLABLE,
    CANCELLED,
    CONFIRM_INVALID,
    CONFIRMING,
    DELIVERING,
    DONE,
    EDITABLE,
    EXTRACT_FAILED,
    FETCHING_DOCS,
    MANUAL_REQUIRED,
    PENDING_USER,
    ROUTING,
    TERMINAL,
)
from invoicebot.store.clock import owner_today
from invoicebot.store.flow_b import (
    BOUNCED_BATCH_STATE,
    PREPARED_BATCH_STATE,
    REVIEW_BATCH_STATE,
    SENT_BATCH_STATE,
    get_batch_state,
    load_flow_data,
    merge_flow_data,
    open_batch,
    set_batch_state,
    take_photo_paths,
)
from invoicebot.store.invoices import (
    clear_editing,
    editing_field,
    get_state_rule,
    load_flow,
    load_invoice_head,
    load_reading,
    mark_editing,
    missing_docs,
    save_reading,
    set_state,
    start_fetch_round,
)
from invoicebot.store.resends import drop_resend
from invoicebot.sunat.verdict import RULE_ANNULLED, RULE_NOT_AUTHORIZED

#: The button action only this module applies; questions own the ones they show (R-3.5).
SENT_ACTION = "sent"
#: BR-D13's [No llegó] action (R-7.8).
NOT_ARRIVED_ACTION = "not_arrived"
#: BR-D11's [Ya llegó] action (R-7.8).
ARRIVED_ACTION = "arrived"
#: BR-D19's [Enviar] action: send the reviewed mail (D194).
SEND_ACTION = "send"
#: BR-D19's [Cancelar] action: hold the mail and keep the invoice filed (D194).
HOLD_ACTION = "hold"
#: BR-D11's two resend choices (R-7.14, R-7.8, D109).
VIA_LAPTOP_ACTION = "via_laptop"
SELF_SEND_ACTION = "self_send"

RULE_SENT = "BR-D08"
#: BR-D11: the mail's delivery is not confirmed, so the sender is asked (spec 06).
RULE_NOT_CONFIRMED = "BR-D11"
#: BR-D20: [Cancelar] held the reviewed mail (D194).
RULE_HELD = "BR-D20"
#: BR-D21: [Enviar] sends the reviewed mail (D194).
RULE_SENDING = "BR-D21"

#: R-K46: "Después" leaves the question open for later; its text's message key.
RULE_LATER = "BR-S11"

#: The invoice states each action applies to; another state gets BR-S02 (R-3.5, BR-S02).
VALID_STATES: Mapping[str, frozenset[str]] = {
    PICK_ACTION: frozenset({CONFIRMING}),
    YES_ACTION: frozenset({CONFIRMING}),
    CHANGE_ACTION: frozenset({CONFIRMING}),
    FIX_BUYER_ACTION: frozenset({CONFIRMING}),
    BRAND_ACTION: frozenset({CONFIRMING}),
    CONTINUE_ACTION: frozenset({CONFIRMING}),
    CONFIRM_ACTION: frozenset({CONFIRMING}),
    XML_OK_ACTION: frozenset({CONFIRMING}),
    CANCEL_ACTION: CANCELLABLE,
    # A parked invoice resumes to the state it waited in instead of answering here (D94).
    EDIT_ACTION: EDITABLE - frozenset({PENDING_USER}),
    ASK_ACTION: EDITABLE - frozenset({PENDING_USER}),
    SUMMARY_ACTION: EDITABLE - frozenset({PENDING_USER}),
    # A value press answers the pinned field and unparks through apply_fields,
    # as a typed answer does (D94, D220).
    VALUE_ACTION: EDITABLE,
    INVALID_OK_ACTION: frozenset({CONFIRM_INVALID}),
    # A bounced mail leaves the invoice DONE with a bounced batch (D207).
    SENT_ACTION: frozenset({BATCHED, DONE}),
    NOT_ARRIVED_ACTION: frozenset({DONE, BATCHED}),
    ARRIVED_ACTION: frozenset({DONE, BATCHED}),
    VIA_LAPTOP_ACTION: frozenset({DONE, BATCHED}),
    SELF_SEND_ACTION: frozenset({DONE, BATCHED}),
    SEND_ACTION: frozenset({BATCHED}),
    HOLD_ACTION: frozenset({BATCHED}),
    # BR-F13's three buttons answer only while the first wait is still looking (D189).
    SEND_PDF_ACTION: frozenset({FETCHING_DOCS}),
    WAIT_MAIL_ACTION: frozenset({FETCHING_DOCS}),
    TEACH_PORTAL_ACTION: frozenset({FETCHING_DOCS}),
    # [Ver #{id}] asks for the invoice's status, so every state answers it (D188).
    STATUS_ACTION: ALL_STATES,
    # [Después] leaves a live question open; on a finished invoice it is stale (R-K46, BR-S02).
    LATER_ACTION: ALL_STATES - TERMINAL,
    # [📎 Ver documentos] sits on a final message, so only a finished invoice answers it (D206).
    DOCS_ACTION: TERMINAL,
}

#: The rules each question action answers; a parked invoice resumes only for its own (D94).
ASKED_RULES: Mapping[str, frozenset[str]] = {
    PICK_ACTION: frozenset({RULE_ASK}),
    YES_ACTION: frozenset({RULE_BUYER, RULE_TIPO}),
    CHANGE_ACTION: frozenset({RULE_BUYER, RULE_TIPO}),
    FIX_BUYER_ACTION: frozenset({RULE_OTHER_COMPANY}),
    BRAND_ACTION: frozenset({RULE_BRAND}),
    CONTINUE_ACTION: frozenset({RULE_CAP}),
    XML_OK_ACTION: frozenset({RULE_XML_BUYER}),
    CONFIRM_ACTION: frozenset({RULE_BAD_DATE, RULE_CONFIRM}),
    # The questions whose message carries an [Editar] button: BR-E01's (D188), the
    # BR-E03 date check's and the confirmation's (D126).
    EDIT_ACTION: frozenset({RULE_UNREADABLE, RULE_BAD_DATE, RULE_CONFIRM}),
    INVALID_OK_ACTION: frozenset({RULE_ANNULLED, RULE_NOT_AUTHORIZED}),
}


#: Stores a typed or pressed value for a pinned field: ``(conn, msg, invoice_id, field, text)`` (D215).
FieldAnswerer = Callable[[AsyncConnection[Any], InboundMessage, int, str, str], Awaitable[None]]


@dataclass(frozen=True)
class PressResult:
    """What one button press did: its invoice and the photo files to delete after commit."""

    invoice_id: int | None
    photo_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class FieldAskSetup:
    """What D215's field picker needs beyond the invoice: the owner's own RUCs, the supported
    tipos, the flows (for the summary), the extraction settings (review threshold) and the
    owner's timezone (D215).

    ``own_rucs_by_profile`` holds, per profile id, the own RUCs that profile's flows route (D220).
    """

    own_rucs_by_profile: Mapping[str, frozenset[str]]
    tipos: tuple[str, ...]
    flows: Mapping[str, Flow]
    extraction: Extraction
    timezone: str
    #: The flow with the documents the owner chose in Ajustes (Q48); the file's own without one.
    flow_resolver: FlowResolver = as_configured


async def handle_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    laptop_flows: frozenset[str],
    field_ask: FieldAskSetup | None,
    answer_field: FieldAnswerer,
    progress_after_s: int | None = None,
) -> PressResult:
    """Apply one button press in the caller's transaction (R-3.5, R-7.8, R-7.13).

    A press that does not resolve changes nothing and returns no invoice; a stale one has
    already been answered with BR-S02 by :func:`resolve_reply`. The returned photo paths
    are the files whose rows the action cleared: the caller deletes them after committing.
    ``laptop_flows`` names the flows whose mailer lists ``laptop_outlook`` (D109);
    ``field_ask`` is the setup [Corregir]'s picker needs, None for a caller without config (D215).
    ``answer_field`` stores a value press's answer for the pinned field (D215). It is passed in
    because the edit module imports this one. ``progress_after_s`` is when [Sí] on BR-V02/V06
    queues BR-F17's slow-fetch note, None for a caller without config (D206).
    """
    resolved = await resolve_reply(conn, msg, VALID_STATES, ASKED_RULES)
    if resolved is None:
        return PressResult(invoice_id=None)
    # Any press but one in KEEPS_PIN_ACTIONS ends a pending [Editar] on its invoice; [Editar]
    # itself pins it again (D90, D188). A value press reads the pinned field first (D215).
    if resolved.action not in KEEPS_PIN_ACTIONS:
        await clear_editing(conn, resolved.invoice_id)
    actions: dict[str, Action] = {
        **ACTIONS,
        EDIT_ACTION: partial(_edit, field_ask=field_ask),
        ASK_ACTION: partial(_ask, field_ask=field_ask),
        SUMMARY_ACTION: partial(_summary, field_ask=field_ask),
        VALUE_ACTION: partial(_value, answer_field=answer_field),
        INVALID_OK_ACTION: partial(_invalid_ok, progress_after_s=progress_after_s),
        FIX_BUYER_ACTION: partial(_fix_buyer, field_ask=field_ask),
        XML_OK_ACTION: partial(_xml_ok, field_ask=field_ask),
    }
    photo_paths = await actions[resolved.action](conn, resolved.invoice_id, msg, resolved, laptop_flows)
    return PressResult(invoice_id=resolved.invoice_id, photo_paths=photo_paths)


async def _pick(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Store the flow the sender picked from BR-R03's menu and re-run routing (BR-R03).

    A missing menu, a choice from an older menu or an out-of-range choice is a stale
    button: BR-S02, no change.
    """
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[PICK_ACTION]):
        return ()
    picked = await choice_at(conn, invoice_id, press.choice, press.menu)
    if picked is None:
        await send_stale(conn, msg, invoice_id)
        return ()
    await _record_answer(conn, invoice_id, RULE_ASK, {"flow": picked})
    return ()


async def _asked_choice(
    conn: AsyncConnection[Any], invoice_id: int, msg: InboundMessage, press: ButtonPress
) -> str | None:
    """Return the value the BR-R04 or BR-R12 press names, or None after answering BR-S02 (D226).

    The press must carry the menu number of the question now asked; a button sent before it
    existed, or before an edit re-asked the question, is stale: BR-S02, no change.
    """
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[press.action]):
        return None
    value: str | None = await choice_at(conn, invoice_id, press.choice, press.menu)
    if value is None:
        await send_stale(conn, msg, invoice_id)
    return value


async def _yes(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Record that the buyer (BR-R04) or the tipo (BR-R12) is right and confirm its fields (D215, D246).

    The press must name the value the reading holds now; an old [Sí] never confirms a
    newer one (D226).
    """
    value = await _asked_choice(conn, invoice_id, msg, press)
    if value is None:
        return ()
    _, rule_id = await _invoice_state(conn, invoice_id)
    if rule_id == RULE_TIPO:
        confirmed = await _confirm_tipo_field(conn, invoice_id, value)
        answer = {"tipo_ok": True}
    else:
        confirmed = await _confirm_buyer_fields(conn, invoice_id, value)
        answer = {"buyer_ok": True}
    if not confirmed:
        await send_stale(conn, msg, invoice_id)
        return ()
    await _record_answer(conn, invoice_id, cast(str, rule_id), answer)
    return ()


async def _confirm_tipo_field(conn: AsyncConnection[Any], invoice_id: int, tipo: str) -> bool:
    """Save the tipo BR-R12 showed as ``user``, or return False when the reading holds another (D246)."""
    reading = await load_reading(conn, invoice_id)
    if reading is None or reading.value("tipo") != tipo:
        return False
    fields = {**reading.fields, "tipo": Field(tipo, "user", FULL_CONFIDENCE)}
    await save_reading(conn, invoice_id, replace(reading, fields=fields))
    return True


async def _confirm_buyer_fields(conn: AsyncConnection[Any], invoice_id: int, buyer: str) -> bool:
    """Save the buyer number BR-R04 showed, and its document type when the number fits that type
    (a CE or passport too, D226), as ``user`` at full confidence (D215, D220).

    Returns False, saving nothing, when the reading holds no number or one that is not
    ``buyer``, the one the pressed button showed (D226).
    """
    reading = await load_reading(conn, invoice_id)
    if reading is None or "num_doc_adq" not in reading.fields:
        return False
    num_doc = reading.fields["num_doc_adq"].value
    if num_doc != buyer:
        return False
    confirmed = {"num_doc_adq": Field(num_doc, "user", FULL_CONFIDENCE)}
    tipo = reading.fields.get("tipo_doc_adq")
    if tipo is not None and buyer_number_fits(tipo.value, num_doc):
        confirmed["tipo_doc_adq"] = Field(tipo.value, "user", FULL_CONFIDENCE)
    await save_reading(conn, invoice_id, replace(reading, fields={**reading.fields, **confirmed}))
    return True


async def _change(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Record that the buyer (BR-R04) or the tipo (BR-R12) is wrong and re-run routing (D246).

    A press without the current question's menu number is stale: BR-S02 (D226).
    """
    if await _asked_choice(conn, invoice_id, msg, press) is None:
        return ()
    _, rule_id = await _invoice_state(conn, invoice_id)
    answer = {"tipo_ok": False} if rule_id == RULE_TIPO else {"buyer_ok": False}
    await _record_answer(conn, invoice_id, cast(str, rule_id), answer)
    return ()


async def _brand(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Store the comercio the sender picked from BR-R09's menu and re-run routing (BR-R09).

    A missing menu, a choice from an older menu or an out-of-range choice is a stale
    button: BR-S02, no change.
    """
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[BRAND_ACTION]):
        return ()
    comercio = await choice_at(conn, invoice_id, press.choice, press.menu)
    if comercio is None:
        await send_stale(conn, msg, invoice_id)
        return ()
    await _record_answer(conn, invoice_id, RULE_BRAND, {"comercio": comercio})
    return ()


async def _continue(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Record that the sender accepted BR-D06's cap for this total, and go on (BR-D06, R-7.13).

    A question asked at delivery goes back to delivery, since the documents are already
    fetched; one asked by routing re-runs routing.
    """
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[CONTINUE_ACTION]):
        return ()
    stored = (await load_flow_data(conn, invoice_id)).get("answers")
    answers: dict[str, Any] = dict(stored) if isinstance(stored, dict) else {}
    asked = answers.pop(CAP_ASKED_KEY, None)
    if asked is None:
        reading = await load_reading(conn, invoice_id)
        total = None if reading is None else reading.amount("total")
        accepted = None if total is None else str(total)
        await _record_answer(conn, invoice_id, RULE_CAP, {"cap_ok": True, CAP_TOTAL_KEY: accepted})
        return ()
    answers.update({"cap_ok": True, CAP_TOTAL_KEY: asked})
    await merge_flow_data(conn, invoice_id, {"answers": answers})
    await set_state(conn, invoice_id, DELIVERING, rule_id=RULE_CAP, expected=CONFIRMING)
    await enqueue(conn, invoice_id, DELIVER_STEP)
    return ()


async def _xml_ok(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    field_ask: FieldAskSetup | None,
) -> tuple[Path, ...]:
    """Accept the buyer the XML names and go back to delivery, with no second fetch (BR-F30, D246).

    The buyer itself is stored, so a later XML naming another one is asked about again. An
    invoice still missing a required document waits for it instead, and is told so (BR-D09).
    """
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[XML_OK_ACTION]):
        return ()
    asked = await choice_at(conn, invoice_id, press.choice, press.menu)
    if asked is None:
        await send_stale(conn, msg, invoice_id)
        return ()
    stored = (await load_flow_data(conn, invoice_id)).get("answers")
    answers: dict[str, Any] = dict(stored) if isinstance(stored, dict) else {}
    flow_name = await load_flow(conn, invoice_id)
    if flow_name is None or field_ask is None:
        raise RuntimeError(f"invoice {invoice_id} cannot answer BR-F30: no flow or config")
    await merge_flow_data(conn, invoice_id, {"answers": {**answers, XML_BUYER_KEY: asked}})
    flow = await without_held_pdf(
        conn, invoice_id, await field_ask.flow_resolver(conn, flow_name, field_ask.flows[flow_name])
    )
    required = flow.required_docs
    missing = await missing_docs(conn, invoice_id, required)
    if not missing:
        await set_state(conn, invoice_id, DELIVERING, rule_id=RULE_XML_BUYER, expected=CONFIRMING)
        await enqueue(conn, invoice_id, DELIVER_STEP)
        return ()
    await set_state(conn, invoice_id, MANUAL_REQUIRED, rule_id=RULE_MISSING_DOCS, expected=CONFIRMING)
    reading = await load_reading(conn, invoice_id)
    if reading is None:
        raise RuntimeError(f"invoice {invoice_id} has no reading")
    # A stored XML is listed even when the flow does not require it.
    stored_xml = [] if await missing_docs(conn, invoice_id, ["xml"]) else ["xml"]
    received = [*stored_xml, *(kind for kind in required if kind not in missing and kind != "xml")]
    text = MESSAGES[RULE_MISSING_DOCS].format(
        received_desc=docs_desc(received),
        missing_desc=docs_desc(missing),
        serie=reading.value("serie"),
        numero=reading.value("numero"),
    )
    await _reply(conn, msg, invoice_id, RULE_MISSING_DOCS, text)
    return ()


async def _confirm(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Record that the sender confirmed the summary and re-run routing (D126)."""
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[CONFIRM_ACTION]):
        return ()
    await _record_answer(conn, invoice_id, RULE_CONFIRM, {"confirmed": True})
    return ()


async def _invalid_ok(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    progress_after_s: int | None = None,
) -> tuple[Path, ...]:
    """Accept an annulled or unauthorized comprobante and fetch its documents (BR-V02, BR-V06, D125).

    BR-F17's slow-fetch note is queued with the fetch when ``progress_after_s`` is given (D206).

    The asking rule stays on the invoice, so its record names the SUNAT verdict the
    sender accepted.
    """
    if not await _still_asks(conn, invoice_id, msg, ASKED_RULES[INVALID_OK_ACTION]):
        return ()
    _, rule_id = await _invoice_state(conn, invoice_id)
    await set_state(conn, invoice_id, FETCHING_DOCS, rule_id=rule_id, expected=CONFIRM_INVALID)
    await release_summary_inputs(conn, invoice_id)
    await start_fetch_round(conn, invoice_id)
    await queue_row_check(conn, invoice_id)  # before the fetch: the key may have changed (D251)
    await enqueue(conn, invoice_id, FETCH_STEP)
    if progress_after_s is not None:
        progress_at = await db_now_plus(conn, seconds=progress_after_s)
        await enqueue(conn, invoice_id, FETCH_PROGRESS_STEP, progress_at)
    return ()


async def cancel_invoice(
    conn: AsyncConnection[Any], invoice_id: int, msg: InboundMessage, *, expected: str
) -> None:
    """Cancel the invoice and tell its sender (R-3.4, BR-D06, D95, D96).

    Shared by the [Cancelar] button and ``/cancelar``, which both pass the state they
    checked; an invoice that moved on raises :class:`StateMoved` and nothing is cancelled
    (D95). CANCELLED is in ``NEEDS_RULE`` and the catalog has no sender-cancel rule, so
    this keeps recording BR-D06's id, as it did when [Cancelar] only answered BR-D06.
    """
    # shortcut: spec 06 has no sender-cancel rule, so a cancel outside BR-D06 still records
    # BR-D06; it needs its own catalogued rule before reports read rule_id.
    await set_state(conn, invoice_id, CANCELLED, rule_id=RULE_CAP, expected=expected)
    await queue_row_check(conn, invoice_id)
    await _reply(conn, msg, invoice_id, None, CANCELLED_BY_USER.format(id=invoice_id))


async def _cancel(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Cancel the invoice from any CANCELLABLE state (R-3.4, BR-D06, D95, D96).

    The state :func:`resolve_reply` checked is reloaded and passed as ``expected``, so a
    press that lost a race to another transition changes nothing (D95).
    """
    head = await load_invoice_head(conn, invoice_id)
    if head is None:
        return ()
    await cancel_invoice(conn, invoice_id, msg, expected=head.state)
    return ()


async def _edit(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    field_ask: FieldAskSetup | None,
) -> tuple[Path, ...]:
    """Send D215's field picker and pin this invoice as the sender's edit target (R-3.4, R-3.5, D90, D215).

    The picker lists the doubtful fields first; without a ``field_ask`` setup it has none.

    A failed invoice still missing required fields gets BR-E01's text again, listing the
    fields it read and the ones still missing, with the same buttons (BR-E01, D188),
    whichever failure rule it is on.
    """
    await mark_editing(conn, msg.profile_id, invoice_id, None)
    state, _ = await _invoice_state(conn, invoice_id)
    reading = await load_reading(conn, invoice_id)
    if state == EXTRACT_FAILED and (reading is None or reading.missing_required()):
        text = unreadable_text(invoice_id, reading)
        await _reply(
            conn,
            msg,
            invoice_id,
            RULE_UNREADABLE,
            text,
            buttons=unreadable_buttons(invoice_id),
        )
        return ()
    text, buttons = await _picker_message(conn, invoice_id, field_ask)
    await _reply(conn, msg, invoice_id, None, text, buttons=buttons)
    return ()


async def _picker_message(
    conn: AsyncConnection[Any], invoice_id: int, field_ask: FieldAskSetup | None
) -> tuple[str, list[Button]]:
    """Return the field picker, the doubtful fields first when ``field_ask`` gives the config (D215).

    [Volver] is offered only when it reaches a live summary, so it never leads to a dead press (R-K46).
    """
    review: tuple[str, ...] = ()
    if field_ask is not None:
        reading = await load_reading(conn, invoice_id)
        if reading is not None:
            today = await owner_today(conn, field_ask.timezone)
            review = review_fields(reading, field_ask.extraction, today)
    return picker(invoice_id, review, back=await _has_live_summary(conn, invoice_id))


async def _has_live_summary(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether [Volver] can queue the invoice's summary again (R-K46)."""
    saved = (await load_flow_data(conn, invoice_id)).get(SUMMARY_KEY)
    if not isinstance(saved, dict) or not saved.get("posted"):
        return False
    state, _ = await _invoice_state(conn, invoice_id)
    return state not in (ROUTING, CONFIRMING)


async def _summary(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    field_ask: FieldAskSetup | None,
) -> tuple[Path, ...]:
    """Queue the summary again, or the picker when it cannot be built (R-K46).

    Only a posted summary outside ROUTING and CONFIRMING is queued again; otherwise the
    picker answers and pins the invoice as the sender's edit target, so a typed
    ``campo=valor`` still reaches it.
    """
    if (
        field_ask is not None
        and await _has_live_summary(conn, invoice_id)
        and await repost_summary(
            conn,
            invoice_id,
            flows=field_ask.flows,
            extraction=field_ask.extraction,
            timezone=field_ask.timezone,
        )
    ):
        return ()
    await mark_editing(conn, msg.profile_id, invoice_id, None)
    text, buttons = await _picker_message(conn, invoice_id, field_ask)
    await _reply(conn, msg, invoice_id, None, text, buttons=buttons)
    return ()


async def _ask(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    field_ask: FieldAskSetup | None,
) -> tuple[Path, ...]:
    """Send BR-E09 for the field the press names and pin the invoice on it (BR-E09, D215).

    The likely values become the stored choices of a fresh field menu, kept apart from the
    routing menu's, so their buttons answer only this prompt. A press whose field index is not
    askable is a stale button (BR-S02).
    """
    if not ask_press_is_live(press) or press.choice is None:
        await send_stale(conn, msg, invoice_id)
        return ()
    await _prompt_field(conn, invoice_id, msg, ASKABLE_FIELDS[press.choice], field_ask)
    return ()


async def _fix_buyer(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    field_ask: FieldAskSetup | None,
) -> tuple[Path, ...]:
    """Ask for the buyer's document from BR-R11's [Corregir cliente] (BR-R11, BR-E09, D246)."""
    if await _still_asks(conn, invoice_id, msg, ASKED_RULES[FIX_BUYER_ACTION]):
        await _prompt_field(conn, invoice_id, msg, "num_doc_adq", field_ask)
    return ()


async def _prompt_field(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    name: str,
    field_ask: FieldAskSetup | None,
) -> None:
    """Send BR-E09 for ``name`` with its likely values and pin the invoice on it (BR-E09, D215)."""
    reading = await load_reading(conn, invoice_id) or Reading(fields={}, document_url=None)
    own_rucs = (
        field_ask.own_rucs_by_profile.get(msg.profile_id, frozenset[str]())
        if field_ask is not None
        else frozenset[str]()
    )
    tipos = field_ask.tipos if field_ask is not None else ()
    values = likely_values(name, reading, own_rucs, tipos)
    menu = next_menu(await load_flow_data(conn, invoice_id), FIELD_MENU_KEY)
    await merge_flow_data(conn, invoice_id, {FIELD_CHOICES_KEY: values, FIELD_MENU_KEY: menu})
    await mark_editing(conn, msg.profile_id, invoice_id, name)
    text, buttons = field_prompt(invoice_id, name, reading, values, menu)
    await _reply(conn, msg, invoice_id, RULE_FIELD_ASK, text, buttons=buttons)


async def _value(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    press: ButtonPress,
    _laptop_flows: frozenset[str],
    *,
    answer_field: FieldAnswerer,
) -> tuple[Path, ...]:
    """Answer the pinned field with the likely value the press names (BR-E09, BR-S02, D215).

    Only BR-E09's own values count, never a routing menu's choices. No pinned field, or a choice
    from another menu, is a stale button: BR-S02, no change. On a `PENDING_USER` invoice
    :func:`answer_field` unparks it first (D94, D220).
    """
    field = await editing_field(conn, invoice_id)
    value = await choice_at(
        conn,
        invoice_id,
        press.choice,
        press.menu,
        choices_key=FIELD_CHOICES_KEY,
        menu_key=FIELD_MENU_KEY,
    )
    if field is None or not isinstance(value, str):
        await send_stale(conn, msg, invoice_id)
        return ()
    await answer_field(conn, msg, invoice_id, field, value)
    return ()


async def _status(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Answer a [Ver #{id}] press with the same text as ``/estado {id}`` (D188, S4.9).

    :func:`status_text` is the command's own answer, so the button and ``/estado``
    cannot drift apart. It changes no state and asks no question.
    """
    await _reply(conn, msg, invoice_id, None, await status_text(conn, invoice_id))
    return ()


async def _later(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Answer a [Después] press with BR-S11's text and change nothing (R-K46).

    The message carries no rule id, like [Ver #id], so it never becomes the sender's
    newest question or the invoice's newest rule.
    """
    await _reply(conn, msg, invoice_id, None, MESSAGES[RULE_LATER])
    return ()


async def _docs(
    conn: AsyncConnection[Any],
    invoice_id: int,
    _msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Queue the job that sends the invoice's kept documents (D206, BR-D24, BR-D25).

    The files are read in the job, not here: a press runs inside the inbound transaction
    and knows no data directory.
    """
    await enqueue(conn, invoice_id, SEND_DOCUMENTS_STEP)
    return ()


async def _sent(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Close the invoice's prepared or bounced batch as sent (R-7.8, R-7.11, BR-D08, D207).

    A BATCHED invoice whose batch is not ``prepared`` (a failed send, for example) gets
    BR-S02 and changes nothing. A prepared batch also clears the photos and sets the invoice
    DONE. A ``bounced`` batch on a DONE invoice only becomes ``sent``: the owner sent the
    mail by hand, so the state does not change and the photos are already gone. Either way
    the ``folder_status`` job is enqueued in the same transaction.
    """
    flow_id = await load_flow(conn, invoice_id)
    batch_state = await get_batch_state(conn, invoice_id)
    if flow_id is None or batch_state not in (PREPARED_BATCH_STATE, BOUNCED_BATCH_STATE):
        await send_stale(conn, msg, invoice_id)
        return ()
    await drop_resend(conn, invoice_id)
    batch_id = await open_batch(conn, invoice_id, flow_id, PREPARED_BATCH_STATE)
    await set_batch_state(conn, batch_id, SENT_BATCH_STATE)
    await enqueue(conn, invoice_id, FOLDER_STATUS_STEP)
    if batch_state == BOUNCED_BATCH_STATE:
        await _reply(conn, msg, invoice_id, RULE_SENT, MESSAGES[RULE_SENT])
        return ()
    await set_state(conn, invoice_id, DONE, rule_id=RULE_SENT)
    await _reply(conn, msg, invoice_id, RULE_SENT, MESSAGES[RULE_SENT])
    return tuple(await take_photo_paths(conn, invoice_id))


async def _send(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Send the reviewed mail: mark it reviewed and run the delivery again (D194, BR-D21).

    A batch other than ``review`` gets BR-S02 and changes nothing. The marker, the state
    change and the ``deliver`` job commit together, so the delivery reuses the saved folder
    and sequence (D88) and runs the flow's first mail mode.
    """
    if await get_batch_state(conn, invoice_id) != REVIEW_BATCH_STATE:
        await send_stale(conn, msg, invoice_id)
        return ()
    await merge_flow_data(conn, invoice_id, {REVIEWED_KEY: True})
    await set_state(conn, invoice_id, DELIVERING, rule_id=RULE_SENDING)
    await enqueue(conn, invoice_id, DELIVER_STEP)
    await _reply(conn, msg, invoice_id, RULE_SENDING, await _review_text(conn, invoice_id, RULE_SENDING))
    return ()


async def _hold(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Hold the reviewed mail and offer [Enviar] again; nothing else changes (D194, BR-D20).

    A batch other than ``review`` gets BR-S02.
    """
    if await get_batch_state(conn, invoice_id) != REVIEW_BATCH_STATE:
        await send_stale(conn, msg, invoice_id)
        return ()
    button = Button(id=button_id(invoice_id, SEND_ACTION), title=BUTTON_SEND)
    text = await _review_text(conn, invoice_id, RULE_HELD)
    await _reply(conn, msg, invoice_id, RULE_HELD, text, buttons=[button])
    return ()


async def _review_text(conn: AsyncConnection[Any], invoice_id: int, rule_id: str) -> str:
    """Render a review answer, which names the invoice by its serie and number (D194)."""
    reading = await load_reading(conn, invoice_id)
    if reading is None:
        raise RuntimeError(f"invoice {invoice_id} has no reading to name its mail")
    return MESSAGES[rule_id].format(serie=reading.value("serie"), numero=reading.value("numero"))


async def _not_arrived(
    conn: AsyncConnection[Any],
    invoice_id: int,
    _msg: InboundMessage,
    _press: ButtonPress,
    laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Ask the invoice's sender how the mail went out (R-7.8, BR-D11)."""
    await send_not_confirmed(conn, invoice_id, laptop_flows)
    return ()


async def _arrived(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """File the invoice DONE with BR-D10 and answer the press (R-7.8, BR-D11, D109).

    A ``prepared`` batch becomes ``sent`` and queues its ``folder_status`` job in the
    press's transaction, and its photo files are returned for deletion (R-9.7); a batch
    already sent only gets BR-D10's text.
    """
    await drop_resend(conn, invoice_id)
    photos: tuple[Path, ...] = ()
    if await get_batch_state(conn, invoice_id) == PREPARED_BATCH_STATE:
        flow_id = await load_flow(conn, invoice_id)
        if flow_id is None:
            raise RuntimeError(f"invoice {invoice_id} has no flow")
        batch_id = await open_batch(conn, invoice_id, flow_id, PREPARED_BATCH_STATE)
        await set_batch_state(conn, batch_id, SENT_BATCH_STATE)
        await enqueue(conn, invoice_id, FOLDER_STATUS_STEP)
        await set_state(conn, invoice_id, DONE, rule_id=RULE_DONE)
        photos = tuple(await take_photo_paths(conn, invoice_id))
    message = outbound(
        Addressee(msg.channel, msg.profile_id),
        await done_text(conn, invoice_id),
        rule_id=RULE_DONE,
        links=await done_links(conn, invoice_id),
    )
    await queue_outbound(conn, message, invoice_id=invoice_id)
    return photos


async def _via_laptop(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Enqueue the laptop resend; its job sends and answers (R-7.14, D109).

    The press runs in intake's transaction, so no file, drive or mail call may happen
    here: the job does that work after the commit. A flow that offers no laptop_outlook,
    or a press from an older question (the mail already went out), is stale: BR-S02 and
    no job.
    """
    offers_laptop = await load_flow(conn, invoice_id) in laptop_flows
    if not offers_laptop or not await _asks_not_confirmed(conn, invoice_id):
        await send_stale(conn, msg, invoice_id)
        return ()
    await drop_resend(conn, invoice_id)  # the new choice replaces a held resend
    await enqueue(conn, invoice_id, RESEND_LAPTOP_STEP)
    return ()


async def _self_send(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Enqueue the .eml resend; its job rewrites the file and answers (R-7.8, BR-S02).

    Like [Por la laptop], the press only enqueues so all I/O happens after the commit;
    a press from an older question than BR-D11 is stale: BR-S02 and no job.
    """
    if not await _asks_not_confirmed(conn, invoice_id):
        await send_stale(conn, msg, invoice_id)
        return ()
    await drop_resend(conn, invoice_id)  # the new choice replaces a held resend
    await enqueue(conn, invoice_id, RESEND_EML_STEP)
    return ()


async def _asks_not_confirmed(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether BR-D11 is the invoice's last question (BR-S02, D109)."""
    return await last_rule(conn, invoice_id, RULE_STALE_BUTTON) == RULE_NOT_CONFIRMED


async def _still_asks(
    conn: AsyncConnection[Any], invoice_id: int, msg: InboundMessage, rules: frozenset[str]
) -> bool:
    """Return whether the invoice still waits on one of rules' questions (BR-S02).

    A button from another question is stale: it is answered BR-S02 and changes nothing.
    """
    _, current_rule = await _invoice_state(conn, invoice_id)
    if current_rule in rules:
        return True
    await send_stale(conn, msg, invoice_id)
    return False


async def _record_answer(
    conn: AsyncConnection[Any], invoice_id: int, rule_id: str, answer: Mapping[str, Any]
) -> None:
    """Store one answer, put the invoice back in ROUTING and enqueue the route step (D92).

    ``||`` is a shallow merge, so the answers stored before this one are read first and
    kept. The route step validates the answer again on its next run.
    """
    flow_data = await load_flow_data(conn, invoice_id)
    existing = flow_data.get("answers")
    answers: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    answers.update(answer)
    await merge_flow_data(conn, invoice_id, {"answers": answers})
    await set_state(conn, invoice_id, ROUTING, rule_id=rule_id, expected=CONFIRMING)
    await enqueue(conn, invoice_id, ROUTE_STEP)


async def _invoice_state(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    """Return the invoice's state and rule id, raising when it disappeared mid-transaction."""
    state = await get_state_rule(conn, invoice_id)
    if state is None:
        raise RuntimeError(f"invoice {invoice_id} does not exist")
    return state


async def send_not_confirmed(
    conn: AsyncConnection[Any], invoice_id: int, laptop_flows: frozenset[str]
) -> None:
    """Queue BR-D11 with D109's buttons for the invoice's sender (R-7.8, BR-D11, D109).

    The one BR-D11 sender: [No llegó], an error receipt and an overdue receipt all
    call it. [Por la laptop] is offered only when the invoice's flow lists
    ``laptop_outlook``, named by ``laptop_flows``.
    """
    head = await load_invoice_head(conn, invoice_id)
    reading = await load_reading(conn, invoice_id)
    if head is None or reading is None:
        raise RuntimeError(f"invoice {invoice_id} cannot be asked about its mail")
    buttons: list[Button] = []
    if await load_flow(conn, invoice_id) in laptop_flows:
        buttons.append(Button(id=button_id(invoice_id, VIA_LAPTOP_ACTION), title=BUTTON_VIA_LAPTOP))
    buttons.append(Button(id=button_id(invoice_id, SELF_SEND_ACTION), title=BUTTON_SELF_SEND))
    buttons.append(Button(id=button_id(invoice_id, ARRIVED_ACTION), title=BUTTON_ARRIVED))
    text = MESSAGES[RULE_NOT_CONFIRMED].format(
        serie=reading.value("serie"),
        numero=reading.value("numero"),
    )
    await queue_message(
        conn,
        Addressee(head.origin_channel, head.profile_id),
        text,
        invoice_id=invoice_id,
        rule_id=RULE_NOT_CONFIRMED,
        buttons=buttons,
    )


async def send_stale(conn: AsyncConnection[Any], msg: InboundMessage, invoice_id: int) -> None:
    """Queue BR-S02 for a press or override the pipeline refuses in the caller's transaction.

    One home for BR-S02's text, shared with the override path (BR-S02).
    """
    state, _ = await _invoice_state(conn, invoice_id)
    await queue_stale(
        conn,
        Addressee(msg.channel, msg.profile_id),
        invoice_id=invoice_id,
        state=state,
    )


async def _reply(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    invoice_id: int,
    rule_id: str | None,
    text: str,
    *,
    buttons: Sequence[Button] = (),
) -> None:
    """Queue ``text`` for the press's sender in the caller's transaction."""
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        invoice_id=invoice_id,
        rule_id=rule_id,
        text=text,
        buttons=buttons,
    )


#: The action each button runs; with [Editar], bound in :func:`handle_press`, its keys match
#: :data:`VALID_STATES` (D215).
ACTIONS: Mapping[str, Action] = {
    PICK_ACTION: _pick,
    YES_ACTION: _yes,
    CHANGE_ACTION: _change,
    BRAND_ACTION: _brand,
    CONTINUE_ACTION: _continue,
    CONFIRM_ACTION: _confirm,
    INVALID_OK_ACTION: _invalid_ok,
    CANCEL_ACTION: _cancel,
    STATUS_ACTION: _status,
    LATER_ACTION: _later,
    DOCS_ACTION: _docs,
    SENT_ACTION: _sent,
    NOT_ARRIVED_ACTION: _not_arrived,
    ARRIVED_ACTION: _arrived,
    VIA_LAPTOP_ACTION: _via_laptop,
    SELF_SEND_ACTION: _self_send,
    SEND_ACTION: _send,
    HOLD_ACTION: _hold,
    SEND_PDF_ACTION: send_pdf,
    WAIT_MAIL_ACTION: wait_mail,
    TEACH_PORTAL_ACTION: teach_portal,
}
#: Actions that run with the pin still set, so a pending [Editar] or BR-E09 pin is not ended by the
#: press itself (D90, D188, D189, D215, R-K46): [Ver #id], [Después], [📎 Ver documentos], [⏳] and [🔗]
#: leave it be; a value press reads the pinned field and :func:`apply_fields` clears the pin once the
#: answer is stored or confirmed; [📎 Enviar PDF] sees it first, since BR-F13 is stale while a field is
#: asked, and clears it itself once that guard passes.
KEEPS_PIN_ACTIONS = frozenset(
    {
        STATUS_ACTION,
        LATER_ACTION,
        DOCS_ACTION,
        WAIT_MAIL_ACTION,
        TEACH_PORTAL_ACTION,
        SEND_PDF_ACTION,
        VALUE_ACTION,
    }
)
