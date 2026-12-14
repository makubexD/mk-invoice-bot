"""The chat's pending Google sign-ins: one row per link, redeemed once (R-K42, E-D696).

The state travels in the link and comes back on the public callback; only its hash is stored. Times
come from the database clock. Nothing here commits: the caller owns the transaction.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

#: Random bytes of a state.
_STATE_BYTES = 32
#: What :func:`create` returns: ``_STATE_BYTES`` in unpadded base64url.
_STATE_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")
#: How long a link works, in minutes (mock-up 2); the texts say the same.
LIFETIME_MINUTES = 10
#: How long a row is kept, so a late press of an old link can still be told it expired.
_KEEP_DAYS = 1


@dataclass(frozen=True)
class SignInRequest:
    """One asked sign-in: the account, what it needs, its PKCE verifier and who asked."""

    account: str
    scopes: tuple[str, ...]
    verifier: str
    channel: str
    recipient: str


@dataclass(frozen=True)
class Redeemed:
    """A row just used up; ``expired`` says the link came back too late."""

    request: SignInRequest
    expired: bool


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


async def create(conn: AsyncConnection[Any], request: SignInRequest) -> str:
    """Store ``request`` and return the new state that redeems it once."""
    state = secrets.token_urlsafe(_STATE_BYTES)
    await conn.execute(
        "INSERT INTO google_signin (state_hash, account, scopes, verifier, channel, recipient, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(mins => %s))",
        (
            _digest(state),
            request.account,
            list(request.scopes),
            request.verifier,
            request.channel,
            request.recipient,
            LIFETIME_MINUTES,
        ),
    )
    return state


def is_state(value: str) -> bool:
    """Whether ``value`` could be a state at all, so junk is refused without a query."""
    return _STATE_SHAPE.fullmatch(value) is not None


async def redeem(conn: AsyncConnection[Any], state: str) -> Redeemed | None:
    """Use up the request of ``state``; None when it is unknown or already used."""
    cur = await conn.execute(
        "UPDATE google_signin SET used_at = now() WHERE state_hash = %s AND used_at IS NULL "
        "RETURNING account, scopes, verifier, channel, recipient, expires_at <= now()",
        (_digest(state),),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    account, scopes, verifier, channel, recipient, expired = row
    return Redeemed(SignInRequest(account, tuple(scopes), verifier, channel, recipient), bool(expired))


async def purge(conn: AsyncConnection[Any]) -> None:
    """Delete the rows older than a day."""
    await conn.execute(
        "DELETE FROM google_signin WHERE created_at < now() - make_interval(days => %s)", (_KEEP_DAYS,)
    )
