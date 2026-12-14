"""What happens when Google sends a chat sign-in back to the bot (R-K42, R-6.4, R-6.5).

The one-use state is redeemed first, in its own transaction, so no transaction is open while Google
is asked. Whoever asked gets one message naming the outcome. Logs hold the account and an outcome
word only: never the code, the state, a token or an address.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

import httpx
import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.auth.google_oauth import (
    NoGrant,
    OAuthClient,
    SignIn,
    SignInError,
    WrongAccount,
    exchange_sign_in,
    save_refresh_token,
)
from invoicebot.auth.providers import DRIVE_FILE_SCOPE, google_token_path
from invoicebot.channels.base import Button
from invoicebot.pipeline.pending_auth import GOOGLE
from invoicebot.pipeline.resume import resume_waiting
from invoicebot.store import google_signin

logger = logging.getLogger(__name__)

#: The admin's button that asks for a new link to one account; the account name follows.
CONNECT_PREFIX = "ad_g_connect_"
#: The label of that button.
CONNECT_LABEL = "AD-808"


class Outcome(Enum):
    """How a callback ended; the route gives each one its page."""

    CONNECTED = "connected"
    UNUSABLE = "unusable"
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


async def finish(deps: ChatSignIn, state: str, code: str, error: str) -> Outcome:
    """Redeem ``state`` once, swap ``code`` for the account's token and tell who asked.

    ``code`` and ``error`` are empty when Google did not send them.
    """
    async with deps.pool.connection() as conn, conn.transaction():
        found = await google_signin.redeem(conn, state) if state else None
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


def connect_button(account: str, label: str) -> Button:
    """The "Conectar" button of ``account``, with ``label`` already filled in."""
    return Button(id=f"{CONNECT_PREFIX}{account}", title=label)
