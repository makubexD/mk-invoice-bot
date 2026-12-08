"""Module messages WhatsApp cannot take yet: kept, announced once, released when the person writes (R-Q8).

The transport decides at send time what to hold, so a window that closes after queueing is covered (E-D214).
"""

from __future__ import annotations

from collections.abc import Container
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.channels.base import Button, InboundMessage, OutboundMessage
from invoicebot.channels.whatsapp.transport import Held, Window
from invoicebot.kernel import store
from invoicebot.kernel.config import NoticeTemplate
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.db import Pool
from invoicebot.store.invoices import last_inbound_at, touch_window, window_open

#: The payload of the template's "Ver avisos" quick reply: the press only has to release.
NOTICES_PRESS = "k_avisos"
_CHANNEL: Final = "whatsapp"


class HeldMessages:
    """The ``Holder`` of the WhatsApp transport, over ``k_held_messages`` and ``k_held_template``."""

    button_id = NOTICES_PRESS

    def __init__(self, pool: Pool, text_ids: Container[str], template: NoticeTemplate) -> None:
        """``text_ids`` are the ERP catalogs' ids: only a message sent under one of them is held."""
        self._pool = pool
        self._text_ids = text_ids
        self.template_name = template.name
        self.template_language = template.language

    def covers(self, message: OutboundMessage) -> bool:
        """Whether the message is a module's; capture keeps its own templates (BR-S04)."""
        return message.rule_id is not None and message.rule_id in self._text_ids

    async def window(self, recipient: str) -> Window:
        """Return whether the person's window is open and when they last wrote."""
        async with self._pool.connection() as conn:
            return Window(
                await window_open(conn, _CHANNEL, recipient),
                await last_inbound_at(conn, _CHANNEL, recipient),
            )

    async def lookup(self, outbox_id: int) -> Held | None:
        """Return what is left to do for a held row, or None when the row was never held."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT m.released_at IS NOT NULL OR t.profile_id IS NOT NULL "
                "FROM k_held_messages m LEFT JOIN k_held_template t USING (profile_id) "
                "WHERE m.outbox_id = %s",
                (outbox_id,),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        return Held.DONE if row[0] else Held.ANNOUNCE

    async def hold(
        self, outbox_id: int, recipient: str, message: OutboundMessage, seen: datetime | None
    ) -> bool:
        """Keep the message, unless the person wrote after ``seen``; return whether it was kept."""
        async with self._pool.connection() as conn, conn.transaction():
            await _lock(conn, recipient)
            if await last_inbound_at(conn, _CHANNEL, recipient) != seen:
                return False
            buttons = [button.model_dump(mode="json") for button in message.buttons]
            await conn.execute(
                "INSERT INTO k_held_messages (outbox_id, profile_id, body, buttons, rule_id) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (outbox_id) DO NOTHING",
                (outbox_id, recipient, message.text, Jsonb(buttons), message.rule_id),
            )
        return True

    async def announced(self, recipient: str) -> None:
        """Record that Meta accepted the template, while something still waits for this person."""
        async with self._pool.connection() as conn, conn.transaction():
            await _lock(conn, recipient)
            await conn.execute(
                "INSERT INTO k_held_template (profile_id) SELECT %s WHERE EXISTS "
                "(SELECT 1 FROM k_held_messages WHERE profile_id = %s AND released_at IS NULL) "
                "ON CONFLICT (profile_id) DO NOTHING",
                (recipient, recipient),
            )


async def release(conn: AsyncConnection[Any], message: InboundMessage) -> None:
    """On a WhatsApp message, open the person's window and queue what was held, oldest first (R-Q8).

    One transaction of its own, before the message is handled, so the held messages go out first.
    """
    if message.channel != _CHANNEL:
        return
    async with conn.transaction():
        await _lock(conn, message.profile_id)
        await touch_window(conn, _CHANNEL, message.profile_id, message.received_at)
        if not await window_open(conn, _CHANNEL, message.profile_id):
            return  # a late redelivery of an old message opens nothing
        cur = await conn.execute(
            "WITH freed AS (UPDATE k_held_messages SET released_at = now() "
            "WHERE profile_id = %s AND released_at IS NULL RETURNING id, body, buttons, rule_id) "
            "SELECT body, buttons, rule_id FROM freed ORDER BY id",
            (message.profile_id,),
        )
        for body, buttons, rule_id in await cur.fetchall():
            await queue_message(
                conn,
                Addressee(_CHANNEL, message.profile_id),
                body,
                rule_id=rule_id,
                buttons=[Button.model_validate(button) for button in buttons],
            )
        await conn.execute("DELETE FROM k_held_template WHERE profile_id = %s", (message.profile_id,))


async def _lock(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Take the person's lock, the same one the front door takes for their messages."""
    await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
