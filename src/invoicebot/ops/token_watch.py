"""The daily token check: catch a dead grant before an invoice meets it (R-6.7, BR-D28).

Each Google and Microsoft account's refresh token is exchanged at its provider's token endpoint,
which costs nothing and touches no file or mail. An account with no token file was never signed in
and is left alone. A refusal tells the admins once per break; a later good check re-arms the
message. A check that could not reach the provider, or that it refused for another reason, asks
for no new sign-in: re-authorizing would not mend it. Three days of those tell the admins once
that the check keeps failing (BR-O08).
"""

import logging
from collections.abc import Callable, Mapping
from typing import Protocol

from invoicebot.auth.msal_cache import AuthRequired, CheckInconclusive
from invoicebot.channels.base import Button
from invoicebot.config.models import Profile
from invoicebot.logging import error_where
from invoicebot.pipeline.outgoing import queue_admin_alert
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.sinks.google_api import GoogleError, GoogleTransient
from invoicebot.store.db import Pool
from invoicebot.store.token_checks import Provider, record_inconclusive, record_ok, record_refused

logger = logging.getLogger(__name__)


class TokenChecksFailed(RuntimeError):
    """At least one account's check raised something unexpected; the other accounts were still checked."""


#: The rule of the admins' message (BR-D28).
RULE_GRANT_REFUSED = "BR-D28"
#: The rule of a task that keeps failing (BR-O08).
RULE_CHECK_STUCK = "BR-O08"


class CheckedToken(Protocol):
    """One account's stored grant."""

    def is_signed_in(self) -> bool:
        """Return whether the account has a token file."""

    async def check(self) -> None:
        """Refresh the grant now.

        Raises ``AuthRequired`` when the provider refuses it, and ``CheckInconclusive``,
        ``GoogleTransient`` or ``GoogleError`` when there is no such answer.
        """


async def watch_tokens(
    pool: Pool,
    profiles: Mapping[str, Profile],
    tokens: Mapping[str, CheckedToken],
    connect: Callable[[str], Button] | None,
    *,
    provider: Provider,
) -> None:
    """Check every signed-in account's token; trouble with one never stops the next (R-6.7).

    A database failure ends the day's run: the daily claim stays and ``run_due`` logs it.
    An unexpected failure of one account is logged, the others are still checked, and the run then raises
    :class:`TokenChecksFailed` so ``run_due`` tells the admins (BR-O06).
    ``connect`` builds the account's "Conectar" button (R-K42); None when there is no chat sign-in.
    """
    name = provider.capitalize()
    failed = 0
    for account, account_tokens in tokens.items():
        if not account_tokens.is_signed_in():
            logger.debug("%s token check skipped for %s: never signed in", name, account)
            continue
        try:
            await account_tokens.check()
        except AuthRequired:
            await _tell_once(pool, profiles, provider, account, connect)
        except (GoogleTransient, GoogleError, CheckInconclusive) as err:
            cause = err.cause if isinstance(err, CheckInconclusive) else type(err).__name__
            logger.warning("%s token check of %s was inconclusive (%s)", name, account, cause)
            await _tell_stuck(pool, profiles, provider, account)
        except Exception as err:  # an unexpected failure of one account must not skip the next (R-6.7)
            logger.error(
                "%s token check of %s failed: %s at %s", name, account, type(err).__name__, error_where(err)
            )
            failed += 1
        else:
            async with pool.connection() as conn, conn.transaction():
                await record_ok(conn, account, provider)
    if failed:
        raise TokenChecksFailed(f"{failed} {name} token checks failed")


async def _tell_once(
    pool: Pool,
    profiles: Mapping[str, Profile],
    provider: Provider,
    account: str,
    connect: Callable[[str], Button] | None,
) -> None:
    """Queue BR-D28 unless the admins already know of this break; stamp and queue together."""
    async with pool.connection() as conn, conn.transaction():
        if await record_refused(conn, account, provider):
            text = MESSAGES[RULE_GRANT_REFUSED].format(provider=provider.capitalize(), account=account)
            buttons = () if connect is None else (connect(account),)
            await queue_admin_alert(conn, profiles, RULE_GRANT_REFUSED, text, buttons=buttons)


async def _tell_stuck(pool: Pool, profiles: Mapping[str, Profile], provider: Provider, account: str) -> None:
    """Queue BR-O08 once a check has had no answer for days; stamp and queue together."""
    async with pool.connection() as conn, conn.transaction():
        if (days := await record_inconclusive(conn, account, provider)) is not None:
            task = f"{provider.capitalize()} ({account})"
            text = MESSAGES[RULE_CHECK_STUCK].format(task=task, n=days)
            await queue_admin_alert(conn, profiles, RULE_CHECK_STUCK, text)
