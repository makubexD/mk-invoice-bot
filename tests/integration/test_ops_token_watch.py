"""Integration tests for the daily token check (R-6.7, BR-D28)."""

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pyrage
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.auth.google_oauth import GoogleTokens, OAuthClient, OAuthClients, save_refresh_token
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.channels.base import Button
from invoicebot.config.loader import load_config
from invoicebot.config.models import Profile
from invoicebot.kernel.module_control import connect_button
from invoicebot.ops.token_watch import TokenChecksFailed, watch_tokens
from invoicebot.store.token_checks import token_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
Handler = Callable[[httpx.Request], httpx.Response]
OK = httpx.Response(200, json={"access_token": "synthetic-access", "expires_in": 3600})
REVOKED = httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token has been revoked"})


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty ops_state and outbox tables, and leave them empty.

    A refusal left for "owner" would show as "Google: reautorizar" in a later test's "Datos" screen.
    """
    await _empty(db_pool)
    yield
    await _empty(db_pool)


async def _empty(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state")
        await conn.execute("DELETE FROM outbox")


class _Google:
    """A fake Google token endpoint whose answer per account the test changes."""

    def __init__(self) -> None:
        self.answers: dict[str, httpx.Response | Exception] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        refresh = request.content.decode()
        for account, answer in self.answers.items():
            if f"refresh-{account}" in refresh:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError("no answer for this account")


def _profiles() -> dict[str, Profile]:
    cfg = load_config(EXAMPLE)
    owner = cfg.profiles["yo"]
    return {"yo": owner, "asistente": cfg.profiles["asistente"]}


def _tokens(
    http: httpx.AsyncClient, tmp_path: Path, accounts: tuple[str, ...], *, signed_in: bool = True
) -> dict[str, GoogleTokens]:
    identity = pyrage.x25519.Identity.generate()
    result: dict[str, GoogleTokens] = {}
    for account in accounts:
        path = tmp_path / f"{account}.google.age"
        if signed_in:
            save_refresh_token(path, identity, f"refresh-{account}")
        result[account] = GoogleTokens(
            http, OAuthClients(OAuthClient("client", "secret")), account, path, identity, 5.0
        )
    return result


async def _alerts(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'BR-D28' ORDER BY id"
        )
        return [str(row[0]) for row in await cur.fetchall()]


async def _run(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    google: _Google,
    tmp_path: Path,
    accounts: tuple[str, ...],
    connect: Callable[[str], Button] | None = None,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as http:
        await watch_tokens(pool, _profiles(), _tokens(http, tmp_path, accounts), connect, provider="google")


async def test_a_refused_token_tells_the_admins_once_with_the_command(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.7: invalid_grant tells the admin once with the account and command, not again next day."""
    google = _Google()
    google.answers["owner"] = REVOKED

    await _run(db_pool, google, tmp_path, ("owner",))
    await _run(db_pool, google, tmp_path, ("owner",))

    alerts = await _alerts(db_pool)
    assert len(alerts) == 1  # the one admin profile, told once over two days
    assert all("owner" in text and "sección 1" in text for text in alerts)
    async with db_pool.connection() as conn:
        state = await token_state(conn, "owner")
    assert (state.checked_ok_at, state.needs_reauthorization) == (None, True)


async def test_a_good_check_stamps_the_time_and_rearms_the_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.7: a good check clears the mark; a later refusal tells again."""
    google = _Google()
    google.answers["owner"] = REVOKED
    await _run(db_pool, google, tmp_path, ("owner",))
    google.answers["owner"] = OK
    await _run(db_pool, google, tmp_path, ("owner",))
    async with db_pool.connection() as conn:
        mended = await token_state(conn, "owner")
    google.answers["owner"] = REVOKED
    await _run(db_pool, google, tmp_path, ("owner",))

    assert mended.checked_ok_at is not None
    assert not mended.needs_reauthorization
    assert len(await _alerts(db_pool)) == 2


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503),
        httpx.Response(400, json={"error": "invalid_client"}),
        httpx.ConnectError("no route"),
    ],
)
async def test_an_inconclusive_check_asks_for_no_sign_in(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, answer: httpx.Response | Exception
) -> None:
    """R-6.7: 5xx, no network or another refusal is not a reason to re-authorize."""
    google = _Google()
    google.answers["owner"] = answer

    await _run(db_pool, google, tmp_path, ("owner",))

    async with db_pool.connection() as conn:
        state = await token_state(conn, "owner")
    assert (await _alerts(db_pool), state.checked_ok_at, state.needs_reauthorization) == ([], None, False)


async def test_an_account_never_signed_in_is_left_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.7: an account with no token file is not checked, not told and not marked."""
    google = _Google()
    async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as http:
        tokens = _tokens(http, tmp_path, ("owner",), signed_in=False)
        await watch_tokens(db_pool, _profiles(), tokens, None, provider="google")

    assert await _alerts(db_pool) == []
    assert google.requests == []


async def test_accounts_are_checked_apart(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.7: one account's refusal does not hide another's good check."""
    google = _Google()
    google.answers["owner"] = REVOKED
    google.answers["invoices_a"] = OK

    await _run(db_pool, google, tmp_path, ("owner", "invoices_a"))

    async with db_pool.connection() as conn:
        bad = await token_state(conn, "owner")
        good = await token_state(conn, "invoices_a")
    assert (bad.needs_reauthorization, good.needs_reauthorization, good.checked_ok_at is not None) == (
        True,
        False,
        True,
    )
    alerts = await _alerts(db_pool)
    assert len(alerts) == 1
    assert "owner" in alerts[0]


async def test_the_check_calls_only_the_token_endpoint(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.7: nothing but the token endpoint is called, so nothing is billed."""
    google = _Google()
    google.answers["owner"] = OK

    await _run(db_pool, google, tmp_path, ("owner",))

    assert [str(request.url) for request in google.requests] == ["https://oauth2.googleapis.com/token"]


@pytest.mark.parametrize(
    ("connect", "expected"),
    [
        (
            lambda account: connect_button(account, f"Conectar {account}"),
            [{"id": "ad_g_connect_owner", "title": "Conectar owner"}],
        ),
        (None, []),
    ],
)
async def test_the_refusal_alert_offers_the_sign_in_only_when_the_chat_can_do_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    connect: Callable[[str], Button] | None,
    expected: list[dict[str, str]],
) -> None:
    """R-K42, BR-D28: the alert carries "Conectar" with the account, and no token."""
    google = _Google()
    google.answers["owner"] = REVOKED

    await _run(db_pool, google, tmp_path, ("owner",), connect)

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = 'BR-D28'")
        [(payload,)] = await cur.fetchall()
    assert (payload.get("buttons") or []) == expected
    assert "refresh" not in str(payload)


DOWN = httpx.Response(503)


@pytest.mark.parametrize(
    ("days", "told"),
    [
        ([DOWN, DOWN], 0),
        ([DOWN, DOWN, DOWN, DOWN], 1),
        ([DOWN, DOWN, DOWN, OK, DOWN, DOWN, DOWN], 2),
        ([DOWN, "off", "off", DOWN, DOWN], 0),
        ([REVOKED, DOWN, DOWN, DOWN], 0),
    ],
    ids=["second-day", "once", "again-after-an-answer", "bot-off-between", "already-refused"],
)
async def test_three_daily_checks_without_an_answer_tell_the_admins(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    days: list[httpx.Response | str],
    told: int,
) -> None:
    """BR-O08: the third daily check in a row with no answer alerts, once per break."""
    google = _Google()

    for answer in days:
        if answer != "off":
            assert isinstance(answer, httpx.Response)
            google.answers["owner"] = answer
            await _run(db_pool, google, tmp_path, ("owner",))
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE ops_state SET last_at = last_at - interval '1 day'")

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'BR-O08'"
        )
        texts = [str(row[0]) for row in await cur.fetchall()]
    assert len(texts) == told
    assert all("«Google (owner)» falló 3 veces" in text for text in texts)


class _DeadGrant:
    """A signed-in account whose grant the provider refuses."""

    def is_signed_in(self) -> bool:
        return True

    async def check(self) -> None:
        raise AuthRequired("shared")


async def test_microsoft_break_is_told_apart_from_googles_of_the_same_name(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-6.7, BR-D28: the two providers keep their own state, and the message names the provider."""
    tokens = {"shared": _DeadGrant()}
    await watch_tokens(db_pool, _profiles(), tokens, None, provider="google")
    await watch_tokens(db_pool, _profiles(), tokens, None, provider="microsoft")
    await watch_tokens(db_pool, _profiles(), tokens, None, provider="microsoft")

    alerts = await _alerts(db_pool)
    async with db_pool.connection() as conn:
        google = await token_state(conn, "shared")
        microsoft = await token_state(conn, "shared", "microsoft")

    assert [text.split()[1] for text in alerts] == ["Google", "Microsoft"]
    assert google.needs_reauthorization
    assert microsoft.needs_reauthorization


class _Broken:
    """A signed-in account whose check fails in a way nobody planned for."""

    def is_signed_in(self) -> bool:
        return True

    async def check(self) -> None:
        raise OSError("token file unreadable")


async def test_an_unexpected_failure_of_one_account_does_not_skip_the_next(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-6.7: an OSError of one account is logged; the next is still checked, then the run fails."""
    google = _Google()
    google.answers["owner"] = REVOKED
    async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as http:
        tokens: dict[str, Any] = {"broken": _Broken(), **_tokens(http, tmp_path, ("owner",))}
        with pytest.raises(TokenChecksFailed, match="1 Google token checks failed"):
            await watch_tokens(db_pool, _profiles(), tokens, None, provider="google")

    assert len(await _alerts(db_pool)) == 1
    assert "OSError" in caplog.text
