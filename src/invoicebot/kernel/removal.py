"""Removing a person added in chat: their access and addresses go, their records stay (R-K34).

Functions take the caller's connection and never commit.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import ChannelName
from invoicebot.kernel import join_requests, store
from invoicebot.store import whatsapp_ids

_PERSON_SQL = """
    SELECT telegram_user_id, whatsapp FROM k_people WHERE profile_id = %s AND source = 'db' AND active
"""
# An address held by someone who left counts as taken, so it is cleared for them to come back (E-D440).
_DEACTIVATE_SQL = """
    UPDATE k_people SET active = false, telegram_user_id = NULL, whatsapp = NULL WHERE profile_id = %s
"""
_END_COVERS_OF_THEIR_WORK_SQL = """
    UPDATE k_grants SET ends_at = %(now)s
    WHERE covers_profile_id = %(profile_id)s AND ends_at > %(now)s
    RETURNING profile_id
"""
_DROP_GRANTS_SQL = "DELETE FROM k_grants WHERE profile_id = %s"


async def removable(conn: AsyncConnection[Any], profile_id: str) -> bool:
    """Whether ``profile_id`` is an active person added in chat, never a config profile."""
    cur = await conn.execute(_PERSON_SQL, (profile_id,))
    return await cur.fetchone() is not None


async def remove(
    conn: AsyncConnection[Any], profile_id: str, now: datetime, key_of: Callable[[str], str]
) -> tuple[str, ...] | None:
    """Remove the person and return who was covering their work, or None when there is nobody to remove.

    ``key_of`` is the digest a request to join uses, so an old rejection of
    their address does not silence them. The in-memory senders are the caller's to update.
    """
    cur = await conn.execute(f"{_PERSON_SQL} FOR UPDATE", (profile_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    telegram_user_id, number = row
    # Codes end first: a redemption under way commits its binding before the forget below.
    await store.end_link_codes(conn, profile_id, now)
    user_ids = await whatsapp_ids.forget(conn, profile_id)
    await conn.execute(_DEACTIVATE_SQL, (profile_id,))
    cur = await conn.execute(_END_COVERS_OF_THEIR_WORK_SQL, {"profile_id": profile_id, "now": now})
    holders = tuple(sorted({str(holder) for (holder,) in await cur.fetchall()}))
    await conn.execute(_DROP_GRANTS_SQL, (profile_id,))
    await store.close_focus(conn, profile_id)
    senders: list[tuple[ChannelName, str]] = [
        ("whatsapp", value) for value in (number, *user_ids) if value is not None
    ]
    if telegram_user_id is not None:
        senders.append(("telegram", str(telegram_user_id)))
    await join_requests.forget_senders(conn, senders, key_of)
    return holders
