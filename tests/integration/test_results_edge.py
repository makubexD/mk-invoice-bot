"""R-W13, R-W7, R-W16, R-W17: what odd typed text and odd button ids do to ``/resultados``."""

from decimal import Decimal
from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse
from invoicebot.modules.results import rates

pytestmark = pytest.mark.asyncio(loop_scope="session")

_HUGE = "9" * 30
#: The kernel's "could not complete" reply, sent when a module raised.
_FAILED = "K-001"


async def _asking(pool: Pool, tmp_path: Path) -> CatalogChat:
    """A chat that has just been asked for the rate of RK-2026-014."""
    async with pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "100", results_db.Terms(rate=None))
    chat = chat_for(pool, tmp_path, CHANNELS[0])
    assert (await chat.send("/resultados")).texts_with("RS-003")
    return chat


async def _kept(pool: Pool) -> list[Decimal]:
    async with pool.connection() as conn:
        return [row[0] for row in await (await conn.execute("SELECT rate FROM results_rates")).fetchall()]


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "   ",
        "3,5",
        "3.5.1",
        "-3",
        "+3",
        "1e1",
        "NaN",
        "٣.٥",
        "3 5",
        "S/ 3.5",
        "3.",
        ".5",
        "0.0000",
        "3.12345",
        "100",
        "1,000.5",
        "3.5\n4",
        "9" * 1000,
    ],
)
async def test_a_rate_that_is_not_one_asks_again_and_keeps_nothing(
    db_pool: Pool, tmp_path: Path, typed: str
) -> None:
    """R-W13: wrong language, wrong shape or oversized text is asked for again, never kept."""
    chat = await _asking(db_pool, tmp_path)

    replies = await chat.send(typed)

    assert replies.texts_with("RS-012")
    assert await _kept(db_pool) == []
    assert (await chat.send("3.5")).texts_with("RS-001")


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("3.5", "3.5"),
        (" 3.5 ", "3.5"),
        ("3.50", "3.5"),
        ("0.0001", "0.0001"),
        ("99.9999", "99.9999"),
        ("3.1234", "3.1234"),
    ],
)
async def test_a_good_rate_is_kept_as_typed(db_pool: Pool, tmp_path: Path, typed: str, kept: str) -> None:
    """R-W13: the edges of the accepted range are kept exactly."""
    chat = await _asking(db_pool, tmp_path)

    replies = await chat.send(typed)

    assert replies.texts_with("RS-001")
    assert await _kept(db_pool) == [Decimal(kept)]


async def test_a_second_rate_after_one_is_kept_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W13, E-D462: a rate set meanwhile stays; the late answer is not applied."""
    chat = await _asking(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        [(quote_id,)] = await (await conn.execute("SELECT quote_id FROM sales_versions")).fetchall()
        assert await rates.keep(conn, quote_id, Decimal("3.4"), actor="other")

    replies = await chat.send("4")

    assert replies.texts_with("RS-001")
    assert await _kept(db_pool) == [Decimal("3.4")]


async def test_a_rate_typed_after_the_quotation_is_gone_opens_the_home(db_pool: Pool, tmp_path: Path) -> None:
    """R-W13: the step's container no longer counts; the home says there is nothing."""
    chat = await _asking(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled'")

    replies = await chat.send("3.5")

    assert replies.texts_with("RS-011")
    assert await _kept(db_pool) == []


async def test_a_number_with_no_question_open_is_not_a_rate(db_pool: Pool, tmp_path: Path) -> None:
    """R-W13: typed out of order, with no focus, it opens the home and keeps nothing."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.send("3.5")

    assert not replies.texts_with("RS-001")
    assert await _kept(db_pool) == []


@pytest.mark.parametrize(
    "button",
    [
        "res_costs",
        "res_costs_",
        "res_costs_abc",
        "res_costs_-1",
        "res_costs_0",
        "res_costs_" + _HUGE,
        "res_costs_1_2_3",
        "res_costs_1_x",
        "res_costs_٣",
        "res_add_" + _HUGE,
        "res_add_1_" + _HUGE,
        "res_drop_1_" + _HUGE,
        "res_link_1_" + _HUGE,
        "res_link_1_0",
        "res_link_1",
        "res_unlink_1_" + _HUGE,
        "res_unlink_1_0",
        "res_unlink_1",
        "res_card_" + _HUGE,
        "res_card_x",
        "res_list_-1",
        "res_list_" + _HUGE,
        "res_list_x",
        "res_nothing",
    ],
)
async def test_a_button_with_a_made_up_argument_answers_without_a_failure(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-W16: an id that names nothing real answers with a screen that is not the failure notice."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.press(button)

    assert replies
    assert not [one for one in replies if one.rule_id == _FAILED]


@pytest.mark.parametrize(
    "arg",
    ["", "000000", "199912", "202613", "202600", "20261", "2026123", "abc123", "999912", "-12345", "٢٠٢٦١٢"],
)
@pytest.mark.parametrize("screen", ["month", "loose"])
async def test_a_month_button_with_a_made_up_month_answers_a_month(
    db_pool: Pool, tmp_path: Path, screen: str, arg: str
) -> None:
    """R-W17: a bad month reads as this month; the last year the calendar holds does not crash."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.press(f"res_{screen}_{arg}")

    assert not [one for one in replies if one.rule_id == _FAILED]
    assert replies.texts_with("RS-020") + replies.texts_with("RS-021")


@pytest.mark.parametrize("screen", ["add", "drop", "link", "unlink"])
@pytest.mark.parametrize("second", [_HUGE, "9" * 18, "0", "x"])
async def test_a_real_container_with_a_made_up_second_number_never_fails(
    db_pool: Pool, tmp_path: Path, screen: str, second: str
) -> None:
    """R-W7, R-W8: an offset or gasto id no database could hold shows the costs or says nothing changed."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        [(quote_id,)] = await (await conn.execute("SELECT id FROM sales_quotes")).fetchall()
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.press(f"res_{screen}_{quote_id}_{second}")

    assert replies
    assert not [one for one in replies if one.rule_id == _FAILED]
