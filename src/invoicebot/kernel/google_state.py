"""How one Google account's stored grant stands, for the Ajustes screen (R-K44)."""

import logging
from collections.abc import Sequence

from invoicebot.auth.google_oauth import GoogleTokens
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    DRIVE_READ_SCOPE,
    DRIVE_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    GMAIL_READ_SCOPE,
    IDENTITY_SCOPES,
    SHEETS_SCOPE,
)
from invoicebot.kernel.module_control import GoogleState
from invoicebot.sinks.google_api import GoogleError, GoogleTransient

logger = logging.getLogger(__name__)

#: The editable word (a text id of the admin) for each scope the bot asks for.
SCOPE_WORDS = {
    DRIVE_SCOPE: "AD-817",
    DRIVE_FILE_SCOPE: "AD-817",
    DRIVE_READ_SCOPE: "AD-817",
    SHEETS_SCOPE: "AD-818",
    GMAIL_READ_SCOPE: "AD-819",
    GMAIL_COMPOSE_SCOPE: "AD-820",
}


async def account_state(tokens: GoogleTokens, needed: Sequence[str]) -> tuple[GoogleState, tuple[str, ...]]:
    """Ask Google whether ``tokens``' grant works and covers the ``needed`` scopes (R-K44).

    Returns the state and, when it is MISSING, the names of the scopes it lacks; only names are
    compared, never a token.
    """
    if not tokens.is_signed_in():
        return GoogleState.SIGNED_OUT, ()
    try:
        await tokens.check()
    except AuthRequired:
        return GoogleState.SIGNED_OUT, ()
    except (GoogleTransient, GoogleError) as err:
        logger.warning("Google permission check was inconclusive (%s)", type(err).__name__)
        return GoogleState.UNKNOWN, ()
    granted = tokens.granted_scopes
    if granted is None:  # Google listed none, so there is nothing to compare
        return GoogleState.OK, ()
    missing = set(needed) - set(IDENTITY_SCOPES) - granted
    if DRIVE_SCOPE in granted:  # the whole Drive covers its narrower scopes
        missing -= {DRIVE_FILE_SCOPE, DRIVE_READ_SCOPE}
    return (GoogleState.MISSING, tuple(sorted(missing))) if missing else (GoogleState.OK, ())
