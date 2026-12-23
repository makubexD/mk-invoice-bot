"""Take the sender's typed captcha answer and resume the fetch with it (D209)."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.fetchers.base import FetchReason
from invoicebot.fetchers.browser.protocol import CAPTCHA_ANSWER_PATTERN
from invoicebot.pipeline.captcha import RULE_ASK, RULE_ASK_AGAIN
from invoicebot.pipeline.captcha_timeout import RULE_ID as RULE_TIMED_OUT
from invoicebot.pipeline.edits import RULE_FIELD_CONFIRMED
from invoicebot.pipeline.field_ask import RULE_FIELD_ASK
from invoicebot.pipeline.manual_message import PORTAL_FETCHER
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import FETCH_STEP
from invoicebot.pipeline.teach import NOT_QUESTIONS
from invoicebot.queue import outbox
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.states import EDITABLE, FETCHING_DOCS, TERMINAL, WAITING_CAPTCHA
from invoicebot.store import captchas
from invoicebot.store.fetch_attempts import list_attempts
from invoicebot.store.invoices import editing_field, load_invoice_head, lock_invoice, set_state

#: BR-F19's text rule: the captcha already expired (D209).
RULE_EXPIRED = "BR-F19"
#: BR-F20's text when the typed answer is not letters and digits (D209).
RULE_BAD_SHAPE = "BR-F20_shape"
#: The newest question that still waits on an answer; a BR-F20_shape nudge keeps the ask open.
_ASKED_RULES = (RULE_ASK, RULE_ASK_AGAIN, RULE_BAD_SHAPE)
_FIELD_RULES = frozenset({RULE_FIELD_ASK, RULE_FIELD_CONFIRMED})
#: How long after BR-F05 a text can still be taken for that captcha's answer behind a newer question.
_LATE_ANSWER_WINDOW = timedelta(minutes=10)


async def answer(conn: AsyncConnection[Any], profile_id: str, msg: InboundMessage) -> bool:
    """Store the text answering the sender's newest BR-F18 or BR-F20 captcha, and resume the fetch (D209).

    Only while that invoice is ``WAITING_CAPTCHA``. A text of one to twelve letters and
    digits is stored; a live ask moves the invoice to ``FETCHING_DOCS`` and queues the
    fetch step, an expired one is taken without a reply (its timeout sends BR-F05). Any
    other text gets BR-F20_shape and the invoice keeps waiting. After the timeout's BR-F05
    a late answer of letters and digits gets BR-F19; any other text is not handled.
    Returns True when the text was handled. The caller owns the transaction.
    """
    question = await _newest_question(conn, profile_id)
    if question is None or not msg.text:
        return False
    rule_id, invoice_id = question
    if rule_id not in _ASKED_RULES and rule_id != RULE_TIMED_OUT:
        return False
    # The invoice lock first, as the timeout takes it, so the two never deadlock on the captcha row.
    await lock_invoice(conn, invoice_id)
    to = Addressee(msg.channel, profile_id)
    text = msg.text.strip()
    if rule_id == RULE_TIMED_OUT:
        return await _answer_late(conn, to, invoice_id, text)
    return await _answer_live(conn, to, invoice_id, text)


async def answer_hidden_late(conn: AsyncConnection[Any], profile_id: str, msg: InboundMessage) -> bool:
    """Answer BR-F19 for a late captcha answer a newer question hides; True when it did (BR-F19).

    For a text nothing else claimed: the sender's newest captcha notice is still a recent BR-F05
    (a later "gracias" is not an answer), so it is answered once, and not after its invoice is
    finished. The caller owns the transaction.
    """
    rules = (RULE_ASK, RULE_ASK_AGAIN, RULE_TIMED_OUT, RULE_EXPIRED)
    notice = await outbox.last_question_among(conn, profile_id, rules, max_age=_LATE_ANSWER_WINDOW)
    if notice is None or notice[0] != RULE_TIMED_OUT or not msg.text:
        return False
    invoice_id = notice[1]
    await lock_invoice(conn, invoice_id)
    head = await load_invoice_head(conn, invoice_id)
    if head is None or head.state in TERMINAL:
        return False
    return await _answer_late(conn, Addressee(msg.channel, profile_id), invoice_id, msg.text.strip())


async def _newest_question(conn: AsyncConnection[Any], profile_id: str) -> tuple[str, int] | None:
    """Return the sender's newest question, looking past a BR-E09 that pins no field.

    [Corregir]'s menu and the "unchanged" confirmation wait on nothing, so they do not
    hide a pending captcha.
    """
    question = await outbox.last_question(conn, profile_id, NOT_QUESTIONS)
    if question is None or question[0] not in _FIELD_RULES:
        return question
    head = await load_invoice_head(conn, question[1])
    if head is not None and head.state in EDITABLE and await editing_field(conn, question[1]) is not None:
        return question
    return await outbox.last_question(conn, profile_id, NOT_QUESTIONS | _FIELD_RULES)


async def _answer_live(conn: AsyncConnection[Any], to: Addressee, invoice_id: int, text: str) -> bool:
    """Handle a text answering a captcha ask that still waits (BR-F18, BR-F20)."""
    head = await load_invoice_head(conn, invoice_id)
    if head is None or head.state != WAITING_CAPTCHA:
        return False
    if re.fullmatch(CAPTCHA_ANSWER_PATTERN, text) is None:
        await queue_message(conn, to, MESSAGES[RULE_BAD_SHAPE], invoice_id=invoice_id, rule_id=RULE_BAD_SHAPE)
        return True
    # An expired ask gets no reply here: its timeout job is due and sends BR-F05, so a BR-F19
    # now would say the chain moved on before it has; a resend after BR-F05 gets BR-F19.
    if await captchas.set_answer(conn, invoice_id, text):
        await set_state(conn, invoice_id, FETCHING_DOCS, rule_id=RULE_ASK, expected=WAITING_CAPTCHA)
        await enqueue(conn, invoice_id, FETCH_STEP)
    return True


async def _answer_late(conn: AsyncConnection[Any], to: Addressee, invoice_id: int, text: str) -> bool:
    """Handle a captcha-looking text after the timeout's BR-F05: BR-F19, nothing else changes (D209)."""
    if re.fullmatch(CAPTCHA_ANSWER_PATTERN, text) is None:
        return False
    portal_reasons = [
        reason for fetcher, reason in await list_attempts(conn, invoice_id) if fetcher == PORTAL_FETCHER
    ]
    if not portal_reasons or portal_reasons[-1] != FetchReason.CAPTCHA_TIMEOUT:
        return False
    await _queue_expired(conn, to, invoice_id)
    return True


async def _queue_expired(conn: AsyncConnection[Any], to: Addressee, invoice_id: int) -> None:
    await queue_message(conn, to, MESSAGES[RULE_EXPIRED], invoice_id=invoice_id, rule_id=RULE_EXPIRED)
