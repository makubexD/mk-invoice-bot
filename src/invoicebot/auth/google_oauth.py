"""Google OAuth refresh tokens and the access token they yield (R-6.4, R-9.9, D128).

An account's refresh token lives in one ``<data_dir>/tokens/<account>.google.age``
file, age-encrypted with the bot's identity as the MSAL cache is (D85). The access
token it buys is cached in memory until 60 s before it expires (R-4.3, D128).

A missing or unreadable token file, or a refresh Google refuses with
``invalid_grant``, raises :class:`AuthRequired`, which the pipeline turns into
``PENDING_AUTH`` (BR-D01). No refresh token, access token or client secret ever
appears in a message, a log line or an exception (R-9.9, R-9.16).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from secrets import token_hex

import httpx
import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.auth.providers import IDENTITY_SCOPES
from invoicebot.net.http import json_or_none
from invoicebot.secrets import Secrets, SecretStore
from invoicebot.sinks.google_api import GoogleError, GoogleTransient
from invoicebot.text import normalize_email

logger = logging.getLogger(__name__)

#: The token endpoint every Google OAuth client refreshes against (D128).
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  # nosec B105  # public endpoint, not a secret
#: The endpoint that revokes a grant (D138).
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
#: The adapter and secret the Google OAuth clients sign in with (R-9.10, D128).
GOOGLE_OAUTH_ADAPTER = "google_oauth"
#: The age-store key that holds the OAuth client secret (D128).
GOOGLE_CLIENT_SECRET = "google_client_secret"  # noqa: S105  # nosec B105  # the key's name, not a secret
#: The secret of the Web client, which only the chat sign-in uses (E-D695).
GOOGLE_WEB_CLIENT_SECRET = "google_web_client_secret"  # noqa: S105  # nosec B105  # the key's name

#: A cached token is refreshed this long before it expires (R-4.3).
EXPIRY_SKEW_S = 60
#: Google's access tokens last one hour; a longer ``expires_in`` is clamped to it (D128).
MAX_TOKEN_LIFETIME_S = 3600
#: The error code Google answers a refused refresh token with (BR-D01).
INVALID_GRANT = "invalid_grant"


#: Marks a stored refresh token that the Web client issued: a token works only with its own client
#: (E-D695). Google's refresh tokens never start with it, and a plain one is the Desktop client's.
_WEB_PREFIX = "web:"
_ID_TOKEN_PARTS = 3


class SignInError(Exception):
    """A sign-in that must not save a token (R-6.4, R-6.5)."""


class WrongAccount(SignInError):
    """The signed-in address is not the one the account is pinned to (R-6.5, D138)."""


class NoGrant(SignInError):
    """Google sent no refresh token, or granted fewer scopes than asked (R-6.4, R-6.5)."""


@dataclass(frozen=True)
class OAuthClient:
    """One OAuth client's id and secret."""

    client_id: str
    client_secret: str = field(repr=False)


@dataclass(frozen=True)
class OAuthClients:
    """The Desktop client (``auth-google``) and, when configured, the Web one (the chat sign-in)."""

    desktop: OAuthClient
    web: OAuthClient | None = None


@dataclass(frozen=True)
class SignIn:
    """What an authorization code is exchanged and checked against.

    ``pinned`` is ``google.accounts``: each account name with the only mailbox it accepts.
    """

    account: str
    scopes: Sequence[str]
    pinned: Mapping[str, str]
    redirect_uri: str
    verifier: str = field(repr=False)


async def exchange_sign_in(client: httpx.AsyncClient, oauth: OAuthClient, code: str, sign_in: SignIn) -> str:
    """Swap ``code`` for the account's refresh token, checking who signed in (R-6.4, R-6.5, D138).

    A sign-in into another mailbox has its grant revoked, so it cannot be used afterwards.

    Raises:
        SignInError: the token endpoint refuses the code.
        WrongAccount: the id_token does not name the account's pinned mailbox.
        NoGrant: no refresh token, or a scope was not granted.
        httpx.HTTPError: Google was not reached.
    """
    response = await client.post(
        TOKEN_URL,
        data={
            "client_id": oauth.client_id,
            "client_secret": oauth.client_secret,
            "code": code,
            "code_verifier": sign_in.verifier,
            "grant_type": "authorization_code",
            "redirect_uri": sign_in.redirect_uri,
        },
    )
    if response.status_code != httpx.codes.OK:
        raise SignInError(f"the token endpoint answered {response.status_code} (R-6.4)")
    await _require_pinned_mailbox(client, response, sign_in)
    return _granted_refresh_token(response, [s for s in sign_in.scopes if s not in IDENTITY_SCOPES])


def _id_token_claims(response: httpx.Response) -> dict[str, object] | None:
    """Return the id_token's payload, or None when it is missing or malformed (R-6.5, D138).

    The signature is not checked: the token arrives from Google's TLS token endpoint in
    the same answer to the code exchange (D138). Only the middle base64url part is read.
    """
    body = json_or_none(response)
    if not isinstance(body, dict):
        return None
    id_token = body.get("id_token")
    if not isinstance(id_token, str):
        return None
    parts = id_token.split(".")
    if len(parts) != _ID_TOKEN_PARTS:
        return None
    try:
        payload = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        claims = json.loads(payload)
    except (TypeError, ValueError):
        return None
    return claims if isinstance(claims, dict) else None


async def _require_pinned_mailbox(
    client: httpx.AsyncClient, response: httpx.Response, sign_in: SignIn
) -> None:
    """Refuse a sign-in that is not the mailbox the account is pinned to (R-6.5, D138).

    Before refusing, revoke the grant the wrong sign-in obtained. The refusal stands even when
    the revocation fails.

    Raises:
        WrongAccount: the id_token is missing or malformed, its ``email_verified`` is not true,
            or its ``email`` differs from the pinned one. The message names both addresses.
    """
    expected = sign_in.pinned[sign_in.account]
    claims = _id_token_claims(response)
    address = claims.get("email") if claims is not None else None
    signed_in = address if isinstance(address, str) else "an unreadable id_token"
    if (
        isinstance(address, str)
        and claims is not None
        and claims.get("email_verified") is True
        and normalize_email(address) == normalize_email(expected)
    ):
        return
    token = _token_to_revoke(response)
    if token is not None and not _pinned_elsewhere(address, sign_in.pinned):
        await revoke(client, token)
    raise WrongAccount(f"signed in as {signed_in}, but account {sign_in.account!r} is pinned to {expected}")


def _pinned_elsewhere(address: object, pinned: Mapping[str, str]) -> bool:
    """True when ``address`` is another configured account's mailbox (D138).

    Google's revoke drops the whole grant for that user and client, so revoking a sign-in
    into another account's mailbox would sign that account out too; it is left alone.
    """
    if not isinstance(address, str):
        return False
    return normalize_email(address) in {normalize_email(mailbox) for mailbox in pinned.values()}


def _token_to_revoke(response: httpx.Response) -> str | None:
    """Return a token from a refused sign-in's answer: its refresh token, else its access token (D138)."""
    payload = json_or_none(response)
    if not isinstance(payload, dict):
        return None
    for key in ("refresh_token", "access_token"):
        token = payload.get(key)
        if isinstance(token, str) and token:
            return token
    return None


def _granted_refresh_token(response: httpx.Response, scopes: Sequence[str]) -> str:
    """Return the refresh token in a token response, once every scope is granted (R-6.4, R-6.5).

    Raises:
        NoGrant: the body carries no refresh token, or its ``scope`` lacks one of ``scopes``.
            The message never echoes a token or the body (R-9.9).
    """
    payload = json_or_none(response)
    if not isinstance(payload, dict):
        payload = {}
    refresh_token = payload.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise NoGrant(
            "the token response has no refresh_token; remove this app's access at "
            "https://myaccount.google.com/permissions and sign in again"
        )
    granted = _scopes_of(payload) or frozenset()
    missing = [scope for scope in scopes if scope not in granted]
    if missing:
        raise NoGrant(f"Google did not grant: {' '.join(missing)}; sign in again and allow every permission")
    return refresh_token


def _scopes_of(payload: object) -> frozenset[str] | None:
    """The scopes a token answer lists, or None when it lists none."""
    granted = payload.get("scope") if isinstance(payload, dict) else None
    return frozenset(granted.split()) if isinstance(granted, str) else None


def google_secrets(store: SecretStore, *, web: bool = False) -> Secrets:
    """Return the age-store view the Google OAuth clients read their secrets through (R-9.10).

    The Web client's secret is declared only when ``web``: the chat sign-in is configured.
    """
    names = {GOOGLE_CLIENT_SECRET, GOOGLE_WEB_CLIENT_SECRET} if web else {GOOGLE_CLIENT_SECRET}
    return store.scoped(GOOGLE_OAUTH_ADAPTER, names)


def oauth_clients(store: SecretStore, client_id: str, web_client_id: str | None) -> OAuthClients:
    """Return the Desktop client and, when ``web_client_id`` is set, the Web one (R-6.5, E-D695).

    Raises:
        ValueError: a secret they need is missing; only its name is in the message (R-9.9).
    """
    secrets = google_secrets(store, web=web_client_id is not None)
    if not secrets.enabled:
        raise ValueError(
            f"google config needs the missing secret(s) {', '.join(sorted(secrets.missing))} (R-9.9)"
        )
    desktop = OAuthClient(client_id, secrets.get(GOOGLE_CLIENT_SECRET))
    if web_client_id is None:
        return OAuthClients(desktop)
    return OAuthClients(desktop, OAuthClient(web_client_id, secrets.get(GOOGLE_WEB_CLIENT_SECRET)))


async def revoke(client: httpx.AsyncClient, token: str) -> None:
    """Revoke a grant at Google, logging a failure rather than raising it (D138).

    Called when a sign-in is refused, so the grant it obtained does not linger. The
    token never reaches a log line, and the caller's refusal stands whether or not the
    revocation succeeds. The call runs under ``client``'s configured timeout.
    """
    try:
        response = await client.post(REVOKE_URL, data={"token": token})
    except httpx.HTTPError as err:
        logger.warning("Google token revocation could not reach Google (%s)", type(err).__name__)
        return
    if not response.is_success:
        logger.warning("Google token revocation answered %s", response.status_code)


class GoogleTokens:
    """One Google account's encrypted refresh token and the access token it buys (D128).

    Long-lived: one instance per signed-in account, sharing one HTTP client.
    Concurrent callers serialize on one lock, so an expired token is refreshed once.
    """

    def __init__(  # noqa: PLR0913  # the plan fixes this constructor's seven settings (D128)
        self,
        http: httpx.AsyncClient,
        clients: OAuthClients,
        account: str,
        token_path: Path,
        identity: pyrage.x25519.Identity,
        timeout_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._clients = clients
        self._granted: frozenset[str] | None = None
        self._account = account
        self._token_path = Path(token_path)
        self._identity = identity
        self._timeout_s = timeout_s
        self._clock = clock
        self._lock = asyncio.Lock()
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._token_file_signature: tuple[int, int, int] | None = None

    async def token(self) -> str:
        """Return a current access token, refreshing it when it is near expiry (D128).

        Raises:
            AuthRequired: the token file is missing or unreadable, or the refresh
                was refused with ``invalid_grant``.
            GoogleTransient: the refresh answered 5xx or never reached Google.
            GoogleError: the refresh was refused with another status.
        """
        async with self._lock:
            if (
                self._access_token is not None
                and self._clock() < self._expires_at - EXPIRY_SKEW_S
                and self._token_file_unchanged()
            ):
                return self._access_token
            return await self._refresh()

    def is_signed_in(self) -> bool:
        """Return whether the account has a token file, so a never-signed-in one is not checked (R-6.7)."""
        return self._token_path.is_file()

    async def check(self) -> None:
        """Ask Google for a fresh access token now, whatever is cached, to prove the grant lives (R-6.7).

        Only the token endpoint is called: no Drive or Gmail request, nothing billed. The cached access
        token is dropped first, as in any refresh, so the next call buys a new one.

        Raises:
            AuthRequired: the token file is missing or unreadable, or Google refused it
                with ``invalid_grant`` (expired or revoked).
            GoogleTransient: Google answered 5xx or was not reached.
            GoogleError: Google refused with another status.
        """
        async with self._lock:
            await self._refresh()

    async def _refresh(self) -> str:
        """Exchange the stored refresh token for a new access token and cache it."""
        self._access_token = None
        self._token_file_signature = None
        try:
            token_file_signature = _file_signature(self._token_path.stat())
        except OSError as err:
            raise AuthRequired(self._account) from err
        oauth, refresh_token = self._issuer_of(self._load_refresh_token())
        try:
            response = await self._http.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": oauth.client_id,
                    "client_secret": oauth.client_secret,
                    "refresh_token": refresh_token,
                },
                timeout=self._timeout_s,
            )
        except httpx.HTTPError as err:
            raise GoogleTransient() from err
        if response.status_code != httpx.codes.OK:
            _raise_refresh_error(response, self._account)
        access_token, lifetime_s = _access_token(response)
        self._granted = _scopes_of(json_or_none(response))
        self._access_token = access_token
        self._expires_at = self._clock() + min(lifetime_s, MAX_TOKEN_LIFETIME_S)
        self._token_file_signature = token_file_signature
        return access_token

    @property
    def granted_scopes(self) -> frozenset[str] | None:
        """What the last refresh said the grant covers; None before one, or when Google said nothing."""
        return self._granted

    def _issuer_of(self, stored: str) -> tuple[OAuthClient, str]:
        """The client a stored token works with, and the token itself (E-D695).

        A chat token with no Web client configured needs a new sign-in.
        """
        if not stored.startswith(_WEB_PREFIX):
            return self._clients.desktop, stored
        if self._clients.web is None:
            raise AuthRequired(self._account)
        return self._clients.web, stored.removeprefix(_WEB_PREFIX)

    def _token_file_unchanged(self) -> bool:
        """Return whether the token file is the one the cached token was bought with.

        A ``stat`` that fails counts as changed: the file is gone or unreadable, so
        the next refresh raises :class:`AuthRequired` as a missing file does.
        """
        try:
            return _file_signature(self._token_path.stat()) == self._token_file_signature
        except OSError:
            return False

    def _load_refresh_token(self) -> str:
        """Decrypt the account's refresh token; a missing or unreadable file needs a sign-in."""
        try:
            ciphertext = self._token_path.read_bytes()
            plaintext: bytes = pyrage.decrypt(ciphertext, [self._identity])
            refresh_token = plaintext.decode("utf-8").strip()
        except (OSError, pyrage.DecryptError, UnicodeDecodeError) as err:
            raise AuthRequired(self._account) from err
        if not refresh_token:
            raise AuthRequired(self._account)
        return refresh_token


def save_refresh_token(
    path: Path,
    identity: pyrage.x25519.Identity,
    refresh_token: str,
    *,
    web: bool = False,
) -> None:
    """Encrypt ``refresh_token`` to ``identity`` and write ``path`` atomically (D128).

    The ciphertext goes through a private temporary file in the same directory and
    is renamed into place, so a reader never sees a partial file (R-9.9). ``web`` marks a token
    the Web client issued (E-D695).
    """
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stored = f"{_WEB_PREFIX}{refresh_token}" if web else refresh_token
    ciphertext = pyrage.encrypt(stored.encode("utf-8"), [identity.to_public()])
    temporary = path.with_name(f".{path.name}.{token_hex(8)}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(ciphertext)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _file_signature(info: os.stat_result) -> tuple[int, int, int]:
    """Identify the token file by inode, nanosecond mtime and size, so any rewrite is seen (R-4.3)."""
    return (info.st_ino, info.st_mtime_ns, info.st_size)


def _raise_refresh_error(response: httpx.Response, account: str) -> None:
    """Raise the sign-in, retryable or final error a refused refresh maps to (R-6.4, BR-D01)."""
    status = response.status_code
    if status == httpx.codes.BAD_REQUEST and _error_code(response) == INVALID_GRANT:
        raise AuthRequired(account)
    if status >= httpx.codes.INTERNAL_SERVER_ERROR:
        raise GoogleTransient(status)
    raise GoogleError(status)


def _error_code(response: httpx.Response) -> str | None:
    """Return the OAuth ``error`` code of a response, or None when it has none."""
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    code = payload.get("error")
    return code if isinstance(code, str) else None


def _access_token(response: httpx.Response) -> tuple[str, int]:
    """Return the token and its lifetime from a successful token response.

    Raises:
        GoogleError: the body is not the token response Google promises; it never
            reaches the caller's message, so a malformed body stays opaque (R-9.16).
    """
    try:
        payload = response.json()
        access_token = payload["access_token"]
        lifetime_s = int(payload["expires_in"])
    except (KeyError, TypeError, ValueError):
        raise GoogleError(response.status_code) from None
    if not isinstance(access_token, str) or not access_token:
        raise GoogleError(response.status_code)
    return access_token, lifetime_s
