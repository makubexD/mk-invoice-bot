"""Admin → Ajustes → Google: the accounts and the sign-in link (R-K42, R-K44)."""

from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pyrage  # type: ignore[import-untyped]
import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot import app
from invoicebot.auth.google_consent import pkce_challenge
from invoicebot.auth.google_oauth import GoogleTokens, OAuthClient, OAuthClients, save_refresh_token
from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    DRIVE_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    SHEETS_SCOPE,
    google_token_path,
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.erp_seams import LateSeams
from invoicebot.kernel.module_control import GoogleAccount, GoogleState
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.usefixtures("empty_settings")
_ASYNC = pytest.mark.asyncio(loop_scope="session")

_URL = "https://accounts.google.com/o/oauth2/v2/auth?state=abc"
_REDIRECT = "https://host.example.ts.net/google/callback"


class _Control:
    """The port's fake: only what the Google screen asks."""

    def __init__(self) -> None:
        self.states: list[GoogleAccount] | None = [
            GoogleAccount("invoices_a", "invoices@example.com", GoogleState.OK),
            GoogleAccount(
                "owner",
                "owner@example.com",
                GoogleState.MISSING,
                (GMAIL_COMPOSE_SCOPE, SHEETS_SCOPE, "https://www.googleapis.com/auth/other"),
            ),
        ]
        self.asked: list[tuple[str, str, str]] = []

    async def google_states(self, stored: Sequence[object]) -> Sequence[GoogleAccount] | None:
        return self.states

    async def google_link(
        self, conn: Any, account: str, channel: str, recipient: str
    ) -> tuple[str, str] | None:
        self.asked.append((account, channel, recipient))
        return ("owner@example.com", _URL) if account == "owner" else None


@pytest.fixture
def control() -> _Control:
    return _Control()


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(
    db_pool: Pool, tmp_path: Path, control: _Control, request: pytest.FixtureRequest
) -> AsyncIterator[Chat]:
    """The owner's chat with the admin alone."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)
    deps = ModuleDeps(cast(Any, object()), cfg.owner.ruc, control=cast(Any, control))
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _screen(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Ajustes")
    assert len(home.buttons) <= 10
    [screen] = await chat.press(home, "Google")
    return screen


@_ASYNC
async def test_google_screen_lists_accounts_with_a_button_only_where_needed(chat: Chat) -> None:
    """R-K44: a connected account has no button; one missing a permission has."""
    screen = await _screen(chat)

    assert screen.rule_id == "AD-800"
    assert "invoices_a (invoices@example.com): conectada, permisos al día" in screen.text
    assert (
        "owner (owner@example.com): falta permiso para redactar correos, hojas de cálculo, other"
        in screen.text
    )
    assert titles(screen) == ["Conectar owner", "Volver"]


@_ASYNC
async def test_google_screen_with_the_feature_off_says_so_without_buttons(
    chat: Chat, control: _Control
) -> None:
    """R-K44: with no Web client there is nothing to press."""
    control.states = None

    screen = await _screen(chat)

    assert screen.rule_id == "AD-814"
    assert titles(screen) == ["Volver"]


@_ASYNC
async def test_google_connect_press_sends_the_address_as_a_link(chat: Chat, control: _Control) -> None:
    """R-K42: the button asks for one request by this person and carries Google's address."""
    [answer] = await chat.press(await _screen(chat), "Conectar owner")

    assert answer.rule_id == "AD-801"
    assert "owner@example.com" in answer.text
    assert [(link.title, link.url) for link in answer.links] == [("Abrir Google", _URL)]
    assert control.asked == [("owner", chat.channel, OWNER)]


@_ASYNC
async def test_google_connect_press_from_the_alert_sends_the_link_without_the_menu(
    chat: Chat, control: _Control
) -> None:
    """R-K42, BR-D28: the alert's button works with no /admin first."""
    [answer] = await chat.send(button_id="ad_g_connect_owner")

    assert answer.rule_id == "AD-801"
    assert [link.url for link in answer.links] == [_URL]
    assert control.asked == [("owner", chat.channel, OWNER)]


@_ASYNC
async def test_google_connect_press_for_a_gone_account_lists_them_again(chat: Chat) -> None:
    """R-K42: an old button of an account that is no longer configured changes nothing."""
    [answer] = await chat.send(button_id="ad_g_connect_gone")

    assert answer.rule_id == "AD-800"


@_ASYNC
async def test_google_buttons_pressed_without_admin_do_nothing(chat: Chat, control: _Control) -> None:
    """R-A1: only the admin reaches the screen or asks for a link."""
    chat.person = "luis"

    answers = await chat.send(button_id="ad_g_connect_owner")

    assert [a.rule_id for a in answers if a.rule_id in ("AD-800", "AD-801")] == []
    assert control.asked == []


def _app_control(tmp_path: Path, late: LateSeams) -> tuple[Any, Any]:
    cfg = load_config(EXAMPLE_CONFIG)
    assert cfg.google is not None
    google = cfg.google.model_copy(update={"web_client_id": "web-id", "signin_redirect_url": _REDIRECT})
    cfg = cfg.model_copy(update={"google": google})
    control = app._AppModuleControl(
        cast(Any, None),
        cfg,
        cast(Any, SimpleNamespace(config_path=tmp_path / "config.yaml")),
        cast(Any, None),
        cast(Any, None),
        late.tokens,
        (),
        cast(Any, None),
        late,
        (OAuthClient("web-id", "web-secret"), _REDIRECT),
    )
    return control, cfg


@_ASYNC
async def test_google_link_stores_one_request_and_keeps_secrets_out_of_the_address(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K42: the address holds the challenge, never the verifier or the client secret."""
    control, cfg = _app_control(tmp_path, LateSeams())
    account, mailbox = sorted(cfg.google.accounts.items())[0]
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM google_signin")
        found = await control.google_link(conn, account, "telegram", OWNER)
        cur = await conn.execute("SELECT account, verifier, recipient FROM google_signin")
        rows = await cur.fetchall()

    assert found is not None
    [(stored_account, verifier, recipient)] = rows
    query = parse_qs(urlsplit(found[1]).query)
    assert (stored_account, recipient) == (account, OWNER)
    assert found[0] == mailbox
    assert query["login_hint"] == [mailbox]
    assert query["redirect_uri"] == [_REDIRECT]
    assert query["client_id"] == ["web-id"]
    assert query["code_challenge"] == [pkce_challenge(verifier)]
    assert query["state"][0]
    assert verifier not in found[1]
    assert "web-secret" not in found[1]


@_ASYNC
@pytest.mark.parametrize(
    ("signed_in", "status", "granted", "expected"),
    [
        (False, 200, "needed", GoogleState.SIGNED_OUT),
        (True, 200, "needed", GoogleState.OK),
        (True, 200, "identity", GoogleState.MISSING),
        (True, 200, "whole-drive", GoogleState.OK),
        (True, 400, "needed", GoogleState.SIGNED_OUT),
        (True, 503, "needed", GoogleState.UNKNOWN),
    ],
)
async def test_google_states_reads_the_grant_of_an_account(
    tmp_path: Path, signed_in: bool, status: int, granted: str, expected: GoogleState
) -> None:
    """R-K44: the state comes from the token file and the scope a refresh answers."""
    late = LateSeams()
    control, cfg = _app_control(tmp_path, late)
    scopes_of = app._google_scopes(cfg, tmp_path, ())
    needed = {scope for name in cfg.google.accounts for scope in scopes_of(name)}
    answered = {
        "needed": needed,
        "identity": {"openid"},
        "whole-drive": needed - {DRIVE_FILE_SCOPE} | {DRIVE_SCOPE},
    }[granted]

    def answer(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, json={"error": "invalid_grant"})
        body = {"access_token": "t", "expires_in": 3600, "scope": " ".join(answered)}
        return httpx.Response(200, json=body)

    identity = pyrage.x25519.Identity.generate()
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        sources = {}
        for name in cfg.google.accounts:
            path = google_token_path(tmp_path, name)
            if signed_in:
                save_refresh_token(path, identity, "refresh")
            clients = OAuthClients(OAuthClient("desktop", "s"), None)
            sources[name] = GoogleTokens(http, clients, name, path, identity, 5.0)
        late.fill(cast(Any, None), sources)

        states = await control.google_states(())

    used = {one.name for one in states if DRIVE_FILE_SCOPE in scopes_of(one.name)}
    assert used
    assert {one.state for one in states if one.name in used} == {expected}
    lacking = {one.missing for one in states if one.name in used}
    assert (lacking == {()}) is (expected is not GoogleState.MISSING)
    if expected is GoogleState.MISSING:
        assert all(DRIVE_FILE_SCOPE in one and one == tuple(sorted(one)) for one in lacking)
