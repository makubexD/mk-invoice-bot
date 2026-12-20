"""Categories: the list by group, adding, renaming, moving and hiding, on both channels (R-C11)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, products

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)
FOOD = "Alimentos y bebidas"
PACKING = "Embalaje y logística"
EXPENSES = "Oficina"


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


@pytest_asyncio.fixture(loop_scope="session")
async def seeded(db_pool: Pool) -> dict[str, int]:
    """Return the ids of the two seeded groups and of three categories, Bebidas holding two products."""
    async with db_pool.connection() as conn:
        ids = {group.name: group.id for group in await parties.groups(conn)}
        for group, name in ((FOOD, "Bebidas"), (FOOD, "Panetones y dulces"), (PACKING, "Embalaje")):
            category = await parties.add_category(conn, ids[group], name, actor=OWNER, now=NOW)
            ids[name] = category.id
        for name in ("Producto uno", "Producto dos"):
            new = products.NewProduct(name, ids["Bebidas"], "caja", "caja", 6, name.lower(), "typed", None)
            await products.add_product(conn, new, actor=OWNER, now=NOW)
        return ids


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def _new_category(chat: CatalogChat, group_id: int, name: str) -> Replies:
    await chat.press("cat_catnew")
    await chat.choose(f"cat_catgroup_new{group_id}")
    return await chat.send(name)


async def _pick(chat: CatalogChat, action: str, category_id: int) -> Replies:
    [which] = await chat.press(f"cat_catact_{action}")
    assert which.rule_id == "CA-194"
    return await chat.choose(f"cat_catpick_{action}{category_id}")


async def _category_id(pool: Pool, name: str) -> int:
    async with pool.connection() as conn:
        [found] = [category for category in await parties.categories(conn) if category.name == name]
        return found.id


async def _renames(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'category_renamed'")
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def _supplier_toggles(chat: CatalogChat) -> list[str]:
    await chat.press("cat_newsupplier")
    await chat.send("20000000001")
    [categories] = await chat.send("Pallets Ejemplo")
    assert categories.rule_id == "CA-113"
    return [button.title for button in categories.buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_categories_are_listed_by_group(chat: CatalogChat, seeded: dict[str, int]) -> None:
    """R-C11: each group lists its categories with their product counts."""
    [listed] = await chat.press("cat_categories")

    assert listed.rule_id == "CA-190"
    assert "Catálogo · Categorías" in listed.text
    assert f"{FOOD}: Bebidas (2), Panetones y dulces (0)" in listed.text
    assert f"{PACKING}: Embalaje (0)" in listed.text
    assert [b.title for b in listed.buttons] == [
        "Nueva categoría",
        "Cambiar nombre",
        "Mover a otro grupo",
        "Ocultar",
        "Ocultas",
        "Volver",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_category_is_added_once(chat: CatalogChat, seeded: dict[str, int]) -> None:
    """R-C11: a category is added to a chosen group, and a name the group has is refused."""
    [asked] = await chat.press("cat_catnew")
    [name] = await chat.choose(f"cat_catgroup_new{seeded[FOOD]}")
    added, listed = await chat.send("Snacks")
    again = await _new_category(chat, seeded[FOOD], "Snacks")
    # The refusal keeps the question open: another name is taken straight away.
    other = await chat.send("Galletas")

    assert asked.rule_id == "CA-191"
    assert [b.id.rpartition("_")[0] for b in asked.buttons][:-1] == [
        f"cat_catgroup_new{seeded[g]}" for g in (FOOD, PACKING)
    ]
    assert asked.buttons[-1].title == "Volver"
    assert name.rule_id == "CA-131"
    assert added.rule_id == "CA-192"
    assert f"Snacks creada en {FOOD}." in added.text
    assert "Snacks (0)" in listed.text
    assert _rules(again) == ["CA-193"]
    assert f"Ya existe Snacks en {FOOD}." in again[0].text
    assert _rules(other) == ["CA-192", "CA-190"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_is_renamed_moved_and_hidden(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11, R-C16: renaming, moving and hiding a category change where it is listed."""
    await _new_category(chat, seeded[FOOD], "Snacks")
    snacks = await _category_id(db_pool, "Snacks")

    [ask_name] = await _pick(chat, "rename", snacks)
    renamed, after_rename = await chat.send("Piqueos")
    [ask_group] = await _pick(chat, "move", snacks)
    moved, after_move = await chat.choose(f"cat_catgroup_move{seeded[PACKING]}")
    await _pick(chat, "hide", snacks)
    hidden, after_hide = await chat.press(f"cat_catyes_{snacks}")
    toggles = await _supplier_toggles(chat)

    assert (ask_name.rule_id, ask_group.rule_id) == ("CA-171", "CA-191")
    # R-C11: both say which category was picked.
    assert ask_name.text.splitlines()[0] == "Catálogo · Snacks (Alimentos y bebidas)"
    # The move comes after the rename.
    assert ask_group.text.splitlines()[0] == "Catálogo · Piqueos (Alimentos y bebidas)"
    assert _rules(Replies([renamed, moved, hidden])) == ["CA-121", "CA-121", "CA-221"]
    assert "Panetones y dulces (0), Piqueos (0)" in after_rename.text
    assert await _renames(db_pool) == 1
    assert f"{PACKING}: Embalaje (0), Piqueos (0)" in after_move.text
    assert "Piqueos" not in after_hide.text
    assert "Embalaje" in toggles
    assert "Piqueos" not in toggles


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_taken_name_is_refused_on_rename_and_move(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11: a rename or a move onto a name the group has writes nothing."""
    await _new_category(chat, seeded[PACKING], "Bebidas")

    await _pick(chat, "rename", seeded["Panetones y dulces"])
    renaming = await chat.send("Bebidas")
    await _pick(chat, "move", seeded["Bebidas"])
    moving = await chat.choose(f"cat_catgroup_move{seeded[PACKING]}")
    [listed] = await chat.press("cat_categories")

    assert _rules(renaming) == ["CA-193"]
    assert _rules(moving) == ["CA-193"]
    assert f"Ya existe Bebidas en {PACKING}." in moving[0].text
    assert f"{FOOD}: Bebidas (2), Panetones y dulces (0)" in listed.text
    assert await _renames(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_expenses_group_is_not_offered_to_suppliers(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11: an expenses group is listed as such and its categories stay out of the supplier's."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_groups (name, purpose) VALUES (%s, 'expenses') RETURNING id", (EXPENSES,)
        )
        row = await cur.fetchone()
        assert row is not None
        await parties.add_category(conn, row[0], "Útiles", actor=OWNER, now=NOW)

    [listed] = await chat.press("cat_categories")
    [groups] = await chat.press("cat_catnew")
    [which] = await chat.press("cat_catact_hide")
    toggles = await _supplier_toggles(chat)

    assert f"{EXPENSES} (solo Gastos): Útiles" in listed.text
    assert [b.title for b in groups.buttons] == [FOOD, PACKING, "Volver"]
    assert "Útiles" not in [b.title for b in which.buttons]
    assert "Útiles" not in toggles
    assert "Embalaje" in toggles


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_rename_row_hides_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11: a row of the rename list does nothing once hiding is being asked."""
    await chat.press("cat_catact_rename")
    old_row = chat.button_for(f"cat_catpick_rename{seeded['Embalaje']}")
    await chat.press("cat_catact_hide")

    replies = await chat.press(old_row)

    assert _rules(replies) == ["CA-194"]
    assert await _category_id(db_pool, "Embalaje") == seeded["Embalaje"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_search_hit_opens_the_categories(chat: CatalogChat, seeded: dict[str, int]) -> None:
    """R-C4: a category found by searching opens the categories screen."""
    replies = await chat.press(f"cat_category_{seeded['Embalaje']}")

    assert _rules(replies) == ["CA-190"]


async def _hidden_names(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        return [category.name for category in await parties.hidden_categories(conn)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_hiding_asks_first_and_says_what_uses_the_category(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11, R-C16: the question counts products and suppliers; "Cancelar" hides nothing."""
    async with db_pool.connection() as conn:
        new = parties.NewSupplier(
            ruc="20000000010",
            short_name="Bebidas Ejemplo",
            legal_name=None,
            estado=None,
            condicion=None,
            address=None,
            verification="unverified",
            checked_at=None,
            category_ids=[seeded["Bebidas"]],
        )
        await parties.add_supplier(conn, new, actor=OWNER, now=NOW)

    [asked] = await _pick(chat, "hide", seeded["Bebidas"])
    [listed] = await chat.press("cat_categories")

    assert asked.rule_id == "CA-220"
    assert "Productos que la usan: 2. Proveedores: 1." in asked.text
    assert [b.title for b in asked.buttons] == ["Ocultar", "Cancelar"]
    assert "Bebidas (2)" in listed.text
    assert await _hidden_names(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_hide_confirmation_asks_again(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11: "Ocultar" kept from another category's question hides nothing."""
    await _pick(chat, "hide", seeded["Bebidas"])
    await _pick(chat, "hide", seeded["Embalaje"])

    again = await chat.press(f"cat_catyes_{seeded['Bebidas']}")

    assert _rules(again) == ["CA-220"]
    assert await _hidden_names(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("typed", ["Bebidas", "Bebídas"])
async def test_a_hidden_category_keeps_its_name_and_is_shown_again(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int], typed: str
) -> None:
    """R-C11, R-C16: a hidden category keeps its name taken, and "Ocultas" shows it again."""
    [empty] = await chat.press("cat_cathidden")
    await _pick(chat, "hide", seeded["Bebidas"])
    await chat.press(f"cat_catyes_{seeded['Bebidas']}")
    taken = await _new_category(chat, seeded[FOOD], typed)
    [hidden] = await chat.press("cat_cathidden")

    shown, listed = await chat.press(f"cat_catshow_{seeded['Bebidas']}")

    assert empty.rule_id == "CA-223"
    assert _rules(taken) == ["CA-193"]
    assert "Está oculta" in taken[0].text
    assert hidden.rule_id == "CA-222"
    assert f"Bebidas ({FOOD})" in hidden.text
    assert [b.title for b in hidden.buttons][-1] == "Volver"
    assert shown.rule_id == "CA-224"
    assert "Bebidas (2)" in listed.text
    assert await _hidden_names(db_pool) == []


async def _groups_of(pool: Pool) -> dict[str, int]:
    async with pool.connection() as conn:
        return {category.name: category.group_id for category in await parties.categories(conn)}


def _group_button(asked: Replies, group: str) -> str:
    return next(b.id for sent in asked for b in sent.buttons if b.title == group)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_group_button_of_another_move_asks_again(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C22: the group list of category A, pressed while B is being moved, moves neither."""
    before = await _groups_of(db_pool)
    first = await _pick(chat, "move", seeded["Panetones y dulces"])
    await _pick(chat, "move", seeded["Bebidas"])

    replies = await chat.press(_group_button(first, PACKING))

    assert _rules(replies) == ["CA-191"]
    assert await _groups_of(db_pool) == before


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_group_button_of_another_new_category_asks_again(chat: CatalogChat) -> None:
    """R-C22: the group list of an earlier "Nueva categoría" asks again while a later one is open."""
    first = await chat.press("cat_catnew")
    await chat.press("cat_catnew")

    replies = await chat.press(_group_button(first, PACKING))

    assert _rules(replies) == ["CA-191"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_group_button_after_the_move_moves_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C22: pressed again once the category is moved, a group button shows the categories."""
    asked = await _pick(chat, "move", seeded["Bebidas"])
    button = _group_button(asked, PACKING)
    await chat.press(button)
    moved = await _groups_of(db_pool)

    replies = await chat.press(button)

    assert _rules(replies) == ["CA-190"]
    assert await _groups_of(db_pool) == moved


async def _add_long_names(pool: Pool, group: str, prefix: str, count: int, width: int) -> list[str]:
    """Add ``count`` categories of ``width`` characters to ``group``, named from ``prefix`` and a number."""
    names = [f"{prefix}{number:02d}".ljust(width, "x") for number in range(count)]
    async with pool.connection() as conn:
        group_id = next(g.id for g in await parties.groups(conn) if g.name == group)
        for name in names:
            await parties.add_category(conn, group_id, name, actor=OWNER, now=NOW)
    return names


def _assert_list_split(listed: Replies, names: list[str]) -> None:
    """Every name is in one block, in order; only the last block has buttons; none is cut or too long."""
    assert len(listed) >= 2
    assert {sent.rule_id for sent in listed} == {"CA-190"}
    assert [bool(sent.buttons) for sent in listed] == [False] * (len(listed) - 1) + [True]
    assert all(len(sent.text) <= 1024 and "…" not in sent.text for sent in listed)
    assert [sum(name in sent.text for sent in listed) for name in names] == [1] * len(names)
    block_of = [next(i for i, sent in enumerate(listed) if name in sent.text) for name in names]
    assert block_of == sorted(block_of)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_long_list_of_groups_is_split_between_group_lines(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11, R-C22: groups whose lines total over 900 characters go in several messages, whole lines each."""
    names = await _add_long_names(db_pool, FOOD, "Alimento ", 9, 50)
    names += await _add_long_names(db_pool, PACKING, "Caja ", 9, 50)

    listed = await chat.press("cat_categories")

    _assert_list_split(listed, names)
    assert all(sent.text.count(f"{FOOD}:") + sent.text.count(f"{PACKING}:") >= 1 for sent in listed)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_one_long_group_is_split_between_names(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11, R-C22: a group line over 900 characters breaks between two categories, never inside a name."""
    names = await _add_long_names(db_pool, FOOD, "Alimento ", 20, 60)

    listed = await chat.press("cat_categories")

    _assert_list_split(listed, names)
    assert all(sent.text.count(f"{FOOD}:") == 1 for sent in listed[:2])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row_of_an_earlier_rename_picker_asks_which_again(
    chat: CatalogChat, seeded: dict[str, int]
) -> None:
    """R-C22: a row of the first "Renombrar" picker, pressed on the second, asks which again."""
    await chat.press("cat_catact_rename")
    old_row = chat.button_for(f"cat_catpick_rename{seeded['Embalaje']}")
    [second] = await chat.press("cat_catact_rename")

    [replies] = await chat.press(old_row)

    assert replies.rule_id == "CA-194"
    assert replies.buttons == second.buttons


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_category_picker_pages_and_refuses_an_earlier_more(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11, R-C22: "Más" of the current picker pages; that of an earlier picker does not."""
    async with db_pool.connection() as conn:
        for number in range(9):
            await parties.add_category(conn, seeded[PACKING], f"Cat {number}", actor=OWNER, now=NOW)
    [first] = await chat.press("cat_catact_rename")
    old_more = chat.button_for("cat_catpick_page1")
    [second] = await chat.press("cat_catact_rename")

    [refused] = await chat.press(old_more)
    [paged] = await chat.choose("cat_catpick_page1")

    assert refused.buttons == second.buttons
    assert paged.rule_id == "CA-194"
    assert paged.buttons != second.buttons
    assert [b.title for b in first.buttons][-2] == "Más"


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("name", ["bebidas", "BEBIDAS"])
async def test_a_name_differing_only_in_case_is_taken(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int], name: str
) -> None:
    """R-C11: "unique within the group" ignores case, when adding and when renaming."""
    added = await _new_category(chat, seeded[FOOD], name)
    await _pick(chat, "rename", seeded["Panetones y dulces"])
    renamed = await chat.send(name)

    assert _rules(added) == ["CA-193"]
    assert _rules(renamed) == ["CA-193"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("name", ["Bebídas", "BEBÍDAS"])
async def test_a_name_differing_only_by_accents_is_taken(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int], name: str
) -> None:
    """R-C11: "unique within the group" ignores accents too, when adding and when renaming."""
    added = await _new_category(chat, seeded[FOOD], name)
    await _pick(chat, "rename", seeded["Panetones y dulces"])
    renamed = await chat.send(name)

    assert _rules(added) == ["CA-193"]
    assert _rules(renamed) == ["CA-193"]
    async with db_pool.connection() as conn:
        assert name not in [category.name for category in await parties.categories(conn)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_n_and_enye_are_different_letters_in_a_name(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11: "Canas" is free next to "Cañas", and then "Cañás" is taken."""
    async with db_pool.connection() as conn:
        await parties.add_category(conn, seeded[FOOD], "Cañas", actor=OWNER, now=NOW)

    free = await _new_category(chat, seeded[FOOD], "Canas")
    taken = await _new_category(chat, seeded[FOOD], "Cañás")

    assert _rules(free)[0] == "CA-192"
    assert _rules(taken) == ["CA-193"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_renaming_only_the_case_of_a_name_is_allowed(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-C11: a category is not taken by its own name."""
    await _pick(chat, "rename", seeded["Bebidas"])

    await chat.send("BEBIDAS")

    assert await _category_id(db_pool, "BEBIDAS") == seeded["Bebidas"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("other", ["Bebidas", "Bebídas"])
async def test_the_picker_names_the_group_of_two_equal_names(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int], other: str
) -> None:
    """R-C11: only the rows whose name is in two groups say the group, accents aside."""
    async with db_pool.connection() as conn:
        await parties.add_category(conn, seeded[PACKING], other, actor=OWNER, now=NOW)

    [which] = await chat.press("cat_catact_rename")

    titles = [b.title for b in which.buttons]
    assert any(t.startswith("Bebidas · ") for t in titles)
    assert any(t.startswith(f"{other} · ") for t in titles)
    assert "Bebidas" not in titles
    assert "Panetones y dulces" in titles


async def _category_names(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        return [category.name for category in await parties.categories(conn)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_category_name_volver_walks_back_to_the_menu(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-K46: CA-131's "Volver" asks CA-191 again and its "Volver" opens the categories menu."""
    [group] = await chat.press("cat_catnew")
    [name] = await chat.choose(f"cat_catgroup_new{seeded[FOOD]}")
    back_group = await chat.press(name.buttons[-1].id)
    menu = await chat.press(back_group[0].buttons[-1].id)
    typed = await chat.send("Fantasma")

    assert group.rule_id == "CA-191"
    assert group.buttons[-1].title == "Volver"
    assert name.rule_id == "CA-131"
    assert name.buttons[-1].title == "Volver"
    assert back_group[0].rule_id == "CA-191"
    assert back_group[0].buttons[-1].title == "Volver"
    assert [r.rule_id for r in menu] == ["CA-190"]
    assert _rules(typed) == ["CA-001"]
    assert "Fantasma" not in await _category_names(db_pool)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_category_rename_volver_opens_the_picker_and_changes_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-K46: CA-171's "Volver" opens the rename picker; a text typed afterwards renames nothing."""
    await chat.press("cat_catact_rename")
    [name] = await chat.choose(f"cat_catpick_rename{seeded['Embalaje']}")
    picker = await chat.press(name.buttons[-1].id)
    typed = await chat.send("Otro nombre")

    assert name.rule_id == "CA-171"
    assert name.buttons[-1].title == "Volver"
    assert [r.rule_id for r in picker] == ["CA-194"]
    assert picker[0].buttons[-1].title == "Volver"
    assert _rules(typed) == ["CA-194"]
    assert await _renames(db_pool) == 0
    assert "Embalaje" in await _category_names(db_pool)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_category_move_volver_opens_the_picker(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-K46: CA-191's move "Volver" opens the category picker and moves nothing."""
    before = await _groups_of(db_pool)
    await chat.press("cat_catact_move")
    [group] = await chat.choose(f"cat_catpick_move{seeded['Embalaje']}")
    picker = await chat.press(group.buttons[-1].id)

    assert group.rule_id == "CA-191"
    assert group.buttons[-1].title == "Volver"
    assert [r.rule_id for r in picker] == ["CA-194"]
    assert await _groups_of(db_pool) == before


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_category_volver_asks_the_open_question(
    chat: CatalogChat, db_pool: Pool, seeded: dict[str, int]
) -> None:
    """R-K46: an old CA-171 "Volver" re-asks the category rename question now open."""
    await chat.press("cat_catact_rename")
    [first] = await chat.choose(f"cat_catpick_rename{seeded['Embalaje']}")
    await chat.press("cat_catact_rename")
    await chat.choose(f"cat_catpick_rename{seeded['Bebidas']}")

    again = await chat.press(first.buttons[-1].id)

    assert again[0].rule_id == "CA-171"
    assert "Bebidas (Alimentos y bebidas)" in again[0].text
    assert again[0].buttons[-1].title == "Volver"
    assert await _renames(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_group_list_fits_the_row_cap_with_volver(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46, R-C22: with 10 groups, CA-191 lists 9 so "Volver" keeps the list at 10 rows."""
    async with db_pool.connection() as conn:
        for number in range(8):
            await conn.execute(
                "INSERT INTO catalog_groups (name, purpose) VALUES (%s, 'catalog')",
                (f"Grupo {number}",),
            )
        groups = await parties.groups(conn, "catalog")
    assert len(groups) == 10

    [asked] = await chat.press("cat_catnew")

    assert asked.rule_id == "CA-191"
    assert len(asked.buttons) == 10
    assert [b.title for b in asked.buttons[:9]] == [group.name for group in groups[:9]]
    assert asked.buttons[-1].title == "Volver"
