"""Warn an idle conversation twice, then close it (R-K47): a file question hands its file on.

The clock is the focus's last activity, kept by ``file_question.ask`` and ``KernelContext.set_focus``, or the
last activity on a screen the person opened and left (``k_screen``, kept by the front door).
``sweep`` is the loop the wiring runs; it takes its dependencies (pool, services, texts, windows)
as arguments.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from math import ceil
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import file_question, store
from invoicebot.kernel.context import KernelServices, capture_copy, fit, fit_buttons, heading
from invoicebot.kernel.idle_press import idle_buttons, minutes_phrase
from invoicebot.kernel.registry import K_FILE, K_HOLD, Focus, Module, WayBack
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.texts_es import (
    CLOSE_BACK,
    FILE_OTHER,
    FILE_PHOTO,
    QUESTION_CLOSED,
    QUESTION_DROPPED,
    QUESTION_LAST,
    QUESTION_REMINDER,
    QUESTION_SENT_ON,
    STEP_DROPPED,
    STEP_LAST,
    STEP_REMINDER,
)
from invoicebot.kernel.way_back import way_back
from invoicebot.logging import error_where
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QuestionWindows:
    """The minutes of R-K47: when the focus ends (R-K8) and the idle gap (warnings at 1 and 2, close at 3)."""

    focus: int
    idle: int


#: The gaps of silence after which the person is closed on (R-K47); a warning is due at each gap before it.
_CLOSE_GAPS = 3


def _gaps(elapsed_seconds: float, windows: QuestionWindows) -> int:
    """How many whole idle gaps of silence have passed."""
    return int(elapsed_seconds // (windows.idle * 60))


def _wait(windows: QuestionWindows, elapsed_seconds: float) -> str:
    """The time left before the close, in words, rounded up to a whole minute (at least one)."""
    return minutes_phrase(max(1, ceil((windows.idle * _CLOSE_GAPS * 60 - elapsed_seconds) / 60)))


async def _silence(conn: AsyncConnection[Any], focus: Focus) -> float:
    """Seconds of the person's silence on ``focus`` by the database clock, not counting the hold (R-K47)."""
    held = int(focus.state.get(K_HOLD, 0)) * 60
    return (await store.db_now(conn) - focus.last_activity_at).total_seconds() - held


async def _back_line(
    conn: AsyncConnection[Any], module: Module, focus: Focus, texts: LiveTexts
) -> tuple[WayBack, str]:
    """The module's way back and the closing sentence that tells it (K-042)."""
    way = await way_back(conn, module, focus, texts)
    return way, texts[CLOSE_BACK].format(place=way.place, back=way.back)


@dataclass(frozen=True)
class _Question:
    """One person's open file question, as the reminder and the close need it."""

    to: Addressee
    area: str
    message: InboundMessage | None
    word: str
    is_db: bool


async def sweep(
    pool: Pool, services: KernelServices, texts: LiveTexts, windows_now: Callable[[], QuestionWindows]
) -> None:
    """Warn or close every file question and module step that is due, one transaction each (R-K47).

    One person's failure never stops the others; the first is raised after the loop so the periodic
    runner logs it and alerts when it keeps happening.

    Raises:
        Exception: the first failure of a person, after every other one was tried.
    """
    windows = windows_now()  # read once, so one sweep uses one gap
    async with pool.connection() as conn:
        due = await store.questions_due(conn, windows.focus, windows.idle)
        idle = await store.idle_due(conn, windows.focus, windows.idle)
        screens = await store.screens_due(conn, windows.focus, windows.idle)
    first: Exception | None = None
    settles = [partial(_settle, profile_id=profile_id) for profile_id in due]
    settles += [
        partial(_settle_idle, profile_id=item.profile_id)
        for item in idle
        if services.registry.has(item.module)
    ]
    settles += [
        partial(_settle_idle, profile_id=item.profile_id, screen=True)
        for item in screens
        if services.registry.has(item.module)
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
    """Under the person's lock, decide again and warn or close: an answer that came meanwhile wins."""
    await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
    if profile_id not in await store.questions_due(conn, windows.focus, windows.idle):
        return
    focus = await store.get_focus(conn, profile_id)
    if focus is None or not services.registry.has(focus.module):
        return
    question = await _question(conn, services, texts, focus, profile_id)
    elapsed = await _silence(conn, focus)
    gaps = _gaps(elapsed, windows)
    if gaps >= _CLOSE_GAPS:
        await _close(conn, services, texts, question, focus)
        return
    warning = min(gaps, _CLOSE_GAPS - 1)
    rule = QUESTION_REMINDER if warning == 1 else QUESTION_LAST
    buttons = fit_buttons(idle_buttons(texts))  # the question's own answers stay on the question
    text = texts[rule].format(file=question.word, wait=_wait(windows, elapsed))
    await queue_message(
        conn, question.to, fit(f"{question.area}\n{text}", buttons), rule_id=rule, buttons=buttons
    )
    await store.mark_warned(conn, profile_id, warning)


async def _question(
    conn: AsyncConnection[Any], services: KernelServices, texts: LiveTexts, focus: Focus, profile_id: str
) -> _Question:
    """The person's pending file, as the warning and the close need it."""
    pending = focus.state[K_FILE]
    message = await file_question.stored_message(conn, pending)
    photo = message is not None and bool(message.attachments) and message.attachments[0].kind == "photo"
    return _Question(
        to=Addressee(pending["channel"], profile_id),  # the channel the question was asked on
        area=heading(services.registry.by_name(focus.module).area),
        message=message,
        word=texts[FILE_PHOTO if photo else FILE_OTHER],
        is_db=services.db_senders.is_db(profile_id),
    )


async def _close(
    conn: AsyncConnection[Any],
    services: KernelServices,
    texts: LiveTexts,
    question: _Question,
    focus: Focus,
) -> None:
    """Hand the file to capture (a database person's is dropped, R-K21), say so and end the focus."""
    if question.message is not None and not question.is_db and services.capture is not None:
        # D4: the copy is a new message for capture, so a rerun after a failure adds nothing.
        await services.capture(conn, capture_copy(question.message))
        outcome = texts[QUESTION_SENT_ON]
    else:
        outcome = texts[QUESTION_DROPPED]
    way, back = await _back_line(conn, services.registry.by_name(focus.module), focus, texts)
    text = texts[QUESTION_CLOSED].format(outcome=f"{outcome.format(file=question.word)} {back}")
    buttons = fit_buttons(way.buttons)
    await queue_message(
        conn, question.to, fit(f"{question.area}\n{text}", buttons), rule_id=QUESTION_CLOSED, buttons=buttons
    )
    await store.close_focus(conn, question.to.profile_id)


async def _settle_idle(
    conn: AsyncConnection[Any],
    services: KernelServices,
    texts: LiveTexts,
    windows: QuestionWindows,
    *,
    profile_id: str,
    screen: bool = False,
) -> None:
    """Under the person's lock, decide again about a step or an open screen: warn twice, then close (R-K47).

    Every module is covered, whatever step or screen it is at. The close of a step says nothing was saved when
    something may have been left half done; the close of a screen has nothing to drop, it says the way back.
    """
    await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
    listed = await (store.screens_due if screen else store.idle_due)(conn, windows.focus, windows.idle)
    item = next((i for i in listed if i.profile_id == profile_id), None)
    if item is None or not services.registry.has(item.module):
        return
    module = services.registry.by_name(item.module)
    focus = await (store.get_screen if screen else store.get_focus)(conn, profile_id)
    if focus is None:
        return
    channel = await store.last_inbound_channel(conn, profile_id) or services.recipient_channel(profile_id)
    to = Addressee(channel, profile_id)
    area = heading(module.area)
    elapsed = await _silence(conn, focus)
    gaps = _gaps(elapsed, windows)
    if gaps >= _CLOSE_GAPS:
        if K_FILE in focus.state:  # a file kept for a button: it goes on as at a file question's close
            question = await _question(conn, services, texts, focus, profile_id)
            await _close(conn, services, texts, question, focus)
            return
        way, back = await _back_line(conn, module, focus, texts)
        outcome = back if screen else f"{texts[STEP_DROPPED]} {back}"
        text = texts[QUESTION_CLOSED].format(outcome=outcome)
        buttons = fit_buttons(way.buttons)
        await queue_message(
            conn, to, fit(f"{area}\n{text}", buttons), rule_id=QUESTION_CLOSED, buttons=buttons
        )
        await (store.clear_screen if screen else store.close_focus)(conn, profile_id)
        return
    warning = min(gaps, _CLOSE_GAPS - 1)
    rule = STEP_REMINDER if warning == 1 else STEP_LAST
    way = await way_back(conn, module, focus, texts)
    text = texts[rule].format(place=way.place, wait=_wait(windows, elapsed))
    buttons = fit_buttons(idle_buttons(texts))
    await queue_message(conn, to, fit(f"{area}\n{text}", buttons), rule_id=rule, buttons=buttons)
    await store.mark_idle_warned(conn, profile_id, warning)
