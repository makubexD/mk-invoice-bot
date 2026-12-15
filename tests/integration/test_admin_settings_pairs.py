"""Admin → Ajustes: a list of pairs, added and removed one at a time (admin spec R-A21)."""

from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, field_validator

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import PURCHASES, LiveSection, PairsKind, Setting
from invoicebot.kernel.registry import Module
from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

KEY = "shop.assembly"
SERVICES = {f"S{n}": f"Armado {n}" for n in range(1, 11)}
PRODUCTS = {f"P{n}": f"Caja {n}" for n in range(1, 11)}
PAIRS_YAML = """
enabled: [admin, shop]
modules:
  shop:
    assembly: [[S1, P1]]
"""
EMPTY_YAML = """
enabled: [admin, shop]
modules:
  shop: {}
"""
CATALOG = Catalog(
    "SH-",
    {"SH-1": "Armados", "SH-2": "el servicio", "SH-3": "el producto armado"},
    title="Tienda",
    kinds={"SH-1": LABEL},
)


class PairSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assembly: tuple[tuple[str, str], ...] = ()

    @field_validator("assembly")
    @classmethod
    def _one_pair_per_service(cls, pairs: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        services = [service for service, _ in pairs]
        if len(set(services)) != len(services):
            raise ValueError("a service has two pairs")
        return pairs


class NoListSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assembly: tuple[tuple[str, str], ...] | None = None


class Pairs(Shop):
    """A made-up module with one list of pairs over a made-up catalog."""

    known: dict[str, str]
    model: type[BaseModel] = PairSettings
    owner_only = False

    async def search(self, conn: AsyncConnection[Any], side: int, words: str) -> Sequence[tuple[str, str]]:
        names = SERVICES if side == 0 else PRODUCTS
        return [(i, name) for i, name in names.items() if words.casefold() in name.casefold()]

    async def names(self, conn: AsyncConnection[Any], ids: Sequence[str]) -> Mapping[str, str]:
        return {i: self.known[i] for i in ids if i in self.known}

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        self.known = {**SERVICES, **PRODUCTS}
        kind = PairsKind("SH-2", "SH-3", self.search, self.names)
        items = (Setting(KEY, PURCHASES, "SH-1", kind, owner_only=self.owner_only),)
        self.section = LiveSection(erp.modules["shop"], self.model.model_validate, items)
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


async def _started(db_pool: Pool, tmp_path: Path, yaml_text: str) -> Owner:
    shop = Pairs()
    return Owner(await start(db_pool, tmp_path, shop, yaml_text=yaml_text), shop)


async def _closed(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    yield await _started(db_pool, tmp_path, PAIRS_YAML)
    await _closed(db_pool)


@pytest_asyncio.fixture(loop_scope="session")
async def empty(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    yield await _started(db_pool, tmp_path, EMPTY_YAML)
    await _closed(db_pool)


async def _card(owner: Owner) -> OutboundMessage:
    [card] = await owner.say(button_id=f"ad_s_card_{KEY}")
    return card


async def _pick(owner: Owner, service: str, product: str) -> OutboundMessage:
    """Press "Agregar" and pick both sides; return what the second pick answered."""
    [ask] = await owner.press(await _card(owner), "Agregar")
    assert ask.rule_id == "AD-086"
    assert "el servicio" in ask.text
    [hits] = await owner.say(service)
    [second] = await owner.press(hits, service)
    assert "el producto armado" in second.text
    [hits] = await owner.say(product)
    [answer] = await owner.press(hits, product)
    return answer


async def _add(owner: Owner, service: str, product: str) -> OutboundMessage:
    preview = await _pick(owner, service, product)
    assert preview.rule_id == "AD-076", preview.text
    [done] = await owner.press(preview, "Guardar")
    return done


async def test_an_empty_list_offers_only_agregar(empty: Owner) -> None:
    """R-A21: nothing to remove yet."""
    card = await _card(empty)

    assert card.text.endswith("ninguno")
    assert titles(card) == ["Agregar", "Volver"]


async def test_a_list_that_is_none_is_shown_and_added_to(db_pool: Pool, tmp_path: Path) -> None:
    """R-A21: a module whose list defaults to None works like an empty one."""
    shop = Pairs()
    shop.model = NoListSettings
    owner = Owner(await start(db_pool, tmp_path, shop, yaml_text=EMPTY_YAML), shop)

    assert titles(await _card(owner)) == ["Agregar", "Volver"]
    assert (await _add(owner, "Armado 2", "Caja 3")).rule_id == "AD-091"
    assert await owner.rows() == {KEY: [["S2", "P3"]]}
    await _closed(db_pool)


async def test_a_pair_is_searched_picked_saved_and_audited(owner: Owner) -> None:
    """R-A21: each side is a button from the module's search, and the add is one audit row."""
    done = await _add(owner, "Armado 2", "Caja 3")

    assert done.rule_id == "AD-091"
    assert "Armado 2 → Caja 3" in done.text
    assert await owner.rows() == {KEY: [["S1", "P1"], ["S2", "P3"]]}
    assert await owner.audits() == [("setting_changed", KEY, {"added": ["S2", "P3"]})]
    assert "2. Armado 2 → Caja 3" in (await _card(owner)).text


async def test_a_search_with_no_result_says_so(owner: Owner) -> None:
    """R-A21: a typed id is not a pick."""
    await owner.press(await _card(owner), "Agregar")

    [none] = await owner.say("zzz")

    assert none.rule_id == "AD-042"
    assert await owner.rows() == {}


@pytest.mark.parametrize(
    ("service", "product"),
    [("Armado 1", "Caja 1"), ("Armado 1", "Caja 2")],
    ids=["repeated", "refused by the model"],
)
async def test_a_pair_the_module_refuses_saves_nothing(owner: Owner, service: str, product: str) -> None:
    """R-A21: a repeated pair and one the model refuses are not added."""
    answer = await _pick(owner, service, product)

    assert answer.rule_id == "AD-088"
    assert await owner.rows() == {}


async def test_a_product_gone_before_guardar_saves_nothing(owner: Owner) -> None:
    """R-A21: the pair is checked again when it is saved."""
    preview = await _pick(owner, "Armado 2", "Caja 3")
    assert isinstance(owner.shop, Pairs)
    del owner.shop.known["P3"]

    [answer] = await owner.press(preview, "Guardar")

    assert answer.rule_id == "AD-088"
    assert await owner.rows() == {}


async def test_a_pair_is_removed_confirmed_and_audited(owner: Owner) -> None:
    """R-A21: "Quitar" removes one pair, with one audit row."""
    await _add(owner, "Armado 2", "Caja 3")
    [which] = await owner.press(await _card(owner), "Quitar")
    assert which.rule_id == "AD-089"
    [confirm] = await owner.say(button_id=which.buttons[0].id)
    assert confirm.rule_id == "AD-090"

    [done] = await owner.press(confirm, "Sí, quitar")

    assert done.rule_id == "AD-092"
    assert await owner.rows() == {KEY: [["S2", "P3"]]}
    assert (await owner.audits())[-1] == ("setting_changed", KEY, {"removed": ["S1", "P1"]})


async def _owner_only_shop(db_pool: Pool, tmp_path: Path) -> tuple[Owner, Owner]:
    """The owner and another admin over a list of pairs only the owner may change."""
    shop = Pairs()
    shop.owner_only = True
    chat = await start(db_pool, tmp_path, shop, yaml_text=PAIRS_YAML)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('ana', 'admin', 'yo')"
        )
    return Owner(chat, shop), Owner(Chat(db_pool, chat.front_door, "telegram", person="ana"), shop)


async def _forget_windows(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient IN (%s, 'ana')", (OWNER,))


async def test_another_admin_cannot_keep_a_pair_of_an_owner_only_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-W5, R-A21: "Guardar" is refused for a non-owner; the owner's own add is accepted."""
    owner, ana = await _owner_only_shop(db_pool, tmp_path)

    preview = await _pick(ana, "Armado 2", "Caja 3")
    [refused] = await ana.press(preview, "Guardar")

    assert refused.rule_id == "AD-156"
    assert await owner.rows() == {}
    assert (await _add(owner, "Armado 2", "Caja 3")).rule_id == "AD-091"
    assert await owner.rows() == {KEY: [["S1", "P1"], ["S2", "P3"]]}
    await _forget_windows(db_pool)


async def test_another_admin_cannot_drop_a_pair_of_an_owner_only_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-W5, R-A21: "Sí, quitar" is refused for a non-owner; nothing is removed."""
    owner, ana = await _owner_only_shop(db_pool, tmp_path)
    [which] = await ana.press(await _card(ana), "Quitar")
    [confirm] = await ana.say(button_id=which.buttons[0].id)

    [refused] = await ana.press(confirm, "Sí, quitar")

    assert refused.rule_id == "AD-156"
    assert await owner.rows() == {}
    await _forget_windows(db_pool)


async def test_old_buttons_after_cancel_change_nothing(owner: Owner) -> None:
    """R-A21: a "Guardar" or "Sí, quitar" left behind only shows the card."""
    preview = await _pick(owner, "Armado 2", "Caja 3")
    await owner.press(preview, "Cancelar")
    await owner.press(preview, "Guardar")
    await owner.say(button_id=f"ad_s_drop_{KEY}")
    await owner.say(button_id="ad_s_row_0")

    assert await owner.rows() == {}
    assert await owner.audits() == []


async def test_an_older_button_does_not_act_on_a_newer_preview(owner: Owner) -> None:
    """R-A21: a "Guardar", a found product or a row of an earlier screen only shows the card."""
    older = await _pick(owner, "Armado 2", "Caja 3")
    await _pick(owner, "Armado 2", "Caja 2")

    [card] = await owner.press(older, "Guardar")

    assert card.rule_id == "AD-066"
    assert await owner.rows() == {}


async def test_an_older_row_does_not_pick_from_a_newer_list(owner: Owner) -> None:
    """R-A21: after the list changed, the old first row does not stand for the new first one."""
    await _add(owner, "Armado 2", "Caja 3")
    [old] = await owner.press(await _card(owner), "Quitar")
    [confirm] = await owner.say(button_id=old.buttons[0].id)
    await owner.press(confirm, "Sí, quitar")
    await owner.press(await _card(owner), "Quitar")

    [card] = await owner.say(button_id=old.buttons[0].id)

    assert card.rule_id == "AD-066"
    assert await owner.rows() == {KEY: [["S2", "P3"]]}


async def test_an_older_found_product_does_not_pick_from_a_newer_search(owner: Owner) -> None:
    """R-A21: a hit of an earlier search only shows the card."""
    await owner.press(await _card(owner), "Agregar")
    [older] = await owner.say("Armado 2")
    await owner.say("Armado 3")

    [card] = await owner.say(button_id=older.buttons[0].id)

    assert card.rule_id == "AD-066"


async def test_an_older_si_quitar_does_not_remove_the_newer_pick(owner: Owner) -> None:
    """R-A21: "Sí, quitar" removes only the pair its own message named."""
    await _add(owner, "Armado 2", "Caja 3")
    [which] = await owner.press(await _card(owner), "Quitar")
    [older] = await owner.say(button_id=which.buttons[0].id)
    [which] = await owner.press(await _card(owner), "Quitar")
    await owner.say(button_id=which.buttons[1].id)
    before = await owner.rows()

    [card] = await owner.press(older, "Sí, quitar")

    assert card.rule_id == "AD-066"
    assert await owner.rows() == before


async def test_a_pair_already_gone_is_not_removed_twice(owner: Owner) -> None:
    """R-A21: the list is read again before it is written."""
    await _add(owner, "Armado 2", "Caja 3")
    [which] = await owner.press(await _card(owner), "Quitar")
    [confirm] = await owner.say(button_id=which.buttons[0].id)
    async with owner.chat.pool.connection() as conn:
        await conn.execute("""UPDATE k_settings SET value = '[["S2", "P3"]]' WHERE key = %s""", (KEY,))

    [card] = await owner.press(confirm, "Sí, quitar")

    assert card.rule_id == "AD-066"
    assert await owner.rows() == {KEY: [["S2", "P3"]]}


async def test_ten_pairs_page_on_the_card_and_in_quitar(empty: Owner) -> None:
    """R-A21: eight to a page with "Más", on both lists."""
    for number in range(1, 11):
        await _add(empty, f"Armado {number}" if number < 10 else "Armado 10", f"Caja {number}")
    card = await _card(empty)
    assert "8. " in card.text
    assert "9. " not in card.text

    [second] = await empty.press(card, "Más")
    assert "9. Armado 9" in second.text

    [which] = await empty.press(second, "Quitar")
    [rest] = await empty.press(which, "Más")
    assert len([b for b in rest.buttons if b.id.startswith("ad_s_row_")]) == 2


async def test_original_restores_the_host_list(owner: Owner) -> None:
    """R-A16: "Original" removes the stored list."""
    await _add(owner, "Armado 2", "Caja 3")
    [question] = await owner.press(await _card(owner), "Original")

    [done] = await owner.press(question, "Sí, volver")

    assert done.rule_id == "AD-079"
    assert await owner.rows() == {}
