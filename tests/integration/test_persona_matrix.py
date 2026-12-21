"""Who may open each area's home, typed and by button, for every kind of persona (R-K6, R-K8, R-K35)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from integration import test_erp_join_requests as rig
from integration.test_erp_join_requests import (
    OWNER,
    OWNER_TELEGRAM,
    STRANGER,
    _Bot,
    erp_yaml,  # noqa: F401 - pytest fixture
    owner_prefers,  # noqa: F401 - pytest fixture
)
from invoicebot.kernel import store
from invoicebot.kernel.registry import AREA_TITLES

bot = rig.bot  # a fixture; bound by name so the tests' ``bot`` arguments are not a redefinition

pytestmark = [
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.parametrize("erp_yaml", ["enabled: [admin, catalog, sales, purchases]\n"], indirect=True),
]

#: Telegram id and expected allowed areas of each persona; None areas means no person in any table.
PERSONAS: dict[str, tuple[int, frozenset[str] | None]] = {
    "owner": (OWNER_TELEGRAM, frozenset({"admin", "catalogo", "ventas", "compras"})),
    "seller": (100000011, frozenset({"ventas"})),
    "buyer": (100000012, frozenset({"compras"})),
    "noareas": (100000013, frozenset()),
    "unknown": (STRANGER, None),
}


@dataclass(frozen=True)
class _Entry:
    """One area's home: its name, area, typed command and home button id."""

    name: str
    area: str
    command: str
    button: str


ENTRIES = (
    _Entry("admin", "admin", "/admin", "ad_view"),
    _Entry("catalog", "catalogo", "/catalogo", "cat_home"),
    _Entry("sales", "ventas", "/ventas", "ven_home"),
    _Entry("purchases", "compras", "/compras", "com_home"),
)


async def _participant(bot: _Bot, persona: str) -> tuple[int, str | None]:
    """Return the persona's Telegram id and profile id, adding the database person if it has one."""
    telegram_user_id, areas = PERSONAS[persona]
    if persona == "owner":
        return OWNER_TELEGRAM, OWNER
    if areas is None:
        return STRANGER, None
    async with bot.pool.connection() as conn:
        person = await store.add_db_person(
            conn, persona, telegram_user_id=telegram_user_id, now=datetime.now(UTC)
        )
        for area in sorted(areas):
            await store.grant(conn, person.profile_id, area, OWNER, datetime.now(UTC))
    bot.erp.services.db_senders.add(person)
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


async def _check_allowed(bot: _Bot, profile_id: str) -> None:
    replies = await bot.queued(profile_id)
    assert replies
    last = replies[-1]
    assert last["rule_id"] is not None
    assert last["rule_id"] != "K-002"
    _assert_no_traceback(replies)


async def _check_refused(bot: _Bot, profile_id: str, area: str, audit_before: int) -> None:
    reply = (await bot.queued(profile_id))[-1]
    assert reply["rule_id"] == "K-002"
    expected = bot.erp.services.registry.texts["K-002"].format(area=AREA_TITLES[area])
    assert reply["text"] == f"{AREA_TITLES[area]}\n{expected}"
    _assert_no_traceback([reply])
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
    """R-K6, R-K8, R-K35: each persona opens its own area's home, gets K-002 elsewhere, and an
    unknown sender is asked to join or told it lost access."""
    audit_before = await _audit_count(bot)
    sender, profile_id = await _participant(bot, persona)

    await _send(bot, entry, kind, sender)

    areas = PERSONAS[persona][1]
    if areas is None:
        await _check_unknown(bot, kind, audit_before)
    elif entry.area in areas:
        assert profile_id is not None
        await _check_allowed(bot, profile_id)
    else:
        assert profile_id is not None
        await _check_refused(bot, profile_id, entry.area, audit_before)
