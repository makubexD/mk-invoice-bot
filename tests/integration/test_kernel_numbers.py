"""The yearly number series (mvp2b spec R-Q22)."""

import asyncio
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from invoicebot.kernel.numbers import next_number
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_series(db_pool: Pool) -> AsyncIterator[None]:
    """Start every test with no number given."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_numbers")
    yield


async def _take(pool: Pool, *folder_names: str, year: int = 2027) -> str:
    async with pool.connection() as conn:
        return await next_number(conn, "COT", year, folder_names)


async def test_the_first_number_of_a_year_is_001(db_pool: Pool) -> None:
    """R-Q22: an empty series and an empty folder start at 001."""
    assert await _take(db_pool) == "COT-2027-001"


async def test_the_folders_numbers_are_not_given_again(db_pool: Pool) -> None:
    """R-Q22: one more than the highest number a folder name starts with."""
    folders = ("COT-2027-007 Cliente Demo", "COT-2027-012 Otro Cliente Demo")

    assert await _take(db_pool, *folders) == "COT-2027-013"


async def test_other_years_and_unnumbered_folders_are_ignored(db_pool: Pool) -> None:
    """R-Q22: only this year's numbers at the start of a name count."""
    folders = ("COT-2026-050 Demo", "Plantillas", "copia de COT-2027-040", "COT-2027-9999999 Demo")

    assert await _take(db_pool, *folders) == "COT-2027-001"


async def test_the_series_wins_over_older_folders(db_pool: Pool) -> None:
    """R-Q22: a number given earlier is never reused, folder or not."""
    for _ in range(3):
        await _take(db_pool)

    assert await _take(db_pool, "COT-2027-001 Demo") == "COT-2027-004"


async def test_past_999_it_takes_four_digits(db_pool: Pool) -> None:
    """R-Q22: three digits, four past 999."""
    assert await _take(db_pool, "COT-2027-999 Demo") == "COT-2027-1000"


async def test_each_year_has_its_own_series(db_pool: Pool) -> None:
    """R-Q22: a new year starts again."""
    await _take(db_pool)

    assert await _take(db_pool, year=2028) == "COT-2028-001"


async def test_two_open_transactions_take_two_numbers(db_pool: Pool) -> None:
    """R-Q22: the year's row is locked until the first one commits."""
    async with db_pool.connection() as first:
        number = await next_number(first, "COT", 2027, ())
        second = asyncio.create_task(_take(db_pool))
        await asyncio.sleep(0.2)
        assert not second.done()
    assert (number, await second) == ("COT-2027-001", "COT-2027-002")


async def test_a_rolled_back_number_leaves_no_gap(db_pool: Pool) -> None:
    """R-Q22: the number belongs to the caller's transaction."""
    async with db_pool.connection() as conn:
        await next_number(conn, "COT", 2027, ())
        await conn.rollback()

    assert await _take(db_pool) == "COT-2027-001"
