"""The two buttons of every idle warning, "Sigo aquí" and "Necesito más tiempo" (R-K47).

The kernel answers them for any module. A press stores itself once, under the person's lock, and either
restarts the idle clock (the second one holding it first) or says the conversation was closed.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.context import fit, heading
from invoicebot.kernel.registry import PARKED_STEP, PRESS_IDLE_HERE, PRESS_IDLE_MORE, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.texts_es import (
    BUTTON_IDLE_HERE,
    BUTTON_IDLE_MORE,
    IDLE_HERE_ACK,
    IDLE_MORE_ACK,
    IDLE_STALE,
)
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound


def minutes_phrase(minutes: int) -> str:
    """ "1 minuto" or "N minutos": the one wording of a time in the idle messages."""
    return f"{minutes} minuto" if minutes == 1 else f"{minutes} minutos"


def idle_buttons(texts: LiveTexts) -> tuple[Button, ...]:
    """The two buttons every warning carries."""
    return (
        Button(id=PRESS_IDLE_HERE, title=texts[BUTTON_IDLE_HERE]),
        Button(id=PRESS_IDLE_MORE, title=texts[BUTTON_IDLE_MORE]),
    )


async def answer(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    registry: Registry,
    texts: LiveTexts,
    *,
    focus_timeout: timedelta,
    more_minutes: int,
) -> None:
    """Restart the idle clock for the person, or say the conversation is already closed (R-K47).

    The press is stale, and changes nothing, when the focus (or the screen the person left open) is gone or
    older than the focus timeout, so a button of an old warning never brings a conversation back.
    """
    async with conn.transaction():
        await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        if not await store_inbound(conn, msg):
            return  # a redelivery of the press acts once
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        to = Addressee(msg.channel, msg.profile_id)
        focus = await store.get_focus(conn, msg.profile_id) or await store.get_screen(conn, msg.profile_id)
        if (
            focus is None
            or focus.step == PARKED_STEP
            or not registry.has(focus.module)
            or msg.received_at - focus.last_activity_at > focus_timeout
        ):
            await queue_message(conn, to, fit(texts[IDLE_STALE], ()), rule_id=IDLE_STALE)
            return
        more = msg.button_id == PRESS_IDLE_MORE
        await store.restart_clock(conn, msg.profile_id, more_minutes if more else 0)
        rule = IDLE_MORE_ACK if more else IDLE_HERE_ACK
        text = texts[rule].format(more=minutes_phrase(more_minutes))
        shown = f"{heading(registry.by_name(focus.module).area)}\n{text}"
        await queue_message(conn, to, fit(shown, ()), rule_id=rule)
