"""What the daily Google token check found for each account (R-6.7).

Two ``ops_state`` stamps per account, both on the database clock: the last time its refresh
token was accepted, and the last time the admins were told it was refused. The admins are told
once per break: a later success is newer than the telling, which re-arms it.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.store.ops_state import last, stamp

_OK_PREFIX = "google_token_ok:"
_TOLD_PREFIX = "google_token_told:"


@dataclass(frozen=True)
class TokenState:
    """One account's token as the daily check last saw it."""

    checked_ok_at: datetime | None
    needs_reauthorization: bool


async def record_ok(conn: AsyncConnection[Any], account: str) -> None:
    """Stamp the moment ``account``'s refresh token was accepted. Does not commit."""
    await stamp(conn, _OK_PREFIX + account)


async def record_refused(conn: AsyncConnection[Any], account: str) -> bool:
    """Stamp the telling of a refusal and return whether this break is new (R-6.7).

    False when the admins were already told and no success came since. Does not commit.
    """
    state = await token_state(conn, account)
    if state.needs_reauthorization:
        return False
    await stamp(conn, _TOLD_PREFIX + account)
    return True


async def token_state(conn: AsyncConnection[Any], account: str) -> TokenState:
    """Return what the daily check last found for ``account``; nothing is known before its first run."""
    ok_at = await last(conn, _OK_PREFIX + account)
    told_at = await last(conn, _TOLD_PREFIX + account)
    return TokenState(ok_at, told_at is not None and (ok_at is None or told_at > ok_at))
