"""What happens when Google sends a chat sign-in back to the bot (R-K42, R-6.4, R-6.5).

The one-use state is redeemed first, in its own transaction, so no transaction is open while Google
is asked. Whoever asked gets one message naming the outcome. Logs hold the account and an outcome
word only: never the code, the state, a token or an address.
"""

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

import httpx
import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.auth.google_consent import consent_url, pkce_challenge
from invoicebot.auth.google_oauth import (
    GoogleTokens,
    NoGrant,
    OAuthClient,
    SignIn,
    SignInError,
    WrongAccount,
    exchange_sign_in,
    save_refresh_token,
)
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    DRIVE_READ_SCOPE,
    DRIVE_SCOPE,
    IDENTITY_SCOPES,
    google_token_path,
)
from invoicebot.kernel.module_control import GoogleState
from invoicebot.pipeline.pending_auth import GOOGLE
from invoicebot.pipeline.resume import resume_waiting
from invoicebot.sinks.google_api import GoogleError, GoogleTransient
from invoicebot.store import google_signin

logger = logging.getLogger(__name__)

#: How long a callback waits for its turn to look its state up, in seconds.
_TURN_S = 1.0


class Outcome(Enum):
    """How a callback ended; the route gives each one its page."""

    CONNECTED = "connected"
    UNUSABLE = "unusable"
    #: Too many callbacks at once; the link is not used up.
    BUSY = "busy"
    EXPIRED = "expired"
    DENIED = "denied"
    WRONG_ACCOUNT = "wrong_account"
    NO_GRANT = "no_grant"
    FAILED = "failed"


#: The message whoever asked gets; an unusable link has nobody to tell.
_TEXTS = {
    Outcome.CONNECTED: "AD-802",
    Outcome.EXPIRED: "AD-803",
    Outcome.DENIED: "AD-804",
    Outcome.WRONG_ACCOUNT: "AD-805",
    Outcome.NO_GRANT: "AD-806",
    Outcome.FAILED: "AD-807",
}


class Say(Protocol):
    """Queue the editable text ``text_id`` to one person, in the caller's transaction.

    ``connect`` names the account of a "Conectar" button to add; None adds no button.
    """

    async def __call__(
        self,
        conn: AsyncConnection[Any],
        channel: str,
        recipient: str,
        text_id: str,
        connect: str | None,
        **values: object,
    ) -> None:
        """Queue the message."""


@dataclass(frozen=True)
class ChatSignIn:
    """What a callback needs: the Web client, the pinned mailboxes and where tokens are kept."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    http: httpx.AsyncClient
    web: OAuthClient
    pinned: Mapping[str, str]
    redirect_uri: str
    data_dir: Path
    identity: pyrage.x25519.Identity
    say: Say
    #: Anyone can call the callback, so lookups take turns and hold one pool connection at most.
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)


async def finish(deps: ChatSignIn, state: str, code: str, error: str) -> Outcome:
    """Redeem ``state`` once, swap ``code`` for the account's token and tell who asked.

    ``code`` and ``error`` are empty when Google did not send them.
    """
    if not google_signin.is_state(state):
        return Outcome.UNUSABLE
    try:
        async with asyncio.timeout(_TURN_S):
            await deps.turn.acquire()
    except TimeoutError:
        return Outcome.BUSY
    try:
        async with deps.pool.connection() as conn, conn.transaction():
            found = await google_signin.redeem(conn, state)
    finally:
        deps.turn.release()
    if found is None:
        return Outcome.UNUSABLE
    request = found.request
    if found.expired:
        outcome = Outcome.EXPIRED
    elif error:
        outcome = Outcome.DENIED
    else:
        outcome = await _exchange(deps, request, code)
    logger.info("chat sign-in of %s: %s", request.account, outcome.value)
    async with deps.pool.connection() as conn, conn.transaction():
        await _report(deps, conn, request, outcome)
    return outcome


async def _exchange(deps: ChatSignIn, request: google_signin.SignInRequest, code: str) -> Outcome:
    if not code or request.account not in deps.pinned:
        return Outcome.FAILED
    sign_in = SignIn(request.account, request.scopes, deps.pinned, deps.redirect_uri, request.verifier)
    try:
        token = await exchange_sign_in(deps.http, deps.web, code, sign_in)
        path = google_token_path(deps.data_dir, request.account)
        save_refresh_token(path, deps.identity, token, web=True)
    except WrongAccount:
        return Outcome.WRONG_ACCOUNT
    except NoGrant:
        return Outcome.NO_GRANT
    except (SignInError, httpx.HTTPError, OSError) as err:
        logger.warning("chat sign-in of %s failed: %s", request.account, type(err).__name__)
        return Outcome.FAILED
    return Outcome.CONNECTED


async def _report(
    deps: ChatSignIn, conn: AsyncConnection[Any], request: google_signin.SignInRequest, outcome: Outcome
) -> None:
    """Resume what waited for the token and queue the message, in one transaction (BR-D01)."""
    account = request.account
    values: dict[str, object] = {"google": account, "mailbox": deps.pinned.get(account, "")}
    if outcome is Outcome.CONNECTED:
        resumes = DRIVE_FILE_SCOPE in request.scopes
        values["count"] = await resume_waiting(conn, GOOGLE, account) if resumes else 0
    connect = None if outcome is Outcome.CONNECTED else account
    await deps.say(conn, request.channel, request.recipient, _TEXTS[outcome], connect, **values)


async def account_state(tokens: GoogleTokens, needed: Sequence[str]) -> GoogleState:
    """Ask Google whether ``tokens``' grant works and covers the ``needed`` scopes (R-K44)."""
    if not tokens.is_signed_in():
        return GoogleState.SIGNED_OUT
    try:
        await tokens.check()
    except AuthRequired:
        return GoogleState.SIGNED_OUT
    except (GoogleTransient, GoogleError) as err:
        logger.warning("Google permission check was inconclusive (%s)", type(err).__name__)
        return GoogleState.UNKNOWN
    granted = tokens.granted_scopes
    if granted is None:  # Google listed none, so there is nothing to compare
        return GoogleState.OK
    missing = set(needed) - set(IDENTITY_SCOPES) - granted
    if DRIVE_SCOPE in granted:  # the whole Drive covers its narrower scopes
        missing -= {DRIVE_FILE_SCOPE, DRIVE_READ_SCOPE}
    return GoogleState.MISSING if missing else GoogleState.OK


async def consent_link(
    conn: AsyncConnection[Any],
    client_id: str,
    redirect_uri: str,
    wanted: google_signin.SignInRequest,
    mailbox: str,
) -> str:
    """Store ``wanted`` and return the address that grants it, offering ``mailbox`` first (R-K42).

    The verifier of ``wanted`` comes from :func:`pkce_pair`; its challenge is derived again here.
    """
    state = await google_signin.create(conn, wanted)
    return consent_url(
        client_id,
        redirect_uri,
        wanted.scopes,
        state,
        pkce_challenge(wanted.verifier),
        login_hint=mailbox,
    )
