"""Per-account MSAL token caches, encrypted with the bot's age identity (R-7.9, D85).

Each account's MSAL cache is one ``<data_dir>/tokens/<account>.msal.age`` file,
encrypted to the recipient of the identity the caller passes in. MSAL only gets
and refreshes tokens here; Graph calls are plain REST (D84).

A missing cache, an unreadable one (wrong identity or corrupt file), an account
the cache does not hold, or a refused refresh raise :class:`AuthRequired`, which
the pipeline turns into ``PENDING_AUTH`` (BR-D01). A cache whose account is not
the mailbox ``microsoft.accounts`` pins is refused the same way, and a sign-in
as another mailbox raises :class:`WrongMailbox` and saves nothing (D164). No
token, refresh token, mailbox or cache plaintext ever appears in a message or a
log (R-9.9).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from secrets import token_hex
from typing import Any, cast

import msal
import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information

from invoicebot.text import normalize_email

#: Personal Microsoft accounts only (D84).
AUTHORITY = "https://login.microsoftonline.com/consumers"

#: Scopes MSAL always adds itself and refuses as input; R-7.9 lists ``offline_access`` anyway.
_MSAL_RESERVED_SCOPES = frozenset({"offline_access", "openid", "profile"})


class AuthRequired(Exception):
    """The account needs an interactive sign-in before the sink can run (BR-D01).

    Carries the account name alone; never a token.
    """

    message = "Microsoft sign-in needed for {account}"

    def __init__(self, account: str) -> None:
        super().__init__(self.message.format(account=account))
        self.account = account


class WrongMailbox(AuthRequired):
    """The signed-in mailbox is not the one ``microsoft.accounts`` pins (D164).

    Names only the account; never either mailbox address.
    """

    message = "Microsoft account {account} signed in as another mailbox than microsoft.accounts names (D164)"


class CheckInconclusive(Exception):
    """The daily check got no answer on whether the grant lives (R-6.7).

    ``cause`` is an error code or exception type name, never a token.
    """

    def __init__(self, account: str, cause: str) -> None:
        super().__init__(f"Microsoft token check of {account} got no answer: {cause}")
        self.cause = cause


@dataclass(frozen=True)
class PinnedAccount:
    """A config account name and the one mailbox it may sign in as (D164)."""

    name: str
    mailbox: str


def _without_reserved(scopes: Sequence[str]) -> list[str]:
    return [scope for scope in scopes if scope not in _MSAL_RESERVED_SCOPES]


#: Token endpoint errors that only a new sign-in mends.
_REFUSED_ERRORS = frozenset({"invalid_grant", "interaction_required"})


@dataclass(frozen=True)
class MsalHttp:
    """How MSAL reaches the identity platform: ``client`` replaces its own session, for tests."""

    client: object | None = None
    timeout_s: float | None = None


#: What MSAL raises when Microsoft's sign-in service cannot be used: the HTTP library's errors (OSError),
#: ValueError on a bad answer, MsalServiceError on a 5xx and KeyError on a discovery answer it cannot use.
MSAL_OUTAGE_ERRORS = (OSError, ValueError, KeyError, msal.exceptions.MsalServiceError)


class TokenProvider:
    """One account's encrypted MSAL cache and the tokens it yields (D85).

    Long-lived: one instance per signed-in account. File writes are atomic and
    only happen when MSAL changed the cache.
    """

    def __init__(
        self,
        client_id: str,
        account: PinnedAccount,
        scopes: Sequence[str],
        cache_path: Path,
        identity: pyrage.x25519.Identity,
        http: MsalHttp | None = None,
    ) -> None:
        self._client_id = client_id
        self._account = account.name
        self._mailbox = normalize_email(account.mailbox)
        self._scopes = _without_reserved(scopes)
        self._cache_path = Path(cache_path)
        self._identity = identity
        self._http = http or MsalHttp()

    async def token(self) -> str:
        """Return a current access token, refreshing it silently if needed.

        The whole MSAL conversation runs in one worker thread because MSAL is
        synchronous (D84).

        Raises:
            AuthRequired: no cache, an unreadable cache, an account that is not the
                pinned mailbox, or the refresh failed.
        """
        return await self.token_for(self._scopes)

    async def token_for(self, scopes: Sequence[str]) -> str:
        """Return a current access token for ``scopes`` from the same cache (D205).

        The SMTP token for flow B mail comes from the account's one MSAL cache,
        through the same silent path as :meth:`token`.

        Raises:
            AuthRequired: as :meth:`token`, or the cache holds no token for ``scopes``.
        """
        return await asyncio.to_thread(self._token_for, _without_reserved(scopes))

    def is_signed_in(self) -> bool:
        """Return whether the account has a token cache, so a never-signed-in one is not checked (R-6.7)."""
        return self._cache_path.is_file()

    async def check(self) -> None:
        """Spend the refresh token now, whatever access token is cached, to prove the grant lives (R-6.7).

        No file or mail is touched: only the identity platform is called.

        Raises:
            AuthRequired: as :meth:`token`, the refresh token being refused.
            CheckInconclusive: the endpoint was not reached or failed for another reason.
        """
        await asyncio.to_thread(self._check)

    def login_device_code(self, show: Callable[[str], None]) -> None:
        """Sign the account in with the device-code flow and save the cache.

        The sign-in starts from an empty cache and overwrites the file, so the file
        holds only the account just signed in; an unreadable old cache never blocks it.

        Args:
            show: called once with the instruction message for the person
                running the CLI (the device code and verification URL).

        Raises:
            AuthRequired: the flow could not start or the sign-in failed.
            WrongMailbox: the id token names another mailbox than the pinned one;
                nothing is saved, so an existing cache is left as it was.
        """
        # A fresh cache: a second sign-in must not leave two accounts behind, since
        # `_token_for` accepts exactly one.
        self._device_flow(msal.SerializableTokenCache(), self._scopes, show)

    def add_scopes_device_code(self, show: Callable[[str], None], scopes: Sequence[str]) -> None:
        """Consent to more scopes with a device-code flow, keeping the cached account (D205).

        Unlike :meth:`login_device_code` this starts from the existing cache, so the
        SMTP scope joins the Graph tokens already there.

        Raises:
            AuthRequired: the cache is unreadable, or the flow could not start or failed.
            WrongMailbox: the id token names another mailbox than the pinned one;
                nothing is saved.
        """
        self._device_flow(self._load_cache(), _without_reserved(scopes), show)

    def _device_flow(
        self, cache: msal.SerializableTokenCache, scopes: Sequence[str], show: Callable[[str], None]
    ) -> None:
        """Run a device flow into ``cache``, check the mailbox, then save (D164, D205)."""
        app = self._application(cache)
        flow = app.initiate_device_flow(scopes=list(scopes))
        if "user_code" not in flow:
            raise AuthRequired(self._account)
        show(flow["message"])
        result = app.acquire_token_by_device_flow(flow)
        if "error" in result:
            raise AuthRequired(self._account)
        self._check_signed_in_mailbox(result)
        self._save_if_changed(cache)

    def _check_signed_in_mailbox(self, result: Mapping[str, object]) -> None:
        """Refuse a sign-in whose id token does not name the pinned mailbox (D164)."""
        claims = result.get("id_token_claims")
        if not isinstance(claims, Mapping):
            raise WrongMailbox(self._account)
        mailbox = claims.get("preferred_username")
        if not isinstance(mailbox, str) or normalize_email(mailbox) != self._mailbox:
            raise WrongMailbox(self._account)

    def _token_for(self, scopes: Sequence[str]) -> str:
        cache = self._load_cache()
        app = self._application(cache)
        result = app.acquire_token_silent(list(scopes), account=self._pinned_account(app))
        self._save_if_changed(cache)
        if not result or "error" in result:
            raise AuthRequired(self._account)
        access_token = result.get("access_token")
        if not isinstance(access_token, str):
            raise AuthRequired(self._account)
        return access_token

    def _check(self) -> None:
        try:
            cache = self._load_cache()
            app = self._application(cache)
            result = app.acquire_token_silent_with_error(
                list(self._scopes), account=self._pinned_account(app), force_refresh=True
            )
            self._save_if_changed(cache)
        except MSAL_OUTAGE_ERRORS as err:
            raise CheckInconclusive(self._account, type(err).__name__) from err
        # None means the cache holds no refresh token.
        if result is None or result.get("error") in _REFUSED_ERRORS:
            raise AuthRequired(self._account)
        if "error" in result:
            raise CheckInconclusive(self._account, str(result["error"]))

    def _pinned_account(self, app: msal.PublicClientApplication) -> dict[str, Any]:
        """Return the cache's one account when it is the pinned mailbox, else raise AuthRequired."""
        # The cache file is this account's alone; MSAL knows the account by its mailbox,
        # not by the config's account name, so the one account in it must be the pinned
        # mailbox (D164).
        accounts = app.get_accounts()
        if len(accounts) != 1:
            raise AuthRequired(self._account)
        username = accounts[0].get("username")
        if not isinstance(username, str) or normalize_email(username) != self._mailbox:
            raise AuthRequired(self._account)
        return cast("dict[str, Any]", accounts[0])

    def _application(self, cache: msal.SerializableTokenCache) -> msal.PublicClientApplication:
        return msal.PublicClientApplication(
            self._client_id,
            authority=AUTHORITY,
            token_cache=cache,
            http_client=self._http.client,
            # MSAL's own session waits for ever without this.
            timeout=self._http.timeout_s,
        )

    def _load_cache(self) -> msal.SerializableTokenCache:
        cache = msal.SerializableTokenCache()
        if self._cache_path.exists():
            try:
                ciphertext = self._cache_path.read_bytes()
                plaintext = pyrage.decrypt(ciphertext, [self._identity])
                cache.deserialize(plaintext.decode("utf-8"))
            except (pyrage.DecryptError, ValueError) as err:
                raise AuthRequired(self._account) from err
        return cache

    def _save_if_changed(self, cache: msal.SerializableTokenCache) -> None:
        if cache.has_state_changed:
            self._write(cache)

    def _write(self, cache: msal.SerializableTokenCache) -> None:
        self._cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ciphertext = pyrage.encrypt(
            cache.serialize().encode("utf-8"),
            [self._identity.to_public()],
        )
        temporary = self._cache_path.with_name(f".{self._cache_path.name}.{token_hex(8)}.tmp")
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(ciphertext)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self._cache_path)
        finally:
            temporary.unlink(missing_ok=True)
