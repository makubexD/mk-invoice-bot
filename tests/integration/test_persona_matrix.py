"""Who may open each area's home, typed or pressed, for every persona (R-K6, R-K12, R-K30, R-K35)."""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter names

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.sales_chat import SALES_SECTION, sales_deps, with_data_dir
from integration.test_erp_join_requests import (
    OWNER,
    OWNER_TELEGRAM,
    STRANGER,
    Pool,
    _Bot,
    build_bot,
    erp_yaml,  # noqa: F401 - pytest fixture
    owner_prefers,  # noqa: F401 - pytest fixture
)
from invoicebot.kernel import store
from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.handler import HOME_BUTTON as ADMIN_HOME_BUTTON
from invoicebot.modules.catalog import ids as catalog_ids

_PERSONA_KEYS: dict[str, Any] = {
    "operations_folder_id": "example-operations-folder-id",
    "mail": {"account": "ejemplo", "send_enabled": True},
    "modules": {"sales": SALES_SECTION},
}
_PERSONA_MODULES = ("admin", "catalog", "sales", "purchases")


@pytest_asyncio.fixture(loop_scope="session")
async def bot(db_pool: Pool, tmp_path: Path, erp_yaml: str, owner_prefers: str) -> AsyncIterator[_Bot]:
    """A bot with the persona areas' modules wired over the fakes sales and purchases need."""
    extra = "".join(f"{key}: {json.dumps(value)}\n" for key, value in _PERSONA_KEYS.items())
    deps = with_data_dir(sales_deps(), tmp_path)
    available = {name: AVAILABLE[name] for name in _PERSONA_MODULES}
    async for built in build_bot(
        db_pool, tmp_path, f"{erp_yaml.rstrip()}\n{extra}", owner_prefers, deps=deps, available=available
    ):
        yield built


pytestmark = [
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.parametrize("erp_yaml", ["enabled: [admin, catalog, sales, purchases]\n"], indirect=True),
]

#: Telegram id and expected allowed areas of each persona; None areas means no person in any table.
PERSONAS: dict[str, tuple[int, frozenset[str] | None]] = {
    "owner": (OWNER_TELEGRAM, frozenset({"admin", "catalogo", "ventas", "compras"})),
    "admin_helper": (100000014, frozenset({"admin"})),
    "seller": (100000011, frozenset({"ventas"})),
    "buyer": (100000012, frozenset({"compras"})),
    "noareas": (100000013, frozenset()),
    "unknown": (STRANGER, None),
}


@dataclass(frozen=True)
class _Entry:
    """One area's home: its name, area, typed command, home button id and reply rule id."""

    name: str
    area: str
    command: str
    button: str
    home_rule: str


ENTRIES = (
    _Entry("admin", "admin", "/admin", ADMIN_HOME_BUTTON, "AD-001"),
    _Entry("catalog", "catalogo", "/catalogo", catalog_ids.HOME_BUTTON, "CA-001"),
    _Entry("sales", "ventas", "/ventas", "ven_home", "VE-001"),
    _Entry("purchases", "compras", "/compras", "com_home", "CP-001"),
)


async def _participant(bot: _Bot, persona: str) -> tuple[int, str | None]:
    """Return the persona's Telegram id and profile id, adding the database person if it has one."""
    telegram_user_id, areas = PERSONAS[persona]
    if persona == "owner":
        return telegram_user_id, OWNER
    if areas is None:
        return telegram_user_id, None
    async with bot.pool.connection() as conn:
        person = await store.add_db_person(
            conn, persona, telegram_user_id=telegram_user_id, now=datetime.now(UTC)
        )
        for area in sorted(areas):
            await store.grant(conn, person.profile_id, area, OWNER, datetime.now(UTC))
    bot.erp.services.db_senders.add(person)  # shortcut: in memory like the join tests, not approved
    return telegram_user_id, person.profile_id


async def _send(bot: _Bot, entry: _Entry, kind: str, sender: int) -> None:
    if kind == "command":
        await bot.telegram(sender, text=entry.command)
    else:
        await bot.press(entry.button, sender)


async def _audit_count(bot: _Bot) -> int:
    [(count,)] = await bot.rows("SELECT count(*) FROM k_audit")
    return int(count)


def _assert_no_traceback(replies: list[dict[str, Any]]) -> None:
    for reply in replies:
        assert "Traceback" not in str(reply.get("text", ""))


async def _check_allowed(bot: _Bot, profile_id: str, expected_rule: str) -> None:
    [reply] = await bot.queued(profile_id)
    assert reply["rule_id"] == expected_rule
    _assert_no_traceback([reply])


async def _check_refused(bot: _Bot, profile_id: str, area: str, kind: str, audit_before: int) -> None:
    [reply] = await bot.queued(profile_id)
    assert reply["rule_id"] == "K-002"
    expected = bot.erp.services.registry.texts["K-002"].format(area=AREA_TITLES[area])
    assert reply["text"] == f"{AREA_TITLES[area]}\n{expected}"
    _assert_no_traceback([reply])
    assert await bot.queued() == []
    assert await bot.rows("SELECT 1 FROM k_focus WHERE profile_id = %s", profile_id) == []
    if kind == "press":
        assert [set(sent) for sent in bot.sent] == [{"callback_query_id"}]
    assert await _audit_count(bot) == audit_before


async def _check_unknown(bot: _Bot, kind: str, audit_before: int) -> None:
    texts = bot.erp.services.registry.texts
    if kind == "command":
        answers = bot.answers()
        assert [answer["text"] for answer in answers] == [texts["K-017"]]
        # The only queued message is the owner's notice of the request to join, not a home screen.
        assert [notice["rule_id"] for notice in await bot.queued()] == ["AD-140"]
        _assert_no_traceback(await bot.queued())
    else:
        [alert] = bot.sent
        assert alert["text"] == texts["K-020"]
        assert alert["show_alert"] is True
        assert await bot.queued() == []
        _assert_no_traceback([alert])
    assert await _audit_count(bot) == audit_before


@pytest.mark.parametrize("kind", ["command", "press"])
@pytest.mark.parametrize("entry", ENTRIES, ids=[entry.name for entry in ENTRIES])
@pytest.mark.parametrize("persona", list(PERSONAS))
async def test_persona_enters_only_the_homes_of_its_areas(
    bot: _Bot, persona: str, entry: _Entry, kind: str
) -> None:
    """R-K6, R-K12, R-K30, R-K35: each persona opens its own area's home, gets K-002 elsewhere, and
    an unknown sender asks to join by command or is alerted with K-020 on a press."""
    audit_before = await _audit_count(bot)
    sender, profile_id = await _participant(bot, persona)

    await _send(bot, entry, kind, sender)

    areas = PERSONAS[persona][1]
    if areas is None:
        await _check_unknown(bot, kind, audit_before)
    elif entry.area in areas:
        assert profile_id is not None
        await _check_allowed(bot, profile_id, entry.home_rule)
    else:
        assert profile_id is not None
        await _check_refused(bot, profile_id, entry.area, kind, audit_before)
