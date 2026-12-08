"""Which profile each WhatsApp business-scoped user id belongs to (R-1.9, E-D214).

Store functions take the caller's connection and never commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

_ALL_SQL = "SELECT user_id, profile_id, number FROM whatsapp_user_ids"
_DROP_OTHERS_SQL = "DELETE FROM whatsapp_user_ids WHERE profile_id = %s AND user_id <> %s"
_BIND_SQL = """
    INSERT INTO whatsapp_user_ids (user_id, profile_id, number) VALUES (%s, %s, %s)
    ON CONFLICT (user_id) DO UPDATE
    SET profile_id = excluded.profile_id, number = excluded.number, linked_at = now()
"""
_ONE_SQL = "SELECT user_id, profile_id, number FROM whatsapp_user_ids WHERE user_id = %s"
_UNLINK_SQL = "DELETE FROM whatsapp_user_ids WHERE profile_id = %s AND number IS NULL"
_UNNUMBERED_SQL = "SELECT user_id FROM whatsapp_user_ids WHERE profile_id = %s AND number IS NULL"
_FORGET_SQL = "DELETE FROM whatsapp_user_ids WHERE profile_id = %s RETURNING user_id"


@dataclass(frozen=True)
class Binding:
    """A user id's profile; ``number`` is the phone it was learned with, None when linked by a code."""

    user_id: str
    profile_id: str
    number: str | None = None


async def all_bindings(conn: AsyncConnection[Any]) -> dict[str, Binding]:
    """Return every binding by user id: one row per person of a small team. Does not commit."""
    cur = await conn.execute(_ALL_SQL)
    return {row[0]: Binding(*row) for row in await cur.fetchall()}


async def binding_of(conn: AsyncConnection[Any], user_id: str) -> Binding | None:
    """Return the binding of this user id, or None. Does not commit."""
    cur = await conn.execute(_ONE_SQL, (user_id,))
    row = await cur.fetchone()
    return None if row is None else Binding(*row)


async def bind(conn: AsyncConnection[Any], binding: Binding) -> None:
    """Give the profile this user id and no other, taking the id from any previous profile.

    Does not commit.
    """
    await conn.execute(_DROP_OTHERS_SQL, (binding.profile_id, binding.user_id))
    await conn.execute(_BIND_SQL, (binding.user_id, binding.profile_id, binding.number))


async def unnumbered_user_id(conn: AsyncConnection[Any], profile_id: str) -> str | None:
    """Return the code-linked user id of ``profile_id``, or None. Does not commit.

    A learned binding is left out: its phone is the address, and one that no longer is the
    person's must not be written to.
    """
    cur = await conn.execute(_UNNUMBERED_SQL, (profile_id,))
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def unlink(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Forget the code-linked user id of ``profile_id`` (R-K29). Does not commit.

    A learned binding stays: its phone is how the person is known, and the next message
    would learn it again.
    """
    await conn.execute(_UNLINK_SQL, (profile_id,))


async def forget(conn: AsyncConnection[Any], profile_id: str) -> list[str]:
    """Delete every binding of ``profile_id``, learned ones too, and return their user ids (R-K34).

    Does not commit.
    """
    cur = await conn.execute(_FORGET_SQL, (profile_id,))
    return [str(row[0]) for row in await cur.fetchall()]
