"""Requests to join: an unknown sender asks, the owner or an admin decides (R-K30 to R-K33).

Store functions take the caller's connection and never commit. A request never holds anything
of the message (R-K31); its name, contact and address are personal data and are never logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import Button, ChannelName, JoinAsk
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.kernel import store
from invoicebot.kernel.context import KernelServices, fit
from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.pipeline.outgoing import Addressee, queue_message

_ADMIN_MODULE = "admin"
APPROVE_PREFIX = "ad_joinok_"
REJECT_PREFIX = "ad_joinno_"
_ANSWER = "K-017"
_NOTICE = "AD-140"
_NO_CONTACT = "AD-145"
_APPROVE_TITLE = "AD-143"
_REJECT_TITLE = "AD-144"
_CHANNEL_NAMES: dict[ChannelName, str] = {"telegram": "Telegram", "whatsapp": "WhatsApp"}

#: Serializes the check and the insert, so the limits and one request per sender hold.
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('k_join_requests'))"
_PURGE_SQL = """
    DELETE FROM k_join_requests WHERE rejected_at IS NULL AND created_at <= now() - make_interval(days => %s)
"""
_KNOWN_SQL = "SELECT 1 FROM k_join_requests WHERE sender_keys && %s::text[]"
_COUNTS_SQL = """
    SELECT count(*) FILTER (WHERE rejected_at IS NULL),
        count(*) FILTER (WHERE created_at > now() - interval '24 hours')
    FROM k_join_requests
"""
_ADD_SQL = """
    INSERT INTO k_join_requests (channel, sender_keys, telegram_user_id, whatsapp, user_id, name, contact)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
    RETURNING id
"""
_COLUMNS = "id, channel, telegram_user_id, whatsapp, user_id, name, created_at"
_OPEN = "id = %s AND rejected_at IS NULL AND created_at > now() - make_interval(days => %s)"
_PENDING_SQL = f"SELECT {_COLUMNS} FROM k_join_requests WHERE {_OPEN} FOR UPDATE"  # noqa: S608 - constants
_DELETE_SQL = "DELETE FROM k_join_requests WHERE id = %s"
_REJECT_SQL = f"""
    UPDATE k_join_requests
    SET rejected_at = now(), decided_by = %s, telegram_user_id = NULL, whatsapp = NULL, user_id = NULL,
        name = NULL, contact = NULL
    WHERE {_OPEN}
    RETURNING 1
"""  # noqa: S608 - the constant condition above


@dataclass(frozen=True)
class Pending:
    """A request waiting for its decision."""

    id: int
    channel: ChannelName
    telegram_user_id: int | None
    whatsapp: str | None
    user_id: str | None
    name: str
    created_at: Any


async def request(
    conn: AsyncConnection[Any], ask: JoinAsk, *, services: KernelServices, owner: str
) -> str | None:
    """File ``ask`` and tell the owner; return the one answer for the sender, or None to stay silent.

    None when the admin module is off, the address is already someone's, this sender already asked
    (or was rejected) or a limit is reached (R-K30, R-K32). Does not commit.
    """
    if all(module.name != _ADMIN_MODULE for module in services.registry.modules) or await _address_taken(
        conn, ask, services
    ):
        return None
    keys = [sender_hash(services.code_key, f"{ask.channel}:{value}") for value in _addresses(ask)]
    limits = services.join_limits
    await conn.execute(_LOCK_SQL)
    await conn.execute(_PURGE_SQL, (limits.expire_days,))
    cur = await conn.execute(_KNOWN_SQL, (keys,))
    if await cur.fetchone() is not None:
        return None
    cur = await conn.execute(_COUNTS_SQL)
    waiting, today = await cur.fetchone() or (0, 0)
    if waiting >= limits.max_pending or today >= limits.max_per_day:
        return None
    row = (ask.channel, keys, ask.telegram_user_id, ask.whatsapp, ask.user_id, ask.name, ask.contact)
    cur = await conn.execute(_ADD_SQL, row)
    added = await cur.fetchone()
    assert added is not None  # noqa: S101 - RETURNING always gives the inserted row
    await _tell_owner(conn, ask, int(added[0]), services, owner)
    return services.registry.texts[_ANSWER]


async def pending(conn: AsyncConnection[Any], request_id: int, expire_days: int) -> Pending | None:
    """Lock and return the request while it is still open, else None. Does not commit."""
    async with conn.cursor(row_factory=class_row(Pending)) as cur:
        await cur.execute(_PENDING_SQL, (request_id, expire_days))
        return await cur.fetchone()


async def remove(conn: AsyncConnection[Any], request_id: int) -> None:
    """Drop an approved request: the person now exists. Does not commit."""
    await conn.execute(_DELETE_SQL, (request_id,))


async def reject(conn: AsyncConnection[Any], request_id: int, by: str, expire_days: int) -> bool:
    """Erase the open request's name and address and keep its digests (R-K33). Does not commit."""
    cur = await conn.execute(_REJECT_SQL, (by, request_id, expire_days))
    return await cur.fetchone() is not None


def _addresses(ask: JoinAsk) -> list[str]:
    return [str(value) for value in (ask.telegram_user_id, ask.whatsapp, ask.user_id) if value is not None]


async def _address_taken(conn: AsyncConnection[Any], ask: JoinAsk, services: KernelServices) -> bool:
    """Whether the address is a profile's or a person's, one who left included."""
    if ask.telegram_user_id is not None:
        known = await store.person_by_telegram(conn, ask.telegram_user_id)
        return known is not None or services.address_taken("telegram", str(ask.telegram_user_id))
    if ask.whatsapp is None:
        return False
    return services.address_taken("whatsapp", ask.whatsapp) or await store.whatsapp_taken(conn, ask.whatsapp)


async def _tell_owner(
    conn: AsyncConnection[Any], ask: JoinAsk, request_id: int, services: KernelServices, owner: str
) -> None:
    """Queue the owner's notice with "Aprobar" and "Rechazar"; the outbox keeps it free (E-D224)."""
    texts = services.registry.texts
    contact = ask.contact or texts[_NO_CONTACT]
    news = texts[_NOTICE].format(
        name=ask.name or contact, channel=_CHANNEL_NAMES[ask.channel], contact=contact
    )
    buttons = (
        Button(id=f"{APPROVE_PREFIX}{request_id}", title=texts[_APPROVE_TITLE]),
        Button(id=f"{REJECT_PREFIX}{request_id}", title=texts[_REJECT_TITLE]),
    )
    to = Addressee(services.recipient_channel(owner), owner)
    body = fit(f"{AREA_TITLES[_ADMIN_MODULE]}\n{news}", buttons)
    await queue_message(conn, to, body, rule_id=_NOTICE, buttons=buttons)
