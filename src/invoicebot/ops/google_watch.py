"""The daily Google token check: catch a dead grant before an invoice meets it (R-6.7, BR-D28).

Each account's refresh token is exchanged at Google's token endpoint, which costs nothing and
touches neither Drive nor Gmail. An account with no token file was never signed in and is left
alone. A refusal tells the admins once per break; a later good check re-arms the message.
A check that could not reach Google, or that Google refused for another reason, says nothing
and stamps nothing: re-authorizing would not mend it.
"""

import logging
from collections.abc import Callable, Mapping

from invoicebot.auth.google_oauth import GoogleTokens
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.channels.base import Button
from invoicebot.config.models import Profile
from invoicebot.kernel.context import fit_buttons
from invoicebot.kernel.module_control import connect_button
from invoicebot.pipeline.outgoing import queue_admin_alert
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.sinks.google_api import GoogleError, GoogleTransient
from invoicebot.store.db import Pool
from invoicebot.store.google_token_state import record_ok, record_refused

logger = logging.getLogger(__name__)

#: The rule of the admins' message (BR-D28).
RULE_GRANT_REFUSED = "BR-D28"


async def watch_google_tokens(
    pool: Pool,
    profiles: Mapping[str, Profile],
    tokens: Mapping[str, GoogleTokens],
    connect_label: Callable[[str], str] | None,
) -> None:
    """Check every signed-in account's token; Google's trouble with one never stops the next (R-6.7).

    A database failure ends the day's run: the daily claim stays and ``run_due`` logs it.
    ``connect_label`` words the account's "Conectar" button (R-K42); None when the chat sign-in is off.
    """
    for account, account_tokens in tokens.items():
        if not account_tokens.is_signed_in():
            logger.debug("Google token check skipped for %s: never signed in", account)
            continue
        try:
            await account_tokens.check()
        except AuthRequired:
            await _tell_once(pool, profiles, account, connect_label)
        except (GoogleTransient, GoogleError) as err:
            logger.warning("Google token check of %s was inconclusive (%s)", account, type(err).__name__)
        else:
            async with pool.connection() as conn, conn.transaction():
                await record_ok(conn, account)


async def _tell_once(
    pool: Pool,
    profiles: Mapping[str, Profile],
    account: str,
    connect_label: Callable[[str], str] | None,
) -> None:
    """Queue BR-D28 unless the admins already know of this break; stamp and queue together."""
    async with pool.connection() as conn, conn.transaction():
        if await record_refused(conn, account):
            text = MESSAGES[RULE_GRANT_REFUSED].format(account=account)
            buttons: tuple[Button, ...] = ()
            if connect_label is not None:
                buttons = fit_buttons((connect_button(account, connect_label(account)),))
            await queue_admin_alert(conn, profiles, RULE_GRANT_REFUSED, text, buttons=buttons)
