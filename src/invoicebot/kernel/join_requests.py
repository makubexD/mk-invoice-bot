"""Requests to join: an unknown sender asks, the owner or an admin decides (R-K30 to R-K33).

Store functions take the caller's connection and never commit. A request never holds anything
of the message (R-K31); its name, contact and address are personal data and are never logged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import Button, ChannelName, JoinAsk
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.kernel import store
from invoicebot.kernel.config import JoinLimits
from invoicebot.kernel.context import KernelServices, fit
from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.invoices import touch_window
from invoicebot.store.whatsapp_ids import Binding, bind, binding_of

_ADMIN_MODULE = "admin"
APPROVE_PREFIX = "ad_joinok_"
REJECT_PREFIX = "ad_joinno_"
LATER_PREFIX = "ad_jlater_"
LATER_ANSWER = "AD-883"
_ANSWER = "K-017"
_NO_ACCESS = "K-020"
_NOTICE = "AD-140"
NO_CONTACT = "AD-145"
_APPROVE_TITLE = "AD-143"
_REJECT_TITLE = "AD-144"
_LATER_TITLE = "AD-882"
_CHANNEL_NAMES: dict[ChannelName, str] = {"telegram": "Telegram", "whatsapp": "WhatsApp"}

#: Serializes the check and the insert, so the limits and one request per sender hold.
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('k_join_requests'))"
_PURGE_SQL = "DELETE FROM k_join_requests WHERE rejected_at IS NULL AND expires_at <= now()"
_PURGE_APPROVED_SQL = "DELETE FROM k_join_approved WHERE created_at <= now() - interval '24 hours'"
_PURGE_PRESSES_SQL = "DELETE FROM k_answered_presses WHERE created_at <= now() - interval '24 hours'"
_CLAIM_PRESS_SQL = "INSERT INTO k_answered_presses (press_key) VALUES (%s) ON CONFLICT DO NOTHING RETURNING 1"
#: A waiting request past its expiry is gone for this purpose even before the purge erases it.
_KNOWN_SQL = """
    SELECT 1 FROM k_join_requests
    WHERE sender_keys && %s::text[] AND (rejected_at IS NOT NULL OR expires_at > now())
"""
_COUNTS_SQL = """
    SELECT count(*) FILTER (WHERE rejected_at IS NULL AND expires_at > now()),
        count(*) FILTER (WHERE created_at > now() - interval '24 hours')
            + (SELECT count(*) FROM k_join_approved WHERE created_at > now() - interval '24 hours')
    FROM k_join_requests
"""
_ADD_SQL = """
    INSERT INTO k_join_requests
        (channel, sender_keys, telegram_user_id, whatsapp, user_id, name, contact, expires_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, now() + make_interval(days => %s))
    RETURNING id
"""
_COLUMNS = "id, channel, telegram_user_id, whatsapp, user_id, name, contact, created_at"
_OPEN = "id = %s AND rejected_at IS NULL AND expires_at > now()"
_PENDING_SQL = f"SELECT {_COLUMNS} FROM k_join_requests WHERE {_OPEN} FOR UPDATE"  # noqa: S608  # nosec B608  # constants
_WAITING_SQL = f"""
    SELECT {_COLUMNS} FROM k_join_requests
    WHERE rejected_at IS NULL AND expires_at > now()
    ORDER BY created_at, id
"""  # noqa: S608  # nosec B608  # constants
#: An approval erases the request but keeps when it was made, for the daily limit (R-K32).
_APPROVED_SQL = """
    WITH gone AS (DELETE FROM k_join_requests WHERE id = %s RETURNING created_at)
    INSERT INTO k_join_approved (created_at) SELECT created_at FROM gone
"""
_FORGET_SQL = "DELETE FROM k_join_requests WHERE sender_keys && %s::text[]"
#: A held notice names the sender, so it goes with its request. Its first button carries the id.
_DROP_NOTICES_SQL = """
    DELETE FROM k_held_messages h
    WHERE h.released_at IS NULL AND h.rule_id = %(rule)s AND NOT EXISTS (
        SELECT 1 FROM k_join_requests r
        WHERE r.rejected_at IS NULL AND r.expires_at > now()
          AND h.buttons->0->>'id' = %(prefix)s || r.id::text
    )
"""
_REJECT_SQL = f"""
    UPDATE k_join_requests
    SET rejected_at = now(), decided_by = %s, telegram_user_id = NULL, whatsapp = NULL, user_id = NULL,
        name = NULL, contact = NULL
    WHERE {_OPEN}
    RETURNING 1
"""  # noqa: S608  # nosec B608  # the constant condition above


@dataclass(frozen=True)
class Pending:
    """A request waiting for its decision."""

    id: int
    channel: ChannelName
    telegram_user_id: int | None
    whatsapp: str | None
    user_id: str | None
    name: str
    contact: str
    created_at: datetime


def _admin_on(services: KernelServices) -> bool:
    return any(module.name == _ADMIN_MODULE for module in services.registry.modules)


def no_access_answer(services: KernelServices) -> str | None:
    """What an unknown sender's button press is answered, or None with the admin module off (R-K35)."""
    return services.registry.texts[_NO_ACCESS] if _admin_on(services) else None


async def request(
    conn: AsyncConnection[Any], ask: JoinAsk, *, services: KernelServices, owner: str
) -> str | None:
    """File ``ask`` and tell the owner; return the one answer for the sender, or None to stay silent.

    None when the admin module is off, the sender has no usable address or it is already
    someone's, this sender already asked (or was rejected) or a limit is reached (R-K30, R-K32).
    Does not commit.
    """
    addresses = _addresses(ask)
    if not _admin_on(services) or not addresses or await _address_taken(conn, ask, services.address_taken):
        return None
    keys = [sender_hash(services.code_key, _sender(ask.channel, value)) for value in addresses]
    limits = services.join_limits
    if await _refused(conn, keys, limits):  # the cheap checks, before the global lock and the purge
        return None
    await conn.execute(_LOCK_SQL)
    if await _refused(conn, keys, limits):  # decided again under the lock, which serializes the inserts
        return None
    await purge_expired(conn)
    row = (ask.channel, keys, ask.telegram_user_id, ask.whatsapp, ask.user_id, ask.name, ask.contact)
    cur = await conn.execute(_ADD_SQL, (*row, limits.expire_days))
    added = await cur.fetchone()
    assert added is not None  # noqa: S101  # nosec B101  # RETURNING always gives the inserted row
    await _tell_owner(conn, ask, int(added[0]), services, owner)
    return services.registry.texts[_ANSWER]


async def _refused(conn: AsyncConnection[Any], keys: list[str], limits: JoinLimits) -> bool:
    """Whether the sender already asked (or was rejected) or a limit is reached (R-K30, R-K32)."""
    if await _already_asked(conn, keys):
        return True
    cur = await conn.execute(_COUNTS_SQL)
    waiting, today = await cur.fetchone() or (0, 0)
    return bool(waiting >= limits.max_pending or today >= limits.max_per_day)


async def claim_press(conn: AsyncConnection[Any], services: KernelServices, external_id: str) -> bool:
    """Whether this is the first delivery of an unknown sender's press: only then is it answered (R-K35).

    A Meta redelivery carries the same message id and finds it claimed. Only a keyed digest of the id
    is kept: a WhatsApp message id holds the sender's number. Does not commit.
    """
    cur = await conn.execute(_CLAIM_PRESS_SQL, (sender_hash(services.code_key, f"press:{external_id}"),))
    return await cur.fetchone() is not None


async def _already_asked(conn: AsyncConnection[Any], keys: list[str]) -> bool:
    cur = await conn.execute(_KNOWN_SQL, (keys,))
    return await cur.fetchone() is not None


async def purge_expired(conn: AsyncConnection[Any]) -> None:
    """Erase every waiting request past its expiry, name and address with it (E-D225).

    Also drops the approval times that no longer count (R-K32) and the answered presses of
    over a day ago. Does not commit.
    """
    await conn.execute(_PURGE_SQL)
    await conn.execute(_PURGE_APPROVED_SQL)
    await conn.execute(_PURGE_PRESSES_SQL)
    await _drop_notices(conn)


async def pending(conn: AsyncConnection[Any], request_id: int) -> Pending | None:
    """Lock and return the request while it is still open, else None. Does not commit."""
    async with conn.cursor(row_factory=class_row(Pending)) as cur:
        await cur.execute(_PENDING_SQL, (request_id,))
        return await cur.fetchone()


async def waiting(conn: AsyncConnection[Any]) -> list[Pending]:
    """Every open request, oldest first; the pending limit keeps them few (R-K32). Does not commit."""
    async with conn.cursor(row_factory=class_row(Pending)) as cur:
        await cur.execute(_WAITING_SQL)
        return await cur.fetchall()


def card(
    texts: Mapping[str, str], request_id: int, who: JoinAsk | Pending
) -> tuple[dict[str, str], tuple[Button, ...]]:
    """What AD-140 says about a request, and its "Aprobar", "Rechazar" and "Después" (R-K32, R-K33)."""
    contact = who.contact or texts[NO_CONTACT]
    values = {"name": who.name or contact, "channel": _CHANNEL_NAMES[who.channel], "contact": contact}
    buttons = (
        Button(id=f"{APPROVE_PREFIX}{request_id}", title=texts[_APPROVE_TITLE]),
        Button(id=f"{REJECT_PREFIX}{request_id}", title=texts[_REJECT_TITLE]),
        Button(id=f"{LATER_PREFIX}{request_id}", title=texts[_LATER_TITLE]),
    )
    return values, buttons


async def admit(
    conn: AsyncConnection[Any],
    asked: Pending,
    name: str,
    areas: Iterable[str],
    by: str,
    taken: Callable[[str, str], bool],
) -> store.DbPerson | None:
    """Turn the locked request into a person with ``areas``; None when the address got taken.

    The request goes either way. ``taken`` says whether an address is a profile's. The new
    person's window opens at the time they wrote, so the welcome can be sent free. Does not
    commit (R-K33).
    """
    await conn.execute(_APPROVED_SQL, (asked.id,))
    await _drop_notices(conn)
    if await _address_taken(conn, asked, taken):
        return None
    now = await store.db_now(conn)
    person = await store.add_db_person(
        conn, name, telegram_user_id=asked.telegram_user_id, whatsapp=asked.whatsapp, now=now
    )
    for area in sorted(areas):
        await store.grant(conn, person.profile_id, area, by, now)
    if asked.user_id is not None:
        await bind(conn, Binding(asked.user_id, person.profile_id, asked.whatsapp))
    await touch_window(conn, asked.channel, person.profile_id, asked.created_at)
    return person


async def reject(conn: AsyncConnection[Any], request_id: int, by: str) -> bool:
    """Erase the open request's name and address and keep its digests (R-K33). Does not commit."""
    cur = await conn.execute(_REJECT_SQL, (by, request_id))
    rejected = await cur.fetchone() is not None
    await _drop_notices(conn)
    return rejected


async def forget_senders(
    conn: AsyncConnection[Any],
    senders: Iterable[tuple[ChannelName, str]],
    key_of: Callable[[str], str],
) -> None:
    """Erase every request of these addresses, a rejection included (R-K34). Does not commit.

    ``key_of`` is ``sender_hash`` with the code key.
    """
    keys = [key_of(_sender(channel, value)) for channel, value in senders]
    await conn.execute(_FORGET_SQL, (keys,))
    await _drop_notices(conn)


def _sender(channel: ChannelName, value: str) -> str:
    """What a request's digest is made of."""
    return f"{channel}:{value}"


async def _drop_notices(conn: AsyncConnection[Any]) -> None:
    await conn.execute(_DROP_NOTICES_SQL, {"rule": _NOTICE, "prefix": APPROVE_PREFIX})


def _addresses(ask: JoinAsk) -> list[str]:
    return [str(value) for value in (ask.telegram_user_id, ask.whatsapp, ask.user_id) if value is not None]


async def _address_taken(
    conn: AsyncConnection[Any], who: JoinAsk | Pending, taken: Callable[[str, str], bool]
) -> bool:
    """Whether the address is a profile's or a person's, one who left included."""
    if who.telegram_user_id is not None:
        known = await store.person_by_telegram(conn, who.telegram_user_id)
        return known is not None or taken("telegram", str(who.telegram_user_id))
    if who.whatsapp is not None and await _number_taken(conn, who.whatsapp, taken):
        return True
    held = None if who.user_id is None else await binding_of(conn, who.user_id)
    if held is None:
        return False
    # A learned binding counts only while its number is still someone's (E-D214).
    return held.number is None or await _number_taken(conn, held.number, taken)


async def _number_taken(conn: AsyncConnection[Any], number: str, taken: Callable[[str, str], bool]) -> bool:
    return taken("whatsapp", number) or await store.whatsapp_taken(conn, number)


async def _tell_owner(
    conn: AsyncConnection[Any], ask: JoinAsk, request_id: int, services: KernelServices, owner: str
) -> None:
    """Queue the owner's notice with "Aprobar", "Rechazar" and "Después"; the outbox keeps it free
    (E-D224).
    """
    texts = services.registry.texts
    values, buttons = card(texts, request_id, ask)
    news = texts[_NOTICE].format(**values)
    to = Addressee(services.recipient_channel(owner), owner)
    body = fit(f"{AREA_TITLES[_ADMIN_MODULE]}\n{news}", buttons)
    await queue_message(conn, to, body, rule_id=_NOTICE, buttons=buttons)
