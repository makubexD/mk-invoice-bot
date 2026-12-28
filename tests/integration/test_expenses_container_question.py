"""R-W1, R-W6: Gastos asks which container a gasto belongs to, on both channels."""

from collections.abc import AsyncIterator, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileText
from invoicebot.kernel.registry import Module
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import expenses, module
from invoicebot.modules.expenses.records import NewExpense
from invoicebot.modules.sales import api as sales_api

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
PROOF = b"proof"
PROOF_TEXT = "Monto: S/ 1,200.00\nFecha: 14/11/2026\nPara: TRANSPORTES EJEMPLO"
BOXES = [(14, "COT-2026-014"), (13, "COT-2026-013")]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _stub(name: str, prefix: str) -> ModuleFactory:
    """A module that is only switched on, standing in for ``sales`` or ``results``."""

    async def ignore(*_args: object) -> None:
        return None

    def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        return Module(
            name=name,
            area="admin",
            title=name,
            commands=(),
            button_prefix=prefix,
            handle=ignore,
            catalog=Catalog(f"{prefix.upper()[:2]}-", {}),
        )

    return build


def _chat(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    *,
    boxes: Sequence[tuple[int, str]] | None = BOXES,  # None: the real sales containers
    results_on: bool = True,
    sender: str = OWNER,
) -> CatalogChat:
    async def listed(conn: AsyncConnection[Any]) -> Sequence[tuple[int, str]]:
        return boxes or []

    factories: dict[str, ModuleFactory] = {
        "admin": AVAILABLE["admin"],
        "catalog": AVAILABLE["catalog"],
        "expenses": partial(module.build, containers=sales_api.containers if boxes is None else listed),
        "sales": _stub("sales", "vx_"),
    }
    if results_on:
        factories["results"] = _stub("results", "rx_")
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({PROOF: FileText(PROOF_TEXT)}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
    account = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA S/"}
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [account]}, "sales": {}}
    return chat


async def _register(pool: Pool, chat: CatalogChat, category: str) -> Replies:
    """Register one gasto of a payee whose last category was ``category``."""
    async with pool.connection() as conn:
        party = await add_party(conn, "Transportes Ejemplo")
        found = await category_id(conn, category)
        new = NewExpense(2026, 1, frozenset(), party, "Transportes Ejemplo", found, True, None)
        opened = await expenses.open_expense(conn, new, actor="yo", now=await store.db_now(conn))
        # Not waiting for an invoice, so "Nuevo gasto" does not ask whether this is another payment (R-G75).
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s", (opened.id,)
        )
    await chat.send("/gastos")
    await chat.press("gas_new")
    asked = await chat.send_file("proof.jpg", "image/jpeg", PROOF)
    return await chat.press(next(b.id for b in asked[-1].buttons if b.title == category))


async def _linked(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT container_number FROM expenses_containers")
        return [row[0] for row in await cur.fetchall()]


def _press_of(replies: Replies, title: str) -> str:
    question = next(r for r in replies if r.rule_id == "GA-041")
    return next(b.id for b in question.buttons if b.title == title)


async def _focus(pool: Pool, profile: str) -> tuple[str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT step, state FROM k_focus WHERE profile_id = %s", (profile,))
        rows = await cur.fetchall()
    return None if not rows else (rows[0][0], rows[0][1])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_container_category_asks_and_the_pick_links(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W6: numbers and "De ninguno", no amount; one press links."""
    chat = _chat(db_pool, tmp_path, channel)
    done = await _register(db_pool, chat, "Transporte")

    [question] = [r for r in done if r.rule_id == "GA-041"]
    assert [b.title for b in question.buttons] == [
        "COT-2026-014",
        "COT-2026-013",
        "De ninguno",
        "Después",
    ]
    assert "1,200" not in question.text

    pick = _press_of(done, "COT-2026-013")
    answered = await chat.press(pick)
    assert "COT-2026-013" in answered.texts_with("GA-042")[0]
    assert await _linked(db_pool) == ["COT-2026-013"]

    again = await chat.press(_press_of(done, "COT-2026-014"))
    assert not again.texts_with("GA-042")
    assert await _linked(db_pool) == ["COT-2026-013"]


async def test_de_ninguno_links_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W4: a gasto may belong to no container."""
    chat = _chat(db_pool, tmp_path, "telegram")
    done = await _register(db_pool, chat, "Transporte")

    answered = await chat.press(_press_of(done, "De ninguno"))

    assert answered.texts_with("GA-043")
    assert await _linked(db_pool) == []

    late = await chat.press(_press_of(done, "COT-2026-013"))
    assert not late.texts_with("GA-042")
    assert await _linked(db_pool) == []


async def test_de_ninguno_after_a_pick_does_not_say_there_is_none(db_pool: Pool, tmp_path: Path) -> None:
    """R-W6: a gasto already in a container is never confirmed as being in none."""
    chat = _chat(db_pool, tmp_path, "telegram")
    done = await _register(db_pool, chat, "Transporte")
    await chat.press(_press_of(done, "COT-2026-013"))

    answered = await chat.press(_press_of(done, "De ninguno"))

    assert not answered.texts_with("GA-043")
    assert await _linked(db_pool) == ["COT-2026-013"]


@pytest.mark.parametrize(
    ("category", "boxes", "results_on"),
    [("Combustible", BOXES, True), ("Transporte", [], True), ("Transporte", BOXES, False)],
    ids=["unmarked category", "no container", "results off"],
)
async def test_nothing_is_asked(
    db_pool: Pool,
    tmp_path: Path,
    category: str,
    boxes: list[tuple[int, str]],
    results_on: bool,
) -> None:
    """R-W1, R-W6: no question outside those three conditions."""
    chat = _chat(db_pool, tmp_path, "telegram", boxes=boxes, results_on=results_on)

    done = await _register(db_pool, chat, category)

    assert done.texts_with("GA-008")
    assert not done.texts_with("GA-041")


async def test_a_press_for_a_gasto_compras_opened_links_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W8: the question is never shown for goods; a forged press for one is answered, not linked."""

    async def listed(conn: AsyncConnection[Any]) -> Sequence[tuple[int, str]]:
        return BOXES

    async def goods(conn: AsyncConnection[Any]) -> list[int]:
        cur = await conn.execute("SELECT id FROM expenses_expenses")
        return [row[0] for row in await cur.fetchall()]

    chat = _chat(db_pool, tmp_path, "telegram")
    chat.add_module("expenses", partial(module.build, containers=listed, goods=goods))
    done = await _register(db_pool, chat, "Transporte")

    answered = await chat.press(_press_of(done, "COT-2026-013"))

    assert not answered.texts_with("GA-042")
    assert await _linked(db_pool) == []


async def test_a_press_for_a_gasto_that_is_not_there_links_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W6: a forged or old button changes nothing."""
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.send("/gastos")

    for button_id in ("gas_box_999999-14", "gas_box_x-14", "gas_box_1"):
        await chat.press(button_id)

    assert await _linked(db_pool) == []


async def test_a_person_with_only_gastos_answers_the_question(db_pool: Pool, tmp_path: Path) -> None:
    """E-D460: the link is Gastos' own, so a person with the gastos grant alone is asked and links."""
    chat = _chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    await chat.ready()
    done = await _register(db_pool, chat, "Transporte")

    [question] = [r for r in done if r.rule_id == "GA-041"]
    assert [b.title for b in question.buttons] == [
        "COT-2026-014",
        "COT-2026-013",
        "De ninguno",
        "Después",
    ]
    answered = await chat.press(_press_of(done, "COT-2026-013"))

    assert "COT-2026-013" in answered.texts_with("GA-042")[0]
    assert await _linked(db_pool) == ["COT-2026-013"]


async def test_the_question_offers_the_eight_newest_containers(db_pool: Pool, tmp_path: Path) -> None:
    """The code offers the first 8 containers it is given and "De ninguno" (the cap is not in the spec)."""
    many = [(n, f"COT-2026-{n:03d}") for n in range(20, 0, -1)]
    chat = _chat(db_pool, tmp_path, "telegram", boxes=many)

    done = await _register(db_pool, chat, "Transporte")

    [question] = [r for r in done if r.rule_id == "GA-041"]
    assert [b.title for b in question.buttons] == [f"COT-2026-{n:03d}" for n in range(20, 12, -1)] + [
        "De ninguno",
        "Después",
    ]


async def test_a_container_button_with_an_id_too_long_for_the_database_is_stale(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W4: a 20-digit id in a container button is answered as stale, with no database error."""
    chat = _chat(db_pool, tmp_path, "telegram")
    done = await _register(db_pool, chat, "Transporte")
    real = _press_of(done, "De ninguno")
    head = real.split("box_")[0]

    for forged in (f"{head}box_{'9' * 20}-0", f"{head}box_1-{'9' * 20}"):
        answered = await chat.press(forged)
        assert not answered.texts_with("GA-042")
        assert not answered.texts_with("GA-043")
    assert await _linked(db_pool) == []


async def test_a_press_still_links_when_a_ninth_container_arrived_after_the_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W6: the oldest of the eight offered containers is still linked after a newer one appears."""
    boxes = [(n, f"COT-2026-{n:03d}") for n in range(8, 0, -1)]
    chat = _chat(db_pool, tmp_path, "telegram", boxes=boxes)
    done = await _register(db_pool, chat, "Transporte")
    pick = _press_of(done, "COT-2026-001")

    boxes.insert(0, (9, "COT-2026-009"))
    answered = await chat.press(pick)

    assert "COT-2026-001" in answered.texts_with("GA-042")[0]
    assert await _linked(db_pool) == ["COT-2026-001"]


async def test_a_press_for_a_container_far_older_than_the_question_is_stale(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D726: an older container is the owner's, so a forged press for it links nothing."""
    boxes = [(n, f"COT-2026-{n:03d}") for n in range(8, 0, -1)]
    chat = _chat(db_pool, tmp_path, "telegram", boxes=boxes)
    done = await _register(db_pool, chat, "Transporte")
    pick = _press_of(done, "COT-2026-001")

    boxes[:0] = [(n, f"COT-2026-{n:03d}") for n in range(30, 8, -1)]
    await chat.press(pick)

    assert await _linked(db_pool) == []


async def test_despues_answers_ga_601_sets_no_container_and_keeps_the_focus(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Después" on GA-041 answers GA-601, links nothing and leaves the open focus alone."""
    chat = _chat(db_pool, tmp_path, "telegram")
    done = await _register(db_pool, chat, "Transporte")
    await chat.press("gas_new")
    focus = await _focus(db_pool, OWNER)
    assert focus is not None

    answered = await chat.press(_press_of(done, "Después"))

    assert answered.texts_with("GA-601") == [
        "Gastos\nQueda para después. Los botones de arriba siguen sirviendo."
    ]
    assert await _linked(db_pool) == []
    assert await _focus(db_pool, OWNER) == focus


async def test_a_container_button_still_works_after_despues(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Después" does not spend the question; a container button of the same message links."""
    chat = _chat(db_pool, tmp_path, "telegram")
    done = await _register(db_pool, chat, "Transporte")

    await chat.press(_press_of(done, "Después"))
    answered = await chat.press(_press_of(done, "COT-2026-014"))

    assert "COT-2026-014" in answered.texts_with("GA-042")[0]
    assert await _linked(db_pool) == ["COT-2026-014"]


async def test_a_full_container_list_has_ten_rows(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: GA-041 with eight containers ends with "De ninguno" and "Después", 10 rows in all."""
    many = [(n, f"COT-2026-{n:03d}") for n in range(20, 0, -1)]
    chat = _chat(db_pool, tmp_path, "telegram", boxes=many)

    done = await _register(db_pool, chat, "Transporte")

    [question] = [r for r in done if r.rule_id == "GA-041"]
    assert len(question.buttons) == 10
    assert [b.title for b in question.buttons][-2:] == ["De ninguno", "Después"]
