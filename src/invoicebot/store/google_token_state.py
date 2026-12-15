"""What the daily Google token check found for each account (R-6.7).

``ops_state`` stamps per account, all on the database clock: the last time its refresh token was
accepted, the last time the admins were told it was refused, and, for checks that reach no answer,
when a run of them began, the latest one and when the admins were told. The admins are told once
per break: a later success is newer than the telling, which re-arms it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from invoicebot.store.ops_state import last, stamp

_OK_PREFIX = "google_token_ok:"
_TOLD_PREFIX = "google_token_told:"
_UNSURE_PREFIX = "google_token_unsure_since:"
_UNSURE_TOLD_PREFIX = "google_token_unsure_told:"
_UNSURE_LAST_PREFIX = "google_token_unsure_last:"
#: Past this between two checks with no answer they are not in a row: the bot was off.
_UNSURE_GAP = timedelta(hours=36)
#: The daily checks in a row with no answer before the admins are told.
_UNSURE_CHECKS = 3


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


async def record_inconclusive(conn: AsyncConnection[Any], account: str) -> int | None:
    """Note a check with no answer; return how many daily checks in a row when that is to be told.

    None before the third day, once told, and while a refusal already stands. Does not commit.
    """
    state = await token_state(conn, account)
    if state.needs_reauthorization:
        return None
    since = await last(conn, _UNSURE_PREFIX + account)
    previous = await last(conn, _UNSURE_LAST_PREFIX + account)
    await stamp(conn, _UNSURE_LAST_PREFIX + account)
    row = await (await conn.execute("SELECT now()")).fetchone()
    if row is None:
        raise RuntimeError("SELECT now() yielded no row")
    answered = since is not None and state.checked_ok_at is not None and state.checked_ok_at > since
    if since is None or previous is None or answered or row[0] - previous > _UNSURE_GAP:
        await stamp(conn, _UNSURE_PREFIX + account)
        return None
    told_at = await last(conn, _UNSURE_TOLD_PREFIX + account)
    if told_at is not None and told_at > since:
        return None
    # Rounded: a daily run a few seconds early is still the next day's check.
    days: int = round((row[0] - since) / timedelta(days=1)) + 1
    if days < _UNSURE_CHECKS:
        return None
    await stamp(conn, _UNSURE_TOLD_PREFIX + account)
    return days


async def token_state(conn: AsyncConnection[Any], account: str) -> TokenState:
    """Return what the daily check last found for ``account``; nothing is known before its first run."""
    ok_at = await last(conn, _OK_PREFIX + account)
    told_at = await last(conn, _TOLD_PREFIX + account)
    return TokenState(ok_at, told_at is not None and (ok_at is None or told_at > ok_at))
