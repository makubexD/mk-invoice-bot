"""Reviewing the open doubts one by one, on both channels (R-C15)."""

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
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, doubts, parties, products
from invoicebot.modules.catalog.match import DoubtCandidate

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)
#: Each pair with the score the matcher gives it, in the order they are stored.
PAIRS = (
    ("Panetón D'Onofrio", "Panetón 900 g", 0.7805),
    ("Inca Kola x12", "Inca Kola x24", 0.95),
    ("Galleta Menta", "Galleta Fresa", 0.7857),
)


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    return _chat(db_pool, tmp_path, channel, OWNER)


@pytest_asyncio.fixture(loop_scope="session")
async def three_doubts(db_pool: Pool) -> dict[str, int]:
    """Store three open doubts and return their products' ids by name."""
    async with db_pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        category = (await parties.add_category(conn, group.id, "Bebidas", actor=OWNER, now=NOW)).id
        ids: dict[str, int] = {}
        for first, second, score in PAIRS:
            for name in (first, second):
                new = products.NewProduct(name, category, "caja", "caja", 6, name.lower(), "typed", None)
                ids[name] = (await products.add_product(conn, new, actor=OWNER, now=NOW)).id
            await doubts.add_doubts(conn, ids[second], [DoubtCandidate(ids[first], score, "similar")])
        return ids


async def _rows(pool: Pool, query: str) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(query)
        return await cur.fetchall()


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def _answer(chat: CatalogChat, replies: Replies, choice: str) -> Replies:
    """Press the row of the doubt in ``replies`` whose id carries ``choice``."""
    [asked] = [sent for sent in replies if sent.rule_id == "CA-020"]
    [pressed] = [b.id for b in asked.buttons if f"_{choice}_" in b.id]
    return await chat.press(pressed)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_surest_doubt_is_asked_first(chat: CatalogChat, three_doubts: dict[str, int]) -> None:
    """R-C15: a review starts at the surest doubt, with its count and four choices."""
    [home] = await chat.press("cat_home")
    [asked] = await chat.press("cat_doubts")

    assert "Revisar dudas (3)" in [b.title for b in home.buttons]
    assert asked.rule_id == "CA-020"
    assert "Catálogo · Duda 1 de 3" in asked.text
    assert 'A · "Inca Kola x12" (escrito, 11/2026)\nB · "Inca Kola x24" (escrito, 11/2026)' in asked.text
    assert [b.title for b in asked.buttons] == ["Sí, unir", "Son distintos", "Saltar", "Más tarde"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_review_keeps_apart_merges_and_stops(
    chat: CatalogChat, db_pool: Pool, three_doubts: dict[str, int]
) -> None:
    """R-C15: each answer is kept, a merge is audited once and "Más tarde" leaves the rest."""
    first = await chat.press("cat_doubts")
    second = await _answer(chat, first, "distinct")
    third = await _answer(chat, second, "merge")
    stopped = await _answer(chat, third, "later")
    again = await chat.press("cat_doubts")

    assert "Catálogo · Duda 2 de 3" in second[0].text
    assert '"Galleta Menta"' in second[0].text
    assert _rules(third) == ["CA-021", "CA-020"]
    assert 'Unidos como "Galleta Menta".' in third[0].text
    assert "Catálogo · Duda 3 de 3" in third[1].text
    assert _rules(stopped) == ["CA-022", "CA-001"]
    assert "Respondiste 2 de 3. Siguen como productos aparte: 1" in stopped[0].text
    assert "Revisar dudas (1)" in [b.title for b in stopped[1].buttons]
    assert '"Panetón 900 g"' in again[0].text
    assert "Inca Kola" not in again[0].text
    states = await _rows(db_pool, "SELECT state FROM catalog_doubts ORDER BY score DESC")
    assert states == [("distinct",), ("merged",), ("open",)]
    merged = await _rows(db_pool, "SELECT name FROM catalog_products WHERE merged_into IS NOT NULL")
    assert merged == [("Galleta Fresa",)]
    audited = await _rows(
        db_pool,
        "SELECT action, count(*) FROM k_audit WHERE action IN ('doubt_answered', 'product_merged') "
        "GROUP BY action ORDER BY action",
    )
    assert audited == [("doubt_answered", 2), ("product_merged", 1)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_skipped_doubts_stay_open(chat: CatalogChat, three_doubts: dict[str, int]) -> None:
    """R-C15: skipping every doubt ends the review with all of them still open."""
    replies = await chat.press("cat_doubts")
    old = replies[0].buttons[1].id
    replies = await _answer(chat, replies, "skip")
    # The first doubt's "Son distintos", pressed again, answers nothing.
    repeated = await chat.press(old)
    replies = await _answer(chat, repeated, "skip")
    ended = await _answer(chat, replies, "skip")

    assert _rules(repeated) == ["CA-020"]
    assert "Catálogo · Duda 2 de 3" in repeated[0].text
    assert "Catálogo · Duda 3 de 3" in replies[0].text
    assert _rules(ended) == ["CA-022", "CA-001"]
    assert "Respondiste 0 de 3. Siguen como productos aparte: 3" in ended[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_with_no_open_doubt_the_review_says_so(chat: CatalogChat) -> None:
    """R-C15: nothing to review is said, then the home is shown."""
    replies = await chat.press("cat_doubts")

    assert _rules(replies) == ["CA-197", "CA-001"]
    assert "No quedan dudas por revisar." in replies[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_only_the_admin_reaches_the_doubts(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-C18: a person without the admin area gets K-002."""
    replies = await _chat(db_pool, tmp_path, channel, SENDER).press("cat_open")

    assert _rules(replies) == ["K-002"]


def _later_id(replies: Replies) -> str:
    [asked] = [sent for sent in replies if sent.rule_id == "CA-020"]
    [later] = [b.id for b in asked.buttons if "_later_" in b.id]
    return later


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_later_button_goes_home_and_does_not_restart_the_review(
    chat: CatalogChat, db_pool: Pool, three_doubts: dict[str, int]
) -> None:
    """R-C15: "Más tarde" pressed again after the review ended opens the home, not a new review."""
    asked = await chat.press("cat_doubts")
    old_later = _later_id(asked)
    await chat.press(old_later)

    repeated = await chat.press(old_later)

    assert _rules(repeated) == ["CA-001"]
    focus = await _rows(db_pool, "SELECT step FROM k_focus")
    assert ("doubts",) not in focus
    assert all("doubts" not in str(row) for row in focus)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_later_button_after_another_screen_only_goes_home(
    chat: CatalogChat, three_doubts: dict[str, int]
) -> None:
    """R-C15: the same after the person opened a product list."""
    asked = await chat.press("cat_doubts")
    old_later = _later_id(asked)
    await chat.press(old_later)
    await chat.press("cat_products")

    repeated = await chat.press(old_later)

    assert _rules(repeated) == ["CA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_earlier_doubts_later_button_stops_the_review(
    chat: CatalogChat, three_doubts: dict[str, int]
) -> None:
    """R-C15: during a review, "Más tarde" of an earlier doubt's message stops it."""
    first = await chat.press("cat_doubts")
    old_later = _later_id(first)
    await _answer(chat, first, "skip")

    stopped = await chat.press(old_later)

    assert _rules(stopped) == ["CA-022", "CA-001"]
