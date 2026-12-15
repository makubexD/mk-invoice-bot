"""Admin, Ajustes, Captura: what each flow downloads, over the file's ``required_docs`` (R-A41, E-D723)."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.capture_docs import capture_flows, docs_key, effective_flow
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.usefixtures("empty_settings")
_ASYNC = pytest.mark.asyncio(loop_scope="session")
_CFG = load_config(EXAMPLE_CONFIG)
_GOOGLE = "personal_google"


class _Control:
    """The app's control, reduced to what the Captura screen asks."""

    def capture_flows(self) -> Any:
        return capture_flows(_CFG)


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(db_pool: Pool, tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Chat]:
    """The owner's chat with the admin alone."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    deps = ModuleDeps(cast(Any, object()), _CFG.owner.ruc, control=cast(Any, _Control()))
    erp = await erp_wiring(db_pool, tmp_path, _CFG, AVAILABLE, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _list(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    [settings] = await chat.press(menu, "Ajustes")
    [listed] = await chat.press(settings, "Captura")
    return listed


async def _card(chat: Chat, flow: str) -> OutboundMessage:
    [card] = await chat.press(await _list(chat), _CFG.flows[flow].label[:20])
    return card


async def _stored(db_pool: Pool) -> dict[str, object]:
    async with db_pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


@_ASYNC
async def test_the_list_has_the_flows_that_fetch_and_the_file_choice(chat: Chat) -> None:
    """R-A41: a flow that fetches nothing has no row; each row shows what the file requires."""
    listed = await _list(chat)

    assert listed.rule_id == "AD-871"
    fetching = [flow.label[:20] for flow in _CFG.flows.values() if flow.fetchers]
    assert titles(listed) == [*fetching, "Volver"]
    assert [button.description for button in listed.buttons if button.title == fetching[0]] == ["Solo el PDF"]


@_ASYNC
async def test_a_choice_is_stored_audited_and_applies_without_a_restart(chat: Chat, db_pool: Pool) -> None:
    """R-A41, E-D723: one press stores the code and its audit row; the flow then requires that kind."""
    card = await _card(chat, _GOOGLE)
    assert card.rule_id == "AD-872"
    assert "Solo el PDF" in card.text
    assert titles(card) == ["Solo el XML", "El PDF y el XML", "Volver"]

    [saved] = await chat.press(card, "Solo el XML")

    assert saved.rule_id == "AD-878"
    assert await _stored(db_pool) == {docs_key(_GOOGLE): "xml"}
    async with db_pool.connection() as conn:
        flow = await effective_flow(conn, _GOOGLE, _CFG.flows[_GOOGLE])
        cur = await conn.execute("SELECT subject FROM k_audit WHERE action = 'capture_docs_changed'")
        assert await cur.fetchall() == [(docs_key(_GOOGLE),)]
    assert flow.required_docs == ["xml"]
    assert "Original" in titles(await _card(chat, _GOOGLE))


@_ASYNC
async def test_original_removes_the_choice_and_the_file_applies_again(chat: Chat, db_pool: Pool) -> None:
    """R-A41: "Original" deletes the row, so the file's list is read again."""
    await chat.press(await _card(chat, _GOOGLE), "El PDF y el XML")
    [removed] = await chat.press(await _card(chat, _GOOGLE), "Original")

    assert removed.rule_id == "AD-653"
    assert await _stored(db_pool) == {}
    async with db_pool.connection() as conn:
        flow = await effective_flow(conn, _GOOGLE, _CFG.flows[_GOOGLE])
    assert flow.required_docs == _CFG.flows[_GOOGLE].required_docs


@_ASYNC
async def test_an_admin_who_is_not_the_owner_cannot_change_a_choice(chat: Chat, db_pool: Pool) -> None:
    """R-A35, R-A41: a choice press from an admin says AD-156 and stores and audits nothing."""
    card = await _card(chat, _GOOGLE)
    chat.role = "admin"

    [refused] = await chat.press(card, "Solo el XML")

    assert refused.rule_id == "AD-156"
    assert await _stored(db_pool) == {}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'capture_docs_changed'")
        assert await cur.fetchone() == (0,)
