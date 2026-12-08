"""WhatsApp's 24-hour window for ERP: release on a message, and the notice template (R-Q8, E-D220).

What is held, and where, is :mod:`invoicebot.queue.held`'s job.
"""

from __future__ import annotations

from collections.abc import Container, Sequence
from functools import partial
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.config.models import HeldNotices
from invoicebot.kernel import texts_es
from invoicebot.kernel.config import NoticeTemplate
from invoicebot.kernel.summary import may_still_read
from invoicebot.queue import held
from invoicebot.store.db import Pool
from invoicebot.store.invoices import touch_window, window_open

#: The payload of the template's "Ver avisos" quick reply: the press only has to release.
NOTICES_PRESS = "k_avisos"
CHANNEL: Final = "whatsapp"
#: What only the person's own message releases, after ``release`` has checked it (E-D276).
CHECKED_ON_RELEASE: Final = (texts_es.SUMMARY_TEXT,)


class HeldNotice:
    """The ``Notice`` of the WhatsApp transport: one "Ver avisos" template until the person writes."""

    button_id = NOTICES_PRESS

    def __init__(self, pool: Pool, text_ids: Container[str], template: NoticeTemplate) -> None:
        """``text_ids`` are the ERP catalogs' ids: only a message under one of them is announced."""
        self._pool = pool
        self._text_ids = text_ids
        self.template_name = template.name
        self.template_language = template.language

    def covers(self, message: OutboundMessage) -> bool:
        """Whether the message is a module's; capture keeps its own templates (BR-S04)."""
        return message.rule_id is not None and message.rule_id in self._text_ids

    async def due(self, recipient: str) -> bool:
        """Whether the person has not been told since they last wrote."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM k_held_template t "
                "LEFT JOIN channel_windows w ON w.channel = %s AND w.recipient = t.profile_id "
                "WHERE t.profile_id = %s AND t.sent_at > coalesce(w.last_inbound_at, '-infinity')",
                (CHANNEL, recipient),
            )
            return await cur.fetchone() is None

    async def announced(self, recipient: str) -> None:
        """Remember that Meta accepted the template for this person."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO k_held_template (profile_id) VALUES (%s) "
                "ON CONFLICT (profile_id) DO UPDATE SET sent_at = now()",
                (recipient,),
            )


async def release(
    conn: AsyncConnection[Any],
    message: InboundMessage,
    limits: HeldNotices,
    areas: frozenset[str],
    refused: Sequence[str],
) -> None:
    """On a WhatsApp message, open the person's window and queue what was held, oldest first (R-Q8).

    One transaction of its own, before the message is handled, so the held messages go out first.
    ``areas`` are the ones the person holds now. What is held under a ``refused`` text id prefix is for
    an area they lost, and so is a daily summary that speaks of one (E-D276): both are dropped.
    """
    if message.channel != CHANNEL:
        return
    async with conn.transaction():
        await touch_window(conn, CHANNEL, message.profile_id, message.received_at)
        if await window_open(conn, CHANNEL, message.profile_id):  # not a late redelivery
            await held.give_up(conn, message.profile_id, refused, held.AREA_LOST)
            keeps = partial(may_still_read, role=message.sender_role, areas=areas)
            await held.give_up_unless(conn, message.profile_id, texts_es.SUMMARY_TEXT, keeps, held.AREA_LOST)
            await held.release(conn, limits, message.profile_id)
