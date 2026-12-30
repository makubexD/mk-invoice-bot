"""Integration tests for the composition root's pool-backed learned portals and links (D219, D254)."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.app import PoolLearnedLinks, PoolLearnedPortals
from invoicebot.config.models import Portal
from invoicebot.fetchers.link_template import LinkFormat, LinkParam, LinkTemplate
from invoicebot.fetchers.qr_link import LearnedLink
from invoicebot.store import learned_links
from invoicebot.store.learned_portals import APPROVED, REJECTED, TRIAL, WORKED, save

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = 20000000010
ENTRY = Portal(
    key="learned-test",
    adapter="generic",
    url="https://portal.example.test/consulta",
    status="active",
    fields={"serie": "#serie"},
    submit="#go",
)
TEMPLATE = LinkTemplate(
    base="https://portal.example.pe/consulta",
    params=(
        LinkParam(name="doc_serie", fmt=LinkFormat.SERIE),
        LinkParam(name="doc_number", fmt=LinkFormat.NUMERO_8),
        LinkParam(name="origen", literal="qr"),
    ),
)
FIRST = "01-F001-123"
SECOND = "01-F001-124"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_portals(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty learned_portals and learned_links tables."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_portals")
        await conn.execute("DELETE FROM learned_links")
    yield


@pytest.mark.parametrize("state", [TRIAL, WORKED, APPROVED])
async def test_pool_learned_portals_returns_a_usable_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """D219: an entry in any state but rejected is returned for its RUC."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, state)

    assert await PoolLearnedPortals(db_pool).portal_for(str(RUC)) == ENTRY


async def test_pool_learned_portals_ignores_a_rejected_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: a rejected entry is not used."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, REJECTED)

    assert await PoolLearnedPortals(db_pool).portal_for(str(RUC)) is None


async def test_pool_learned_portals_reports_only_a_rejected_row_as_rejected(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219, D267: rejected is true for a rejected row only, not for a missing, trial or non-numeric one."""
    portals = PoolLearnedPortals(db_pool)
    assert [await portals.rejected(str(RUC)), await portals.rejected("not-a-ruc")] == [False, False]
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, TRIAL)
    assert await portals.rejected(str(RUC)) is False
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, REJECTED)
    assert await portals.rejected(str(RUC)) is True


@pytest.mark.parametrize("ruc", [str(RUC), "not-a-ruc"])
async def test_pool_learned_portals_without_a_row_is_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], ruc: str
) -> None:
    """D219: no row, or a RUC that is not numeric, gives no entry."""
    assert await PoolLearnedPortals(db_pool).portal_for(ruc) is None


async def _prove(db_pool: AsyncConnectionPool[AsyncConnection[Any]], *receipts: str) -> None:
    """Record ``TEMPLATE`` as the proof of each receipt."""
    async with db_pool.connection() as conn:
        for receipt in receipts:
            await learned_links.record_proof(conn, RUC, TEMPLATE.model_dump_json(), receipt, written=True)


async def test_pool_learned_links_returns_a_worked_template(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D254: a worked row gives its template, neither approved nor rejected."""
    await _prove(db_pool, FIRST)

    link = await PoolLearnedLinks(db_pool).link_for(str(RUC))

    assert link == LearnedLink(template=TEMPLATE, approved=False, rejected=False)


async def test_pool_learned_links_says_a_template_is_approved(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D254: an approved row gives its template as approved."""
    await _prove(db_pool, FIRST, SECOND)

    link = await PoolLearnedLinks(db_pool).link_for(str(RUC))

    assert link == LearnedLink(template=TEMPLATE, approved=True, rejected=False)


async def test_pool_learned_links_says_an_issuer_is_rejected(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D254: a veto with nothing learned gives rejected and no template."""
    async with db_pool.connection() as conn:
        await learned_links.reject(conn, RUC)

    link = await PoolLearnedLinks(db_pool).link_for(str(RUC))

    assert link == LearnedLink(template=None, approved=False, rejected=True)


@pytest.mark.parametrize("ruc", [str(RUC), "not-a-ruc"])
async def test_pool_learned_links_without_a_row_is_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], ruc: str
) -> None:
    """D254: no row, or a RUC that is not numeric, gives no link."""
    assert await PoolLearnedLinks(db_pool).link_for(ruc) is None


async def test_pool_learned_links_reads_a_stored_template_it_cannot_validate_as_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """D254: a stored template that no longer validates is no template, logged by its error class only."""
    await _prove(db_pool, FIRST)
    stale = '{"base": "http://portal.example.pe/viejo", "params": []}'
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE learned_links SET template = %s::jsonb WHERE ruc_emisor = %s", (stale, RUC)
        )
    caplog.set_level("WARNING", logger="invoicebot.app")

    link = await PoolLearnedLinks(db_pool).link_for(str(RUC))

    assert link == LearnedLink(template=None, approved=False, rejected=False)
    assert [record.__dict__["error_class"] for record in caplog.records] == ["ValidationError"]
    assert "viejo" not in caplog.text
