"""``GET /google/callback``: what the chat sign-in does with what Google sends back (R-K42, R-6.5)."""

import base64
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pyrage  # type: ignore[import-untyped]
import pytest
import pytest_asyncio
from fastapi import FastAPI
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.api.google_callback import google_callback_router
from invoicebot.auth.google_oauth import OAuthClient
from invoicebot.auth.providers import DRIVE_FILE_SCOPE, google_token_path
from invoicebot.ops import google_signin as google_signin_ops
from invoicebot.ops.google_signin import ChatSignIn, finish
from invoicebot.store import google_signin

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

PINNED = "owner@example.com"
CODE = "synthetic-authorization-code"
REFRESH = "synthetic-refresh-token"
ADMIN = "yo"


@dataclass
class _Google:
    """A token endpoint whose answer a test sets."""

    email: str = PINNED
    refresh: str | None = REFRESH
    status: int = 200
    exchanged: list[dict[str, str]] = field(default_factory=list)

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/revoke"):
            return httpx.Response(200)
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        self.exchanged.append(form)
        claims = json.dumps({"email": self.email, "email_verified": True}).encode()
        payload = base64.urlsafe_b64encode(claims).decode().rstrip("=")
        body: dict[str, str] = {"id_token": f"h.{payload}.s", "scope": DRIVE_FILE_SCOPE}
        if self.refresh is not None:
            body["refresh_token"] = self.refresh
        return httpx.Response(self.status, json=body)


@dataclass
class _Bot:
    """The callback's app over a fake Google, with what it said."""

    pool: Pool
    google: _Google
    data_dir: Path
    client: httpx.AsyncClient
    #: Set by the fixture, which needs the bot to build it.
    deps: ChatSignIn | None = None
    said: list[tuple[str, str, str | None, dict[str, object]]] = field(default_factory=list)

    async def link(self, account: str = "owner") -> str:
        """Ask for a sign-in as the screen does; return its state."""
        request = google_signin.SignInRequest(account, (DRIVE_FILE_SCOPE,), "verifier", "telegram", ADMIN)
        async with self.pool.connection() as conn:
            return await google_signin.create(conn, request)

    async def back(self, **query: str) -> httpx.Response:
        return await self.client.get("/google/callback", params=query)

    @property
    def token_saved(self) -> bool:
        return google_token_path(self.data_dir, "owner").exists()


@pytest_asyncio.fixture(loop_scope="session")
async def bot(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Bot]:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM google_signin")
    google = _Google()
    app = FastAPI()
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(google.answer)) as out,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://bot") as into,
    ):
        found = _Bot(db_pool, google, tmp_path, into)

        async def say(
            conn: AsyncConnection[Any],
            channel: str,
            recipient: str,
            text_id: str,
            connect: str | None,
            **values: object,
        ) -> None:
            found.said.append((recipient, text_id, connect, values))

        deps = ChatSignIn(
            db_pool,
            out,
            OAuthClient("web-client", "web-secret"),
            {"owner": PINNED},
            "https://host.example.ts.net/google/callback",
            tmp_path,
            pyrage.x25519.Identity.generate(),
            say,
        )
        found.deps = deps
        app.include_router(google_callback_router(lambda *values: finish(deps, *values)))
        yield found


async def test_a_good_callback_saves_the_token_and_says_so(bot: _Bot) -> None:
    """R-K42, E-D695: the Web client's code is exchanged, the token kept and the asker told."""
    state = await bot.link()

    page = await bot.back(state=state, code=CODE)

    assert page.status_code == 200
    assert "Listo." in page.text
    assert page.headers["cache-control"] == "no-store"
    assert bot.token_saved
    [form] = bot.google.exchanged
    assert (form["client_id"], form["code_verifier"]) == ("web-client", "verifier")
    values = {"google": "owner", "mailbox": PINNED, "count": 0}
    assert bot.said == [(ADMIN, "AD-802", None, values)]


async def test_a_link_works_once(bot: _Bot) -> None:
    """R-K42: the second callback exchanges and says nothing."""
    state = await bot.link()
    await bot.back(state=state, code=CODE)

    page = await bot.back(state=state, code=CODE)

    assert page.status_code == 410
    assert "ya no sirve" in page.text
    assert len(bot.google.exchanged) == 1
    assert len(bot.said) == 1


@pytest.mark.parametrize("state", ["", "never-issued", "a" * 43])
async def test_an_unknown_state_says_nothing(bot: _Bot, state: str) -> None:
    """R-K42: nothing to tell, and nothing is asked of Google."""
    page = await bot.back(state=state, code=CODE)

    assert page.status_code == 410
    assert bot.google.exchanged == []
    assert bot.said == []


async def test_an_expired_link_says_so(bot: _Bot) -> None:
    """R-K42: after ten minutes of the database's clock the link is dead."""
    state = await bot.link()
    async with bot.pool.connection() as conn:
        await conn.execute("UPDATE google_signin SET expires_at = now() - interval '1 second'")

    page = await bot.back(state=state, code=CODE)

    assert "venció" in page.text
    assert bot.google.exchanged == []
    assert [(text_id, connect) for _, text_id, connect, _ in bot.said] == [("AD-803", "owner")]


async def test_a_denied_permission_exchanges_nothing(bot: _Bot) -> None:
    """R-K42: ``error`` ends the sign-in."""
    page = await bot.back(state=await bot.link(), error="access_denied")

    assert "No se dio el permiso." in page.text
    assert bot.google.exchanged == []
    assert [said[1] for said in bot.said] == ["AD-804"]


@pytest.mark.parametrize(
    ("answer", "text_id", "status"),
    [
        ({"email": "other@example.com"}, "AD-805", 403),
        ({"refresh": None}, "AD-806", 403),
        ({"status": 500}, "AD-807", 502),
    ],
    ids=["wrong_account", "no_refresh_token", "exchange_fails"],
)
async def test_a_sign_in_that_fails_saves_no_token(
    bot: _Bot, answer: dict[str, object], text_id: str, status: int
) -> None:
    """R-6.4, R-6.5: each failure has its page and message, with the button to try again."""
    for name, value in answer.items():
        setattr(bot.google, name, value)

    page = await bot.back(state=await bot.link(), code=CODE)

    assert page.status_code == status
    assert not bot.token_saved
    assert [(said[1], said[2]) for said in bot.said] == [(text_id, "owner")]


async def test_a_callback_that_cannot_get_its_turn_keeps_the_link(
    bot: _Bot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K42: a flood answers 503 without a query, and the link still works afterwards."""
    monkeypatch.setattr(google_signin_ops, "_TURN_S", 0.01)
    state = await bot.link()
    assert bot.deps is not None

    async with bot.deps.turn:
        busy = await bot.back(state=state, code=CODE)
    after = await bot.back(state=state, code=CODE)

    assert (busy.status_code, after.status_code) == (503, 200)


async def test_a_setup_error_from_google_is_not_reported_as_a_refusal(bot: _Bot) -> None:
    """R-K42: only "access_denied" means the person said no."""
    await bot.back(state=await bot.link(), error="invalid_scope")

    assert [text_id for _, text_id, _, _ in bot.said] == ["AD-807"]


@pytest.mark.parametrize("name", ["state", "code", "error"])
async def test_a_long_value_is_refused_before_the_database(bot: _Bot, name: str) -> None:
    """R-K42: each value is capped at 2 KB."""
    state = await bot.link()

    page = await bot.back(**{"state": state, "code": CODE, name: "x" * 2049})

    assert page.status_code == 400
    assert "x" * 100 not in page.text
    async with bot.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM google_signin WHERE used_at IS NOT NULL")
        assert await cur.fetchone() == (0,)


async def test_no_page_log_or_message_holds_a_secret(bot: _Bot, caplog: pytest.LogCaptureFixture) -> None:
    """R-9.16: the code, the state and the token stay out of pages, logs and messages."""
    caplog.set_level(logging.DEBUG)
    state = await bot.link()

    page = await bot.back(state=state, code=CODE)

    # The test's own client logs the address it opens, as a browser would know it.
    logged = [r.getMessage() for r in caplog.records if "https://bot/" not in r.getMessage()]
    seen = page.text + "".join(logged) + repr(bot.said)
    assert [secret for secret in (CODE, state, REFRESH, PINNED + " ", "web-secret") if secret in seen] == []
