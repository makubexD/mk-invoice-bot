"""Ask for the issuer's portal: a ticket's address queues the check, a QR link is offered.

BR-F14, BR-F02, BR-F15, D191, D192.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.extract.fields import Reading
from invoicebot.net.taught_url import (
    TaughtUrlError,
    check_taught_url,
    https_form,
    is_dont_know,
    looks_like_url,
    taught_url_refusal,
)
from invoicebot.pipeline.outgoing import Addressee, queue_message, queue_stale
from invoicebot.pipeline.questions import (
    BUTTON_DONT_KNOW_SUFFIX,
    BUTTON_FIX_SUFFIX,
    BUTTON_YES_SUFFIX,
    URL_DIGEST_CHARS,
    ask_portal_buttons,
    dont_know_button,
    offer_buttons,
    yes_press_suffix,
)
from invoicebot.pipeline.questions import OFFER_BUTTON_PREFIX as OFFER_BUTTON_PREFIX
from invoicebot.pipeline.steps import PORTAL_CHECK_STEP
from invoicebot.pipeline.teach import (
    NOT_QUESTIONS,
    RULE_ASK_PORTAL,
    RULE_DONT_KNOW,
    RULE_PORTAL_CHECKING,
    TeachContext,
    TeachSetup,
    dont_know_reply,
    teach,
)
from invoicebot.queue import outbox
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES, UNKNOWN_ISSUER
from invoicebot.states import FETCHING_DOCS, MANUAL_REQUIRED, SETTLED, WAITING_CAPTCHA
from invoicebot.store import portal_candidates
from invoicebot.store.invoices import load_invoice_head, load_reading

logger = logging.getLogger(__name__)

#: The rule that owns BR-F14's offer (D189).
RULE_PORTAL_OFFER = "BR-F14"
#: The rule that asks the sender to type the portal's address (BR-F15, D191).
RULE_WRITE_PORTAL = "BR-F15"
#: BR-F15's message when the sender's address cannot be taught (BR-F15, D191).
MESSAGE_BR_F15_RETRY = "BR-F15_retry"

#: The questions that wait for a portal address or "no sé" (BR-F14, BR-F02, BR-F15).
_PORTAL_QUESTIONS = frozenset({RULE_PORTAL_OFFER, RULE_ASK_PORTAL, RULE_WRITE_PORTAL})
#: The states in which an invoice still waits for its documents, so a portal question hidden
#: under later messages is still open to a typed link (D226).
_AWAITS_DOCUMENTS = frozenset({FETCHING_DOCS, WAITING_CAPTCHA, MANUAL_REQUIRED})
#: BR-F14's text when the guessed addresses answered nothing (BR-F14, D192).
MESSAGE_UNVERIFIED = "BR-F14_unverified"
#: BR-F14's text when the address exists but its server is down (BR-F14, D192).
MESSAGE_BUSY = "BR-F14_busy"
#: BR-F14's text when the address that answers is on another host than the one read (BR-F14, D193).
MESSAGE_OTHER_HOST = "BR-F14_other_host"
#: BR-F15's text when the ticket's strip is no address at all (BR-F15, D192).
MESSAGE_UNREAD = "BR-F15_unread"
#: The questions each press answers when its rule is the invoice's newest (BR-F14, BR-F02, BR-F15, D191).
_ANSWERED_QUESTIONS = {
    BUTTON_YES_SUFFIX: (RULE_PORTAL_OFFER,),
    BUTTON_FIX_SUFFIX: (RULE_PORTAL_OFFER, RULE_ASK_PORTAL),
    BUTTON_DONT_KNOW_SUFFIX: (RULE_PORTAL_OFFER, RULE_ASK_PORTAL, RULE_WRITE_PORTAL),
}
#: The whole id of a BR-F14, BR-F02 or BR-F15 press: ``u<invoice_id>:yes:<digest>|fix|dk`` (D191).
_PRESS_PATTERN = (
    rf"{OFFER_BUTTON_PREFIX}([0-9]{{1,9}})"
    rf":(({BUTTON_YES_SUFFIX})(?::[0-9a-f]{{{URL_DIGEST_CHARS}}})?|{BUTTON_FIX_SUFFIX}|{BUTTON_DONT_KNOW_SUFFIX})"
)


def qr_offer(reading: Reading) -> str | None:
    """Return the reading's QR link when BR-F14 may teach it, else None (D192).

    A missing link, or one that could not be taught such as SUNAT's generic query
    page, is not offered.
    """
    document_url = reading.document_url
    if document_url is None or taught_url_refusal(document_url) is not None:
        return None
    return document_url


async def ask_portal(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
) -> None:
    """Queue the portal check for a ticket address, or offer the QR link at once (BR-F14, BR-F02, D192).

    A reading whose printed URL or strip may name the portal queues BR-F14_checking and
    the ``portal_check`` job in the caller's transaction. Without either, BR-F14 offers
    the QR link, or BR-F02 asks for the portal against ``invoice_id`` so the sender's
    typed answer reaches :func:`answer`. The caller owns the transaction.
    """
    if reading.printed_url is not None or reading.url_strip is not None:
        await queue_message(
            conn,
            addressee,
            MESSAGES[RULE_PORTAL_CHECKING],
            invoice_id=invoice_id,
            rule_id=RULE_PORTAL_CHECKING,
        )
        await enqueue(conn, invoice_id, PORTAL_CHECK_STEP)
        return
    url = qr_offer(reading)
    if url is None:
        await _ask_br_f02(conn, addressee, invoice_id, reading)
        return
    await offer_candidate(conn, addressee, invoice_id, reading, url)


async def offer_candidate(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
    url: str,
    *,
    message: str = RULE_PORTAL_OFFER,
) -> None:
    """Store ``url`` as the invoice's candidate, then offer it as BR-F14 (BR-F14, D191, D192).

    The candidate is stored first so [Sí] teaches exactly the URL the sender saw.
    ``message`` picks the text from :data:`MESSAGES`; the rule id, the buttons and the
    stored candidate stay BR-F14's. The caller owns the transaction.
    """
    text = MESSAGES[message].format(
        razon_social=reading.value("razon_social") or UNKNOWN_ISSUER,
        url=url,
    )
    await _offer_text(conn, addressee, invoice_id, url, text)


async def offer_other_host(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
    url: str,
    read_host: str,
) -> None:
    """Offer ``url`` as BR-F14, saying the ticket's own host ``read_host`` did not answer (BR-F14, D193).

    The rule id, the buttons and the stored candidate are BR-F14's, as in :func:`offer_candidate`.
    The caller owns the transaction.
    """
    text = MESSAGES[MESSAGE_OTHER_HOST].format(
        read_host=read_host,
        razon_social=reading.value("razon_social") or UNKNOWN_ISSUER,
        url=url,
    )
    await _offer_text(conn, addressee, invoice_id, url, text)


async def _offer_text(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    url: str,
    text: str,
) -> None:
    """Store ``url`` as the candidate, then queue ``text`` with BR-F14's buttons (BR-F14, D191)."""
    await portal_candidates.save(conn, invoice_id, url)
    await queue_message(
        conn,
        addressee,
        text,
        invoice_id=invoice_id,
        rule_id=RULE_PORTAL_OFFER,
        buttons=offer_buttons(invoice_id, url),
    )


async def ask_unread(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
    strip: str,
) -> None:
    """Ask BR-F15 with the strip that was no address, or queue nothing without a RUC (BR-F15, D192).

    A reading without an issuer could never be taught, so it logs and queues nothing,
    as :func:`_ask_br_f02` does. The caller owns the transaction.
    """
    if reading.value("ruc_emisor") is None:
        logger.info("ignored BR-F15 question without an issuer", extra={"profile_id": addressee.profile_id})
        return
    text = MESSAGES[MESSAGE_UNREAD].format(
        strip=strip,
        razon_social=reading.value("razon_social") or UNKNOWN_ISSUER,
    )
    await queue_message(
        conn,
        addressee,
        text,
        invoice_id=invoice_id,
        rule_id=RULE_WRITE_PORTAL,
        buttons=[dont_know_button(invoice_id)],
    )


async def handle_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    setup: TeachSetup,
) -> None:
    """Answer BR-F14's [Sí], [✏️ Corregir] or [No sé] for the newest question (BR-F14, BR-F02, D191).

    Only a press for the sender's own invoice counts, and only while the invoice's newest
    question is the one that press answers: [Sí] on BR-F14; [✏️ Corregir] on BR-F14 or
    BR-F02; [No sé] on BR-F14, BR-F02 or BR-F15. A press on the sender's own invoice whose
    question no longer applies is stale and answered BR-S02; anything else is logged and
    changes nothing. [Sí] teaches the offered URL through BR-S06, [✏️ Corregir] asks
    BR-F15, and [No sé] answers the text its state calls for. The caller owns the
    transaction.
    """
    match = None if msg.button_id is None else re.fullmatch(_PRESS_PATTERN, msg.button_id)
    if match is None:
        _log_ignored(msg)
        return
    invoice_id = int(match.group(1))
    head = await load_invoice_head(conn, invoice_id)
    if head is None or head.profile_id != msg.profile_id:
        _log_ignored(msg)
        return
    addressee = Addressee(msg.channel, msg.profile_id)
    question = await outbox.last_question(conn, msg.profile_id, NOT_QUESTIONS)
    suffix = match.group(2)
    action = match.group(3) or suffix
    if question is None or question[0] not in _ANSWERED_QUESTIONS[action] or question[1] != invoice_id:
        await queue_stale(conn, addressee, invoice_id, head.state)
        return
    if question[0] == RULE_PORTAL_OFFER and not await _is_open_offer(conn, invoice_id, action, suffix):
        await queue_stale(conn, addressee, invoice_id, head.state)
        return
    reading = await load_reading(conn, invoice_id)
    if reading is None:
        _log_ignored(msg)
        return
    if action == BUTTON_YES_SUFFIX:
        await _teach_offer(conn, setup, addressee, invoice_id, reading)
    elif action == BUTTON_FIX_SUFFIX:
        await ask_write_portal(conn, addressee, invoice_id, reading)
    else:
        await dont_know_reply(conn, addressee, invoice_id)


async def answer(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    msg: InboundMessage,
) -> bool:
    """Answer the sender's newest BR-F14, BR-F15 or BR-F02 question (R-11.4, D191, D192).

    When a newer non-portal message hides that question, a typed link still answers the
    newest portal question of an invoice that waits for documents (D226).

    BR-F15 takes any text, but only a link once the question was answered "no
    sé"; a settled invoice takes none: "no sé" answers BR-F02_dont_know, a link the request guard
    accepts is echoed as BR-F14 with the invoice's candidate stored, and anything else
    repeats BR-F15. BR-F14 takes only one ``http`` or ``https`` URL (``http`` becomes ``https``),
    and only while its candidate still waits on an invoice that is not settled: the URL is the
    correction and is echoed as the new BR-F14, replacing the candidate.
    BR-F02 takes only "no sé" or one ``http`` or ``https`` URL, echoed the same way; any other
    text over BR-F14 or BR-F02 is left to the edit paths. Returns
    True when the text was handled, so the caller does not run the usual edit/override paths.
    """
    question = await outbox.last_question(conn, msg.profile_id, NOT_QUESTIONS)
    if question is None or question[0] not in _PORTAL_QUESTIONS:
        return await _answer_typed_url(conn, setup, msg)
    return await _answer_question(conn, setup, msg, *question)


async def _answer_question(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    msg: InboundMessage,
    rule_id: str,
    invoice_id: int,
) -> bool:
    """Route the text to the branch of the portal question ``rule_id`` asked for ``invoice_id``."""
    if rule_id == RULE_WRITE_PORTAL:
        if not await _is_br_f15_answer(conn, msg, invoice_id):
            return False
        await _answer_br_f15(conn, setup, msg, invoice_id)
        return True
    if rule_id == RULE_PORTAL_OFFER:
        return await _answer_br_f14(conn, setup, msg, invoice_id)
    return await _answer_br_f02(conn, setup, msg, invoice_id)


async def _answer_typed_url(conn: AsyncConnection[Any], setup: TeachSetup, msg: InboundMessage) -> bool:
    """Answer a typed link for the newest open portal question, even under later notices (D226).

    A summary or a notice queued after BR-F14, BR-F02 or BR-F15 hides it from ``answer``'s
    first lookup. The link still belongs to the newest of those questions while its invoice
    waits for documents; once the files arrived or the invoice moved on, the link is left to
    the other paths. A "no sé" does not close it, as in ``answer``'s first lookup (D190).
    """
    if not looks_like_url(msg.text):
        return False
    newest = await outbox.last_question_among(conn, msg.profile_id, _PORTAL_QUESTIONS)
    if newest is None:
        return False
    head = await load_invoice_head(conn, newest[1])
    if head is None or head.state not in _AWAITS_DOCUMENTS:
        return False
    return await _answer_question(conn, setup, msg, *newest)


async def _teach_offer(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
) -> None:
    """Teach the candidate BR-F14 offered, asking BR-F15 again when it no longer passes (BR-S06, D191)."""
    url = await portal_candidates.get(conn, invoice_id)
    ruc_emisor = reading.value("ruc_emisor")
    if url is None or ruc_emisor is None:
        logger.info(
            "ignored BR-F14 offer without a URL or issuer", extra={"profile_id": addressee.profile_id}
        )
        return
    try:
        taught = await teach(
            conn,
            TeachContext(
                profiles=setup.profiles,
                owner_profile=setup.owner_profile,
                sender=addressee,
                resolver=setup.resolver,
                proposals_per_hour=setup.proposals_per_hour,
            ),
            int(ruc_emisor),
            reading.value("razon_social"),
            url,
        )
    except TaughtUrlError:
        await _ask_br_f15_retry(conn, addressee, invoice_id)
        return
    if taught:  # a capped press keeps the offer, so [Sí] works again after the hour (D275)
        await portal_candidates.delete(conn, invoice_id)


async def _is_open_offer(conn: AsyncConnection[Any], invoice_id: int, action: str, suffix: str) -> bool:
    """Return whether BR-F14 still waits: its candidate exists and [Sí] names that URL (BR-F14, D191)."""
    url = await portal_candidates.get(conn, invoice_id)
    if url is None:
        return False
    return action != BUTTON_YES_SUFFIX or suffix == yes_press_suffix(url)


async def _is_br_f15_answer(conn: AsyncConnection[Any], msg: InboundMessage, invoice_id: int) -> bool:
    """Return whether BR-F15 still waits for this text: not settled, nor closed by "no sé" (BR-F15, D191)."""
    head = await load_invoice_head(conn, invoice_id)
    if head is None or head.state in SETTLED:
        return False
    if looks_like_url(msg.text):
        return True
    newest = await outbox.last_question(conn, msg.profile_id, NOT_QUESTIONS - {RULE_DONT_KNOW})
    return newest == (RULE_WRITE_PORTAL, invoice_id)


async def _ask_br_f02(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
) -> None:
    """Ask BR-F02 with [✏️ Lo escribo] and [No sé], or queue nothing without a RUC (BR-F02, D191)."""
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is None:
        logger.info("ignored BR-F02 question without an issuer", extra={"profile_id": addressee.profile_id})
        return
    text = MESSAGES[RULE_ASK_PORTAL].format(
        razon_social=reading.value("razon_social") or UNKNOWN_ISSUER,
        ruc_emisor=ruc_emisor,
    )
    await queue_message(
        conn,
        addressee,
        text,
        invoice_id=invoice_id,
        rule_id=RULE_ASK_PORTAL,
        buttons=ask_portal_buttons(invoice_id),
    )


async def ask_write_portal(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
    reading: Reading,
) -> None:
    """Ask BR-F15 for the portal's address with a [No sé] button (BR-F15, D191)."""
    text = MESSAGES[RULE_WRITE_PORTAL].format(razon_social=reading.value("razon_social") or UNKNOWN_ISSUER)
    await queue_message(
        conn,
        addressee,
        text,
        invoice_id=invoice_id,
        rule_id=RULE_WRITE_PORTAL,
        buttons=[dont_know_button(invoice_id)],
    )


async def _ask_br_f15_retry(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
) -> None:
    """Ask BR-F15 again with a [No sé] button when the offered address was refused (BR-F15, D191)."""
    await queue_message(
        conn,
        addressee,
        MESSAGES[MESSAGE_BR_F15_RETRY],
        invoice_id=invoice_id,
        rule_id=RULE_WRITE_PORTAL,
        buttons=[dont_know_button(invoice_id)],
    )


async def _answer_br_f15(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    msg: InboundMessage,
    invoice_id: int,
) -> None:
    """Answer BR-F15: "no sé" answers BR-F02_dont_know and any other text is always handled (BR-F15, D191)."""
    addressee = Addressee(msg.channel, msg.profile_id)
    if is_dont_know(msg.text):
        await dont_know_reply(conn, addressee, invoice_id)
        return
    await _offer_typed_url(conn, setup, addressee, invoice_id, msg.text)


async def _answer_br_f14(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    msg: InboundMessage,
    invoice_id: int,
) -> bool:
    """Answer BR-F14 with a typed link, leaving any other text to the edit paths (BR-F14, D192).

    The link is the correction only while the offer still waits: the invoice exists and is
    not settled, and its candidate was not consumed. The shape check comes first, so any
    other text costs no query.
    """
    if not looks_like_url(msg.text):
        return False
    head = await load_invoice_head(conn, invoice_id)
    if head is None or head.state in SETTLED:
        return False
    if await portal_candidates.get(conn, invoice_id) is None:
        return False
    addressee = Addressee(msg.channel, msg.profile_id)
    await _offer_typed_url(conn, setup, addressee, invoice_id, msg.text)
    return True


async def _answer_br_f02(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    msg: InboundMessage,
    invoice_id: int,
) -> bool:
    """Answer BR-F02 with "no sé" or a URL, leaving any other text to the edit paths (BR-F02, D191)."""
    addressee = Addressee(msg.channel, msg.profile_id)
    if is_dont_know(msg.text):
        await dont_know_reply(conn, addressee, invoice_id)
        return True
    if not looks_like_url(msg.text):
        return False
    await _offer_typed_url(conn, setup, addressee, invoice_id, msg.text)
    return True


async def _offer_typed_url(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    addressee: Addressee,
    invoice_id: int,
    text: str,
) -> None:
    """Echo a typed link as BR-F14, or ask BR-F15 again when the guard refuses it (BR-F14, BR-F15, D191).

    A reading without an issuer could never be taught, so it logs and offers nothing.
    """
    try:
        url = await check_taught_url(https_form(text), setup.resolver)
    except TaughtUrlError:
        await _ask_br_f15_retry(conn, addressee, invoice_id)
        return
    reading = await load_reading(conn, invoice_id)
    ruc_emisor = None if reading is None else reading.value("ruc_emisor")
    if reading is None or ruc_emisor is None:
        logger.info("ignored portal answer without an issuer", extra={"profile_id": addressee.profile_id})
        return
    await offer_candidate(conn, addressee, invoice_id, reading, url)


def _log_ignored(msg: InboundMessage) -> None:
    """Log a BR-F14, BR-F02 or BR-F15 press that changes nothing (D191)."""
    logger.info("ignored portal press", extra={"profile_id": msg.profile_id})
