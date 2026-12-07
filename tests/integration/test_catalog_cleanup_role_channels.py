"""A person who only cleans up the catalog: what the area ``catalogo`` opens, and what it does not.

Real Bot API and Meta payloads through the ERP front door, for a database person (R-C22).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, doubts, parties, products
from invoicebot.modules.catalog.match import DoubtCandidate

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime.now(UTC)
CLEANER_WHATSAPP = "51900000044"
CLEANER_TELEGRAM = 44
ACCOUNT = "191-0000000-0-00"


async def _add_cleaner(pool: Pool, monkeypatch: pytest.MonkeyPatch) -> str:
    """Add a database person with no area and give the harness their synthetic channel ids."""
    async with pool.connection() as conn:
        person = await store.add_db_person(
            conn, "Eva Ejemplo", telegram_user_id=CLEANER_TELEGRAM, whatsapp=CLEANER_WHATSAPP, now=NOW
        )
    ids = (CLEANER_WHATSAPP, CLEANER_TELEGRAM)
    monkeypatch.setitem(catalog_chat._CHANNEL_IDS, person.profile_id, ids)
    return person.profile_id


@pytest_asyncio.fixture(loop_scope="session")
async def cleaner(db_pool: Pool, clean_catalog_chat: None, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: F811
    """Return the id of a database person holding only ``catalogo``."""
    person = await _add_cleaner(db_pool, monkeypatch)
    async with db_pool.connection() as conn:
        await store.grant(conn, person, "catalogo", OWNER, NOW)
    return person


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str) -> CatalogChat:
    deps = ModuleDeps(catalog_fake_sunat(), COMPANY_RUC)
    return CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)


@pytest.fixture(params=CHANNELS)
def channel(request: pytest.FixtureRequest) -> Channel:
    """Run each test once per channel."""
    value: Channel = request.param
    return value


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel, cleaner: str) -> CatalogChat:
    """Return the cleaner's chat."""
    return _chat(db_pool, tmp_path, channel, cleaner)


async def _seed(pool: Pool) -> dict[str, int]:
    """Add a supplier with a bank account and a contact, three products, a nickname and a doubt."""
    async with pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, "Gaseosas", actor=OWNER, now=NOW)
        empty = await parties.add_category(conn, group.id, "Aguas", actor=OWNER, now=NOW)
        new = parties.NewSupplier(
            ruc="20000000010",
            short_name="Bebidas Ejemplo",
            legal_name="BEBIDAS EJEMPLO S.A.C.",
            estado="ACTIVO",
            condicion="HABIDO",
            address=None,
            verification="verified",
            checked_at=NOW,
            category_ids=[category.id],
        )
        supplier = await parties.add_supplier(conn, new, actor=OWNER, now=NOW)
        bank = parties.Bank("Banco Ejemplo", ACCOUNT, "PEN")
        await parties.update_party(conn, supplier.id, {"bank": bank}, actor=OWNER, now=NOW)
        person = parties.NewContact("Jorge", "Ventas", None, "999000002")
        contact = await parties.add_contact(conn, supplier.id, person, actor=OWNER, now=NOW)
        ids = {"supplier": supplier.id, "contact": contact.id, "empty": empty.id}
        for key, name in (("menta", "Galleta Menta"), ("fresa", "Galleta Fresa"), ("coco", "Galleta Coco")):
            product = products.NewProduct(name, category.id, "caja", "caja", 1, name.lower(), "typed", None)
            ids[key] = (await products.add_product(conn, product, actor=OWNER, now=NOW)).id
        nickname = products.NewAlias("Surtida Dulce", "surtida dulce", "typed")
        await products.add_alias(conn, ids["menta"], nickname, actor=OWNER, now=NOW)
        ids["nickname"] = next(
            a.id for a in await products.aliases(conn, ids["menta"]) if a.raw == nickname.raw
        )
        await doubts.add_doubts(conn, ids["menta"], [DoubtCandidate(ids["coco"], 0.8, "similar")])
        doubt = await doubts.next_doubt(conn, skip=())
        assert doubt is not None
        ids["doubt"] = doubt.id
        return ids


async def _actions_by(pool: Pool, actor: str) -> list[str]:
    """Return the actions ``actor`` has audit rows for, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT action FROM k_audit WHERE actor_profile_id = %s ORDER BY id", (actor,)
        )
        return [row[0] for row in await cur.fetchall()]


async def _written(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit")
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def _account(pool: Pool, party_id: int) -> str:
    async with pool.connection() as conn:
        party = await parties.get_party(conn, party_id)
    assert party is not None
    assert party.bank is not None
    return party.bank.account


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def test_the_command_opens_the_home_and_salir_leaves(
    chat: CatalogChat, db_pool: Pool, cleaner: str
) -> None:
    """R-C1, R-C3: "/catalogo" shows the home headed "Catálogo"; its last row "Salir" ends the focus."""
    [home] = await chat.send("/catalogo")

    [left] = await chat.press("cat_exit")

    assert home.rule_id == "CA-001"
    assert home.text.startswith("Catálogo\n")
    assert [b.title for b in home.buttons][-1] == "Salir"
    assert left.rule_id == "CA-210"
    async with db_pool.connection() as conn:
        assert await store.get_focus(conn, cleaner) is None


async def test_admin_stays_closed(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C3: neither "/admin" nor a pressed Admin button opens anything, and nothing is written."""
    await chat.send("/catalogo")
    before = await _written(db_pool)

    typed = await chat.send("/admin")
    pressed = await chat.press("ad_menu")

    assert _rules(typed) == ["K-002"]
    assert _rules(pressed) == ["K-002"]
    assert await _written(db_pool) == before


async def test_the_bank_account_is_not_offered_or_changed(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C18: the card has no bank row, and a pressed bank id changes nothing."""
    ids = await _seed(db_pool)
    [card] = await chat.press(f"cat_supplier_{ids['supplier']}")
    before = await _written(db_pool)

    [refused, home] = await chat.press(f"cat_supbank_{ids['supplier']}")
    await chat.send("Otro Banco")
    await chat.press("cat_supbankcur_usd")
    await chat.send("000-1111111-1-11")

    assert "Cuenta bancaria" not in [b.title for b in card.buttons]
    assert (refused.rule_id, home.rule_id) == ("CA-219", "CA-001")
    assert await _account(db_pool, ids["supplier"]) == ACCOUNT
    assert await _written(db_pool) == before


async def test_every_cleanup_action_works_and_is_audited_as_them(
    chat: CatalogChat, db_pool: Pool, cleaner: str
) -> None:
    """R-C18, R-C19: each cleanup tool succeeds for ``catalogo`` with one audit row under their id."""
    ids = await _seed(db_pool)
    menta, fresa, supplier, contact = ids["menta"], ids["fresa"], ids["supplier"], ids["contact"]

    async def press(*pressed: str) -> None:
        for button_id in pressed:
            await chat.press(button_id)

    # Merge and separate.
    await press(f"cat_product_{menta}", f"cat_prodmerge_{menta}")
    await chat.send("galleta fresa")
    await press(f"cat_prodother_{fresa}", f"cat_produnite_{fresa}")
    await press(f"cat_prodnames_{menta}", f"cat_prodpart_{fresa}", f"cat_prodsep_{fresa}")
    # A name becomes a product.
    pair = f"{menta}_{ids['nickname']}"
    await press(f"cat_prodalias_{pair}", f"cat_aliassplit_{pair}")
    # Hide and show a product and a category.
    await press(f"cat_prodhide_{fresa}", f"cat_prodhide_yes_{fresa}", f"cat_prodhide_show_{fresa}")
    await press("cat_categories", "cat_catact_hide")
    await chat.choose(f"cat_catpick_hide{ids['empty']}")
    await press(f"cat_catyes_{ids['empty']}", f"cat_catshow_{ids['empty']}")
    # Answer a doubt.
    await press("cat_doubts", f"cat_doubts_distinct_{ids['doubt']}")
    # Edit and remove a contact.
    await press(f"cat_conedit_{supplier}_{contact}")
    await chat.send("Jorge Ruiz")
    await chat.choose("cat_conrole_sales")
    await chat.send("no")
    await press(f"cat_condel_{supplier}_{contact}", f"cat_conyes_{supplier}_{contact}")

    done = await _actions_by(db_pool, cleaner)
    expected = {
        "product_merged": 1,
        "product_unmerged": 1,
        "alias_removed": 1,
        "doubt_answered": 1,
        "contact_edited": 1,
        "contact_removed": 1,
    }
    assert {action: done.count(action) for action in expected} == expected
    # The product and the category each; the split also added a product.
    assert (done.count("hidden"), done.count("shown")) == (2, 2)
    assert done.count("product_added") == 1


async def test_taking_catalogo_away_closes_an_old_button(
    chat: CatalogChat, db_pool: Pool, cleaner: str
) -> None:
    """R-C1: after "Quitar Catálogo", a button already on screen opens and writes nothing."""
    ids = await _seed(db_pool)
    await chat.press(f"cat_product_{ids['fresa']}")
    await chat.press(f"cat_prodhide_{ids['fresa']}")
    async with db_pool.connection() as conn:
        assert await store.revoke(conn, cleaner, "catalogo")
    before = await _written(db_pool)

    refused = await chat.press(f"cat_prodhide_yes_{ids['fresa']}")

    assert _rules(refused) == ["K-002"]
    assert await _written(db_pool) == before


async def test_a_cover_lends_catalogo_until_its_date(
    db_pool: Pool, tmp_path: Path, channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-C1, R-K23: through a cover the catalog opens, and closes when the cover ends."""
    person = await _add_cleaner(db_pool, monkeypatch)
    ends = NOW + timedelta(days=1)
    async with db_pool.connection() as conn:
        cover = store.Cover(person, OWNER, frozenset({"catalogo"}), ends)
        await store.add_cover(conn, cover, OWNER, NOW)
    chat = _chat(db_pool, tmp_path, channel, person)

    during = await chat.send("/catalogo")
    chat.at(ends + timedelta(minutes=1))
    after = await chat.send("/catalogo")

    assert _rules(during) == ["CA-001"]
    assert _rules(after) == ["K-002"]


async def test_the_owners_home_goes_back_to_admin_and_offers_the_bank(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C3, R-C18: the admin keeps "Volver" on the home and the bank row on a supplier."""
    ids = await _seed(db_pool)
    chat = _chat(db_pool, tmp_path, channel, OWNER)

    [home] = await chat.send("/catalogo")
    [card] = await chat.press(f"cat_supplier_{ids['supplier']}")

    assert [b.title for b in home.buttons][-1] == "Volver"
    assert home.buttons[-1].id == "ad_menu"
    assert "Cuenta bancaria" in [b.title for b in card.buttons]
