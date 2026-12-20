"""Tests for the encrypted per-account MSAL token cache (R-7.9, BR-D01, R-9.9)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import msal
import pyrage
import pytest

from invoicebot.auth.msal_cache import (
    AuthRequired,
    CheckInconclusive,
    MsalHttp,
    PinnedAccount,
    TokenProvider,
    WrongMailbox,
)
from invoicebot.auth.providers import build_token_provider
from invoicebot.config.loader import load_config
from invoicebot.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"

#: The config's account name; MSAL knows the account by its mailbox, which differs (R-7.9).
ACCOUNT = "personal"
MAILBOX = "owner@example.test"
OTHER_MAILBOX = "other@example.test"
CLIENT_ID = "synthetic-client-id"
#: MSAL adds offline_access, openid and profile itself and rejects them as input.
SCOPES = ("Files.ReadWrite", "Mail.Send")
SMTP_SCOPE = "https://outlook.office.com/SMTP.Send"
SIGNED_IN_ACCESS = "synthetic-access-token"
REFRESHED_ACCESS = "synthetic-refreshed-access-token"
DEVICE_MESSAGE = "Use code ABCD-1234 at https://microsoft.com/devicelogin"
IDP_BASE = "https://login.microsoftonline.com/consumers"
DEVICE_CODE_ENDPOINT = f"{IDP_BASE}/oauth2/v2.0/devicecode"
OPENID_CONFIGURATION = f"{IDP_BASE}/v2.0/.well-known/openid-configuration"


class FakeResponse:
    """The minimal response shape MSAL reads: status, text and headers."""

    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self.text = json.dumps(payload)
        self.headers = {"content-type": "application/json"}

    def json(self) -> dict[str, Any]:
        return json.loads(self.text)


class FakeHttpClient:
    """Canned identity-provider answers by URL; records every call, never dials out."""

    def __init__(
        self,
        account: str,
        *,
        access_token_lifetime_s: int = 3600,
        include_id_token: bool = True,
    ) -> None:
        self._account = account
        self.access_token_lifetime_s = access_token_lifetime_s
        self.include_id_token = include_id_token
        self.invalid_grant = False
        self.mailbox = MAILBOX
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(("GET", url, kwargs))
        if url == OPENID_CONFIGURATION:
            return FakeResponse(
                200,
                {
                    "authorization_endpoint": f"{IDP_BASE}/oauth2/v2.0/authorize",
                    "token_endpoint": f"{IDP_BASE}/oauth2/v2.0/token",
                    "device_authorization_endpoint": DEVICE_CODE_ENDPOINT,
                },
            )
        if "/common/discovery/instance" in url:
            return FakeResponse(
                200,
                {
                    "tenant_discovery_endpoint": OPENID_CONFIGURATION,
                    "metadata": [
                        {
                            "preferred_network": "login.microsoftonline.com",
                            "preferred_cache": "login.microsoftonline.com",
                            "aliases": ["login.microsoftonline.com"],
                        }
                    ],
                },
            )
        raise AssertionError(f"unexpected GET {url}")

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(("POST", url, kwargs))
        if url == DEVICE_CODE_ENDPOINT:
            return FakeResponse(
                200,
                {
                    "user_code": "ABCD-1234",
                    "device_code": "synthetic-device-code",
                    "verification_uri": "https://microsoft.com/devicelogin",
                    "expires_in": 900,
                    "interval": 1,
                    "message": DEVICE_MESSAGE,
                },
            )
        if url == f"{IDP_BASE}/oauth2/v2.0/token":
            if self.invalid_grant:
                return FakeResponse(400, {"error": "invalid_grant", "error_description": "synthetic"})
            data: dict[str, Any] = kwargs.get("data") or {}
            return FakeResponse(200, self._tokens(data))
        raise AssertionError(f"unexpected POST {url}")

    def token_posts(self) -> list[dict[str, Any]]:
        """Return the token-endpoint request bodies, in order."""
        return [
            kwargs["data"]
            for method, url, kwargs in self.calls
            if method == "POST" and url == f"{IDP_BASE}/oauth2/v2.0/token"
        ]

    def _tokens(self, data: dict[str, Any]) -> dict[str, Any]:
        is_refresh = data.get("grant_type") == "refresh_token"
        tokens = {
            "token_type": "Bearer",
            "scope": " ".join(SCOPES),
            "expires_in": 3600 if is_refresh else self.access_token_lifetime_s,
            "access_token": REFRESHED_ACCESS if is_refresh else SIGNED_IN_ACCESS,
            "refresh_token": ("synthetic-refresh-token-2" if is_refresh else "synthetic-refresh-token-1"),
        }
        if self.include_id_token:
            tokens["id_token"] = _id_token(self.mailbox)
        return tokens


def _b64url(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _id_token(mailbox: str) -> str:
    """Build an unsigned JWT whose claims give MSAL the mailbox as its username."""
    header = _b64url({"alg": "none", "typ": "JWT"})
    claims = _b64url({"sub": f"synthetic-{mailbox}", "preferred_username": mailbox})
    return f"{header}.{claims}."


def _provider(tmp_path: Path, fake: FakeHttpClient) -> tuple[TokenProvider, pyrage.x25519.Identity, Path]:
    identity = pyrage.x25519.Identity.generate()
    cache_path = tmp_path / "owner.msal.age"
    provider = TokenProvider(
        CLIENT_ID, PinnedAccount(ACCOUNT, MAILBOX), SCOPES, cache_path, identity, MsalHttp(fake)
    )
    return provider, identity, cache_path


def _login(provider: TokenProvider) -> None:
    shown: list[str] = []
    provider.login_device_code(shown.append)
    assert shown == [DEVICE_MESSAGE]


async def test_missing_cache_requires_sign_in(tmp_path: Path) -> None:
    """BR-D01: without a cache file the account is unknown, so a sign-in is needed."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)

    with pytest.raises(AuthRequired) as raised:
        await provider.token()

    assert raised.value.account == ACCOUNT
    assert str(raised.value) == f"Microsoft sign-in needed for {ACCOUNT}"
    assert fake.token_posts() == []


async def test_seeded_cache_returns_the_token_without_a_token_request(tmp_path: Path) -> None:
    """R-7.9: a cache seeded by a device-code login yields the token with no token POST."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    fake.calls.clear()

    token = await provider.token()

    assert token == SIGNED_IN_ACCESS
    assert fake.token_posts() == []


async def test_offline_access_scope_is_accepted(tmp_path: Path) -> None:
    """R-7.9: the spec's scope list names offline_access, which MSAL adds itself and refuses."""
    fake = FakeHttpClient(ACCOUNT)
    identity = pyrage.x25519.Identity.generate()
    scopes = ("offline_access", *SCOPES)
    provider = TokenProvider(
        CLIENT_ID,
        PinnedAccount(ACCOUNT, MAILBOX),
        scopes,
        tmp_path / "owner.msal.age",
        identity,
        MsalHttp(fake),
    )
    _login(provider)

    assert await provider.token() == SIGNED_IN_ACCESS


async def test_expired_access_token_is_refreshed_and_the_cache_rewritten(tmp_path: Path) -> None:
    """R-7.9: an expired access token is refreshed and the new state is saved encrypted."""
    fake = FakeHttpClient(ACCOUNT, access_token_lifetime_s=100)
    provider, identity, cache_path = _provider(tmp_path, fake)
    _login(provider)
    fake.calls.clear()

    token = await provider.token()

    assert token == REFRESHED_ACCESS
    assert [post["grant_type"] for post in fake.token_posts()] == ["refresh_token"]
    saved = json.loads(pyrage.decrypt(cache_path.read_bytes(), [identity]).decode("utf-8"))
    assert REFRESHED_ACCESS in [entry["secret"] for entry in saved["AccessToken"].values()]


async def test_cache_file_is_encrypted_and_private(tmp_path: Path) -> None:
    """R-9.9: the cache on disk is encrypted, not JSON, and readable only by its owner."""
    fake = FakeHttpClient(ACCOUNT)
    provider, identity, cache_path = _provider(tmp_path, fake)
    _login(provider)

    raw = cache_path.read_bytes()
    with pytest.raises((json.JSONDecodeError, UnicodeDecodeError)):
        json.loads(raw.decode("utf-8"))
    assert cache_path.stat().st_mode & 0o777 == 0o600
    assert SIGNED_IN_ACCESS in pyrage.decrypt(raw, [identity]).decode("utf-8")


async def test_sign_in_creates_the_missing_cache_directory(tmp_path: Path) -> None:
    """R-7.9, BR-D01: a fresh host has no tokens directory; the sign-in creates it privately."""
    fake = FakeHttpClient(ACCOUNT)
    identity = pyrage.x25519.Identity.generate()
    token_dir = tmp_path / "tokens"
    provider = TokenProvider(
        CLIENT_ID, PinnedAccount(ACCOUNT, MAILBOX), SCOPES, token_dir / "x.age", identity, MsalHttp(fake)
    )

    _login(provider)

    assert (token_dir / "x.age").is_file()
    assert token_dir.stat().st_mode & 0o777 == 0o700


async def test_unreadable_cache_requires_sign_in(tmp_path: Path) -> None:
    """BR-D01: garbage in the cache raises AuthRequired instead of a raw decrypt error."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, cache_path = _provider(tmp_path, fake)
    cache_path.write_bytes(b"not an age file")

    with pytest.raises(AuthRequired) as raised:
        await provider.token()

    assert raised.value.account == ACCOUNT


async def test_cache_encrypted_to_another_identity_requires_sign_in(tmp_path: Path) -> None:
    """BR-D01: a cache this identity cannot decrypt means the account must sign in again."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, cache_path = _provider(tmp_path, fake)
    other_identity = pyrage.x25519.Identity.generate()
    cache_path.write_bytes(pyrage.encrypt(b"{}", [other_identity.to_public()]))

    with pytest.raises(AuthRequired) as raised:
        await provider.token()

    assert raised.value.account == ACCOUNT


async def test_login_over_an_unreadable_cache_succeeds(tmp_path: Path) -> None:
    """R-7.9, BR-D01: a fresh sign-in replaces an unreadable cache and leaves a usable one."""
    fake = FakeHttpClient(ACCOUNT)
    provider, identity, cache_path = _provider(tmp_path, fake)
    cache_path.write_bytes(b"not an age file")

    _login(provider)

    saved = pyrage.decrypt(cache_path.read_bytes(), [identity]).decode("utf-8")
    assert SIGNED_IN_ACCESS in saved
    assert await provider.token() == SIGNED_IN_ACCESS


async def test_sign_in_accepts_the_pinned_mailbox_in_another_case(tmp_path: Path) -> None:
    """R-7.9, D164: the id token may name the pinned mailbox in another case and the cache is saved."""
    fake = FakeHttpClient(ACCOUNT)
    fake.mailbox = MAILBOX.upper()
    provider, identity, cache_path = _provider(tmp_path, fake)

    _login(provider)

    saved = pyrage.decrypt(cache_path.read_bytes(), [identity]).decode("utf-8")
    assert MAILBOX.upper() in saved


async def test_cached_username_differing_by_case_and_spaces_is_the_same_mailbox(tmp_path: Path) -> None:
    """D164: a cached username differing from the pinned mailbox only by case and spaces is that mailbox."""
    fake = FakeHttpClient(ACCOUNT)
    fake.mailbox = f"  {MAILBOX.upper()}  "
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    fake.calls.clear()

    assert await provider.token() == SIGNED_IN_ACCESS
    assert fake.token_posts() == []


async def test_sign_in_as_another_mailbox_is_refused_and_saves_no_cache(tmp_path: Path) -> None:
    """R-7.9, D164: signing in as another mailbox raises WrongMailbox and writes nothing."""
    fake = FakeHttpClient(ACCOUNT)
    fake.mailbox = OTHER_MAILBOX
    provider, _, cache_path = _provider(tmp_path, fake)

    with pytest.raises(WrongMailbox) as raised:
        _login(provider)

    assert raised.value.account == ACCOUNT
    message = str(raised.value)
    assert MAILBOX not in message
    assert OTHER_MAILBOX not in message
    assert not cache_path.exists()


async def test_sign_in_as_another_mailbox_leaves_the_existing_cache_untouched(tmp_path: Path) -> None:
    """R-7.9, D164: a refused sign-in does not overwrite the cache the account already has."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, cache_path = _provider(tmp_path, fake)
    _login(provider)
    before = cache_path.read_bytes()
    fake.mailbox = OTHER_MAILBOX

    with pytest.raises(WrongMailbox):
        _login(provider)

    assert cache_path.read_bytes() == before


async def test_sign_in_without_id_token_claims_is_refused(tmp_path: Path) -> None:
    """R-7.9, D164: a sign-in that names no mailbox cannot prove the pin, so it is refused."""
    fake = FakeHttpClient(ACCOUNT, include_id_token=False)
    provider, _, cache_path = _provider(tmp_path, fake)

    with pytest.raises(WrongMailbox):
        _login(provider)

    assert not cache_path.exists()


async def test_token_refuses_a_cache_signed_in_as_another_mailbox(tmp_path: Path) -> None:
    """R-7.9, D164: the cache's one account must be the pinned mailbox or a sign-in is needed."""
    fake = FakeHttpClient(ACCOUNT)
    provider, identity, cache_path = _provider(tmp_path, fake)
    fake.mailbox = OTHER_MAILBOX
    elsewhere = TokenProvider(
        CLIENT_ID, PinnedAccount(ACCOUNT, OTHER_MAILBOX), SCOPES, cache_path, identity, MsalHttp(fake)
    )
    _login(elsewhere)
    fake.calls.clear()

    with pytest.raises(AuthRequired) as raised:
        await provider.token()

    assert raised.value.account == ACCOUNT
    assert fake.token_posts() == []


async def test_second_sign_in_keeps_one_account(tmp_path: Path) -> None:
    """R-7.9, D164: signing in again for the pinned mailbox leaves one account, so the token works."""
    fake = FakeHttpClient(ACCOUNT)
    provider, identity, cache_path = _provider(tmp_path, fake)
    _login(provider)

    _login(provider)

    saved = json.loads(pyrage.decrypt(cache_path.read_bytes(), [identity]).decode("utf-8"))
    assert len(saved["Account"]) == 1
    assert await provider.token() == SIGNED_IN_ACCESS


def test_build_token_provider_requires_a_pinned_mailbox(tmp_path: Path) -> None:
    """R-7.9, D164: an account absent from microsoft.accounts stops startup, naming it."""
    cfg = load_config(EXAMPLE_CONFIG)
    settings = Settings(age_identity_path=tmp_path / "identity.key", data_dir=tmp_path)

    with pytest.raises(ValueError, match=r"microsoft\.accounts has no mailbox for account 'ghost' \(D164\)"):
        build_token_provider(settings, cfg, "ghost", SCOPES)


async def test_invalid_grant_requires_sign_in(tmp_path: Path) -> None:
    """BR-D01: a refused refresh token means the account must sign in again."""
    fake = FakeHttpClient(ACCOUNT, access_token_lifetime_s=100)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    fake.calls.clear()
    fake.invalid_grant = True

    with pytest.raises(AuthRequired):
        await provider.token()

    assert [post["grant_type"] for post in fake.token_posts()] == ["refresh_token"]


async def test_token_for_asks_msal_silently_for_the_given_scope(tmp_path: Path) -> None:
    """D205: token_for asks MSAL's silent call for the scope given and returns its token."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    posts_before = len(fake.token_posts())

    token = await provider.token_for([SMTP_SCOPE])

    # No cached token holds the SMTP scope, so MSAL redeems the refresh token for it.
    refresh = fake.token_posts()[posts_before:]
    assert [post["grant_type"] for post in refresh] == ["refresh_token"]
    assert SMTP_SCOPE in refresh[0]["scope"].split()
    assert token == REFRESHED_ACCESS


async def test_token_still_asks_for_the_provider_scopes(tmp_path: Path) -> None:
    """D205: token() keeps asking MSAL's silent call for the provider's own scopes."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    posts_before = len(fake.token_posts())

    # The cached sign-in token covers exactly the provider's scopes, so no refresh is needed.
    assert await provider.token() == SIGNED_IN_ACCESS
    assert fake.token_posts()[posts_before:] == []


async def test_add_scopes_device_code_keeps_the_account_and_saves_the_merged_cache(tmp_path: Path) -> None:
    """D205: adding the SMTP scope keeps the cached account and saves the merged cache."""
    fake = FakeHttpClient(ACCOUNT)
    provider, identity, cache_path = _provider(tmp_path, fake)
    _login(provider)
    before = cache_path.read_bytes()
    shown: list[str] = []

    provider.add_scopes_device_code(shown.append, [SMTP_SCOPE])

    assert shown == [DEVICE_MESSAGE]
    assert cache_path.read_bytes() != before
    saved = json.loads(pyrage.decrypt(cache_path.read_bytes(), [identity]).decode("utf-8"))
    assert len(saved["Account"]) == 1
    assert await provider.token() == SIGNED_IN_ACCESS


async def test_add_scopes_device_code_as_another_mailbox_is_refused_and_leaves_the_file(
    tmp_path: Path,
) -> None:
    """D205, D164: a flow signed into another mailbox raises WrongMailbox and the file is unchanged."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, cache_path = _provider(tmp_path, fake)
    _login(provider)
    before = cache_path.read_bytes()
    fake.mailbox = OTHER_MAILBOX

    with pytest.raises(WrongMailbox):
        provider.add_scopes_device_code(lambda _message: None, [SMTP_SCOPE])

    assert cache_path.read_bytes() == before


async def test_check_spends_the_refresh_token_though_the_access_token_is_fresh(tmp_path: Path) -> None:
    """R-6.7: the daily check refreshes whatever is cached, so a dead grant shows."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    fake.calls.clear()

    await provider.check()

    assert [post["grant_type"] for post in fake.token_posts()] == ["refresh_token"]


async def test_check_of_a_refused_grant_requires_sign_in(tmp_path: Path) -> None:
    """R-6.7, BR-D28: invalid_grant is a refusal."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    fake.invalid_grant = True

    with pytest.raises(AuthRequired):
        await provider.check()


@pytest.mark.parametrize(
    "answer",
    [FakeResponse(503, {"error": "temporarily_unavailable"}), ConnectionError("synthetic")],
    ids=["server_error", "unreachable"],
)
async def test_check_without_a_verdict_is_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: FakeResponse | OSError
) -> None:
    """R-6.7, BR-O08: an outage asks for no new sign-in."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)

    def post(url: str, **kwargs: Any) -> FakeResponse:
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(fake, "post", post)

    with pytest.raises(CheckInconclusive):
        await provider.check()


def test_is_signed_in_only_with_a_cache(tmp_path: Path) -> None:
    """R-6.7: an account never signed in is not checked."""
    provider, _, _ = _provider(tmp_path, FakeHttpClient(ACCOUNT))
    before = provider.is_signed_in()

    _login(provider)

    assert (before, provider.is_signed_in()) == (False, True)


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        ("interaction_required", AuthRequired),
        ("invalid_client", CheckInconclusive),
    ],
)
async def test_check_sorts_a_refusal_from_another_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: str, raised: type[Exception]
) -> None:
    """R-6.7: only an error a new sign-in mends tells the admins to sign in."""
    fake = FakeHttpClient(ACCOUNT)
    provider, _, _ = _provider(tmp_path, fake)
    _login(provider)
    monkeypatch.setattr(fake, "post", lambda url, **kwargs: FakeResponse(400, {"error": error}))

    with pytest.raises(raised):
        await provider.check()


class FakeDiscoveryResponse:
    """The minimal response shape MSAL's discovery reads, with a close for the session."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.text = "{}"
        self.headers = {"content-type": "application/json"}

    def close(self) -> None:
        """Release the response, as a real HTTP client does."""


class FakeDiscoveryClient:
    """An identity-provider client answering every call with one status, never dialing out."""

    def __init__(self, status_code: int) -> None:
        self._status_code = status_code

    def get(self, url: str, **kwargs: Any) -> FakeDiscoveryResponse:
        """Answer a discovery GET with the configured status."""
        return FakeDiscoveryResponse(self._status_code)

    def post(self, url: str, **kwargs: Any) -> FakeDiscoveryResponse:
        """Answer a token POST with the configured status."""
        return FakeDiscoveryResponse(self._status_code)

    def close(self) -> None:
        """Close the client, as a real session does."""


@pytest.mark.parametrize(
    ("status_code", "raised"),
    [
        (503, msal.exceptions.MsalServiceError),
        (404, ValueError),
    ],
    ids=["server_error", "missing_tenant"],
)
async def test_token_propagates_what_msal_raises_at_tenant_discovery(
    tmp_path: Path, status_code: int, raised: type[Exception]
) -> None:
    """R-9.11: tenant discovery raises MsalServiceError on 5xx and ValueError on a 4xx answer."""
    provider, identity, cache_path = _provider(tmp_path, FakeHttpClient(ACCOUNT))
    _login(provider)
    failing = TokenProvider(
        CLIENT_ID,
        PinnedAccount(ACCOUNT, MAILBOX),
        SCOPES,
        cache_path,
        identity,
        MsalHttp(FakeDiscoveryClient(status_code)),
    )

    with pytest.raises(raised) as err:
        await failing.token()

    assert type(err.value) is raised
