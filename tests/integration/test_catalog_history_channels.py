"""A record's "Historial" and "Restaurar versión" on both channels, for the person who cleans up (R-C27)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration import catalog_chat
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, products
from invoicebot.modules.catalog.normalize import load_dictionary, normalize

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime.now(UTC)
CLEANER_WHATSAPP = "51900000045"
CLEANER_TELEGRAM = 45


@pytest_asyncio.fixture(loop_scope="session")
async def cleaner(db_pool: Pool, clean_catalog_chat: None, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: F811
    """Return the id of a database person holding only ``catalogo``."""
    async with db_pool.connection() as conn:
        person = await store.add_db_person(
            conn, "Eva Ejemplo", telegram_user_id=CLEANER_TELEGRAM, whatsapp=CLEANER_WHATSAPP, now=NOW
        )
        await store.grant(conn, person.profile_id, "catalogo", OWNER, NOW)
    monkeypatch.setitem(catalog_chat._CHANNEL_IDS, person.profile_id, (CLEANER_WHATSAPP, CLEANER_TELEGRAM))
    return person.profile_id


@pytest.fixture(params=CHANNELS)
def channel(request: pytest.FixtureRequest) -> Channel:
    """Run each test once per channel."""
    value: Channel = request.param
    return value


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel, cleaner: str) -> CatalogChat:
    """Return the cleaner's chat."""
    deps = ModuleDeps(catalog_fake_sunat(), COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=cleaner)


async def _supplier(pool: Pool) -> int:
    """Add a supplier and rename it, so it has two versions."""
    async with pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, "Gaseosas", actor=OWNER, now=NOW)
        new = parties.NewSupplier(
            "20000000010", "Bebidas Ejemplo", None, None, None, None, "unverified", None, (category.id,)
        )
        supplier = await parties.add_supplier(conn, new, actor=OWNER, now=NOW)
        await parties.update_party(conn, supplier.id, {"short_name": "Bebidas SAC"}, actor=OWNER, now=NOW)
        return supplier.id


async def test_the_history_lists_versions_and_a_restore_puts_the_record_back(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C27: Historial, a version, the confirmation and the restore, with the new version at the top."""
    supplier = await _supplier(db_pool)
    [card] = await chat.press(f"cat_supplier_{supplier}")
    history_id = f"cat_history_supplier_{supplier}"
    [listed] = await chat.press(history_id)
    original = listed.buttons[-2]  # the last row but "Volver": the oldest version
    [shown] = await chat.press(original.id)
    [asked] = await chat.press(shown.buttons[0].id)
    [done] = await chat.press(asked.buttons[0].id)
    [after] = await chat.press(history_id)

    assert history_id in [b.id for b in card.buttons]
    assert [b.title for b in card.buttons][-1] == "Volver"
    assert listed.rule_id == "CA-556"
    assert len(listed.buttons) <= 10
    assert shown.rule_id == "CA-557"
    assert [b.title for b in shown.buttons] == ["Restaurar versión", "Volver"]
    assert asked.rule_id == "CA-558"
    assert [b.title for b in asked.buttons] == ["Sí, restaurar", "Volver"]
    assert done.rule_id == "CA-559"
    assert len(after.buttons) == len(listed.buttons) + 1
    async with db_pool.connection() as conn:
        party = await parties.get_party(conn, supplier)
    assert party is not None
    assert party.short_name == "Bebidas Ejemplo"


async def test_the_home_lists_recent_changes_of_any_record(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C27: the home's Historial shows the latest changes, and a version opens from it."""
    await _supplier(db_pool)
    [home] = await chat.press("cat_home")
    [recent] = await chat.press("cat_recent")
    [shown] = await chat.press(recent.buttons[0].id)

    assert "cat_recent" in [b.id for b in home.buttons]
    assert recent.rule_id == "CA-562"
    assert recent.buttons[0].title.startswith("editado")
    assert shown.rule_id == "CA-557"


async def test_a_yes_of_an_earlier_question_asks_again_and_restores_nothing(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C27: a "Sí, restaurar" pressed without its question open asks again and writes nothing."""
    supplier = await _supplier(db_pool)
    [listed] = await chat.press(f"cat_history_supplier_{supplier}")
    version = listed.buttons[-2].id.rsplit("_", 1)[1]

    [answer] = await chat.press(f"cat_restoreok_{version}")

    async with db_pool.connection() as conn:
        party = await parties.get_party(conn, supplier)
    assert answer.rule_id == "CA-558"
    assert party is not None
    assert party.short_name == "Bebidas SAC"


async def test_a_payees_history_is_not_listed_to_one_who_may_not_see_payees(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C18, R-C27: a forged "Historial" id of a payee opens the home, not its name and changes."""
    async with db_pool.connection() as conn:
        payee = await parties.add_vendor(conn, parties.NewVendor("Grifo Ejemplo"), actor=OWNER, now=NOW)

    [answer] = await chat.press(f"cat_history_vendor_{payee.id}")

    [home] = await chat.press("cat_home")
    assert answer.rule_id == home.rule_id
    assert "Grifo Ejemplo" not in answer.text


async def test_the_anexo_question_ends_in_volver_that_asks_the_services_again(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: CA-141 shows "Volver" last, and pressing it opens CA-140 without saving the branch."""
    supplier = await _supplier(db_pool)
    await chat.press(f"cat_newbranch_{supplier}")
    await chat.send("Norte")
    await chat.send("Av. Norte 1, Lima")
    [asked] = await chat.choose("cat_brsvc_done")

    [again] = await chat.press(asked.buttons[-1].id)

    assert asked.rule_id == "CA-141"
    assert asked.buttons[-1].title == "Volver"
    assert again.rule_id == "CA-140"
    assert again.buttons[-1].title == "Volver"
    async with db_pool.connection() as conn:
        assert await parties.branches(conn, supplier) == []


async def test_alias_choices_volver_opens_the_names_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-234 shows "Volver" last and it opens the product's names list without changing them."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, "Aguas", actor=OWNER, now=NOW)
        name = "Agua Demo 1 L"
        key = normalize(name, load_dictionary(None)).key
        product = await products.add_product(
            conn,
            products.NewProduct(name, category.id, "caja", "caja", 1, key, "typed", None),
            actor=OWNER,
            now=NOW,
        )
        raw = "Agua de ejemplo 1 L"
        await products.add_alias(
            conn, product.id, products.NewAlias(raw, raw.lower(), "typed"), actor=OWNER, now=NOW
        )
        aliases = await products.aliases(conn, product.id)
    alias_id = next(alias.id for alias in aliases if alias.raw == raw)
    await chat.press(f"cat_prodnames_{product.id}")
    [offered] = await chat.press(f"cat_prodalias_{product.id}_{alias_id}")

    [again] = await chat.press(offered.buttons[-1].id)

    assert offered.rule_id == "CA-234"
    assert [b.title for b in offered.buttons] == ["Hacer producto", "Quitar", "Cancelar", "Volver"]
    assert again.rule_id == "CA-231"
    async with db_pool.connection() as conn:
        assert raw in {alias.raw for alias in await products.aliases(conn, product.id)}
