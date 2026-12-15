"""R-W5: Admin → Ajustes, a set of picks added and removed with one press (E-D461)."""

from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import PURCHASES, LiveSection, PicksKind, Setting
from invoicebot.kernel.registry import Module
from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

KEY = "shop.picked"
NAMES = {n: f"Clase {n}" for n in range(1, 11)}
YAML = """
enabled: [admin, shop]
modules:
  shop: {}
"""
CATALOG = Catalog("SH-", {"SH-1": "Clases"}, title="Tienda", kinds={"SH-1": LABEL})


class PickSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    picked: tuple[int, ...] | None = None


class Picks(Shop):
    """A made-up module with one set of picks whose default is the first class."""

    known: dict[int, str]
    owner_only = False

    async def options(self, conn: AsyncConnection[Any]) -> Sequence[tuple[int, str]]:
        return list(self.known.items())

    async def defaults(self, conn: AsyncConnection[Any]) -> Sequence[int]:
        return [1]

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        self.known = dict(NAMES)
        kind = PicksKind(self.options, self.defaults)
        items = (Setting(KEY, PURCHASES, "SH-1", kind, owner_only=self.owner_only),)
        self.section = LiveSection(erp.modules["shop"], PickSettings.model_validate, items)
        return Module(
            name="shop",
            area="admin",
            title="Tienda",
            commands=(),
            button_prefix="sh_",
            handle=_ignore,
            catalog=CATALOG,
            settings=self.section,
        )


async def _ignore(*_args: object) -> None:
    return None


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    shop = Picks()
    yield Owner(await start(db_pool, tmp_path, shop, yaml_text=YAML), shop)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _card(owner: Owner) -> OutboundMessage:
    [card] = await owner.say(button_id=f"ad_s_card_{KEY}")
    return card


async def test_an_unset_value_shows_the_default_marked(owner: Owner) -> None:
    """R-W5: before any change the module's starting picks are the marked ones."""
    card = await _card(owner)

    assert titles(card)[:2] == ["✓ Clase 1", "Clase 2"]
    assert "Más" in titles(card)
    assert await owner.rows() == {}


async def test_a_press_adds_and_another_removes(owner: Owner) -> None:
    """R-W5: each press changes one pick and says so on the card."""
    [added] = await owner.press(await _card(owner), "Clase 2")
    assert await owner.rows() == {KEY: [1, 2]}
    assert "✓ Clase 2" in titles(added)

    # With "Más", the original and "Volver", WhatsApp takes no more than 10 rows.
    assert len(added.buttons) <= 10

    await owner.press(added, "✓ Clase 1")
    assert await owner.rows() == {KEY: [2]}


async def test_an_old_add_button_changes_nothing_more(owner: Owner) -> None:
    """R-W5: the button says add, so pressing it twice never removes."""
    first = await _card(owner)
    await owner.press(first, "Clase 2")
    await owner.press(first, "Clase 2")

    assert await owner.rows() == {KEY: [1, 2]}


async def test_a_pick_that_is_gone_is_dropped_from_the_set(owner: Owner) -> None:
    """R-W5: an option that no longer exists is neither shown nor kept."""
    await owner.press(await _card(owner), "Clase 2")
    shop = owner.shop
    assert isinstance(shop, Picks)
    del shop.known[1]

    await owner.press(await _card(owner), "Clase 3")

    assert await owner.rows() == {KEY: [2, 3]}


async def test_another_admin_cannot_change_an_owner_only_set(db_pool: Pool, tmp_path: Path) -> None:
    """R-W5: only the owner marks the set; another admin's press stores nothing."""
    shop = Picks()
    shop.owner_only = True
    chat = await start(db_pool, tmp_path, shop, yaml_text=YAML)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('ana', 'admin', 'yo')"
        )
    ana = Owner(Chat(db_pool, chat.front_door, "telegram", person="ana"), shop)

    [refused] = await ana.press(await _card(ana), "Clase 2")

    assert refused.rule_id == "AD-156"
    assert await ana.rows() == {}
    [group] = await ana.press(refused, "Volver")
    assert group.rule_id == "AD-065"
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = 'ana'")
