"""Remind an unanswered question once, then close it (R-K47): a file question hands its file on.

The clock is the focus's last activity, kept by ``file_question.ask`` and ``KernelContext.set_focus``.
``sweep`` is the loop the wiring runs; it takes its dependencies (pool, services, texts, windows)
as arguments.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import file_question, store
from invoicebot.kernel.context import KernelServices, capture_copy, fit, fit_buttons, heading
from invoicebot.kernel.registry import K_CHANNEL, K_FILE
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.texts_es import (
    FILE_OTHER,
    FILE_PHOTO,
    QUESTION_CLOSED,
    QUESTION_DROPPED,
    QUESTION_REMINDER,
    QUESTION_SENT_ON,
    STEP_DROPPED,
    STEP_REMINDER,
)
from invoicebot.logging import error_where
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QuestionWindows:
    """The minutes of R-K47: when the focus ends (R-K8), when a question closes and when it is reminded."""

    focus: int
    close: int
    remind: int


@dataclass(frozen=True)
class _Question:
    """One person's open file question, as the reminder and the close need it."""

    to: Addressee
    area: str
    message: InboundMessage | None
    word: str
    has_record: bool
    is_db: bool


async def sweep(pool: Pool, services: KernelServices, texts: LiveTexts, windows: QuestionWindows) -> None:
    """Remind or close every file question and module step that is due, one transaction each (R-K47).

    One person's failure never stops the others; the first is raised after the loop so the periodic
    runner logs it and alerts when it keeps happening.

    Raises:
        Exception: the first failure of a person, after every other one was tried.
    """
    async with pool.connection() as conn:
        due = await store.questions_due(conn, windows.focus, windows.close, windows.remind)
        idle = await store.idle_due(conn, windows.focus, windows.close, windows.remind)
    first: Exception | None = None
    settles = [partial(_settle, profile_id=profile_id) for profile_id in due]
    settles += [
        partial(_settle_idle, profile_id=item.profile_id)
        for item in idle
        if services.registry.has(item.module) and services.registry.by_name(item.module).ask_steps
    ]
    for settle in settles:
        try:
            async with pool.connection() as conn, conn.transaction():
                await settle(conn, services, texts, windows)
        except Exception as exc:  # one person's failure never stops the others
            logger.error(
                "question sweep failed",
                extra={"error_type": type(exc).__name__, "where": error_where(exc)},
            )
            if first is None:
                first = exc
    if first is not None:
        raise first


async def _settle(
    conn: AsyncConnection[Any],
    services: KernelServices,
    texts: LiveTexts,
    windows: QuestionWindows,
    *,
    profile_id: str,
) -> None:
    """Under the person's lock, decide again and remind or close: an answer that came meanwhile wins."""
    await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
    if profile_id not in await store.questions_due(conn, windows.focus, windows.close, windows.remind):
        return
    focus = await store.get_focus(conn, profile_id)
    if focus is None or not services.registry.has(focus.module):
        return
    pending = focus.state[K_FILE]
    message = await file_question.stored_message(conn, pending)
    photo = message is not None and bool(message.attachments) and message.attachments[0].kind == "photo"
    question = _Question(
        to=Addressee(pending["channel"], profile_id),  # the channel the question was asked on
        area=heading(services.registry.by_name(focus.module).area),
        message=message,
        word=texts[FILE_PHOTO if photo else FILE_OTHER],
        has_record=pending["record"] is not None,
        is_db=services.db_senders.is_db(profile_id),
    )
    if (await store.db_now(conn) - focus.last_activity_at).total_seconds() >= windows.close * 60:
        await _close(conn, services, texts, question)
        return
    buttons = fit_buttons(
        file_question.answer_buttons(texts, has_record=question.has_record, is_db=question.is_db)
    )
    body = fit(f"{question.area}\n{texts[QUESTION_REMINDER].format(file=question.word)}", buttons)
    await queue_message(conn, question.to, body, rule_id=QUESTION_REMINDER, buttons=buttons)
    await store.mark_reminded(conn, profile_id)


async def _close(
    conn: AsyncConnection[Any], services: KernelServices, texts: LiveTexts, question: _Question
) -> None:
    """Hand the file to capture (a database person's is dropped, R-K21), say so and end the focus."""
    if question.message is not None and not question.is_db and services.capture is not None:
        # D4: the copy is a new message for capture, so a rerun after a failure adds nothing.
        await services.capture(conn, capture_copy(question.message))
        outcome = texts[QUESTION_SENT_ON]
    else:
        outcome = texts[QUESTION_DROPPED]
    text = texts[QUESTION_CLOSED].format(outcome=outcome.format(file=question.word))
    await queue_message(conn, question.to, fit(f"{question.area}\n{text}", ()), rule_id=QUESTION_CLOSED)
    await store.close_focus(conn, question.to.profile_id)


async def _settle_idle(
    conn: AsyncConnection[Any],
    services: KernelServices,
    texts: LiveTexts,
    windows: QuestionWindows,
    *,
    profile_id: str,
) -> None:
    """Under the person's lock, decide again about a module step: remind one that asks, close any (R-K47).

    Only a module that lists ``ask_steps`` is touched. A step that asks is reminded once and its close says
    so; an idle card or menu of such a module ends with no message.
    """
    await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
    current = await store.idle_due(conn, windows.focus, windows.close, windows.remind)
    item = next((i for i in current if i.profile_id == profile_id), None)
    if item is None or not services.registry.has(item.module):
        return
    module = services.registry.by_name(item.module)
    if not module.ask_steps:
        return
    asks = item.step in module.ask_steps
    focus = await store.get_focus(conn, profile_id)
    if focus is None:
        return
    channel = focus.state.get(K_CHANNEL) or services.recipient_channel(profile_id)  # where they last wrote
    to = Addressee(channel, profile_id)
    area = heading(module.area)
    closing = (await store.db_now(conn) - focus.last_activity_at).total_seconds() >= windows.close * 60
    if closing:
        if asks:
            text = texts[QUESTION_CLOSED].format(outcome=texts[STEP_DROPPED])
            await queue_message(conn, to, fit(f"{area}\n{text}", ()), rule_id=QUESTION_CLOSED)
        await store.close_focus(conn, profile_id)
    elif asks:
        body = fit(f"{area}\n{texts[STEP_REMINDER]}", ())
        await queue_message(conn, to, body, rule_id=STEP_REMINDER)
        await store.mark_idle_reminded(conn, profile_id)
