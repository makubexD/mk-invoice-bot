"""Integration tests for migration 0025: the catalog constraints and the append-only prices."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, errors, sql
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import EXPENSES_GROUP, SEEDED_EXPENSE_CATEGORIES, SEEDED_GROUPS, clear_catalog

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

RUC = "20000000001"
INSERT_PRODUCT = "INSERT INTO catalog_products (name, category_id) VALUES ('Caja', %s) RETURNING id"
INSERT_PRICE = (
    "INSERT INTO catalog_prices (product_id, party_id, amount, priced_on, source) "
    "VALUES (%s, %s, 1.5, '2026-12-01', 'typed') RETURNING id"
)
INSERT_CORRECTION = (
    "INSERT INTO catalog_prices (product_id, party_id, amount, priced_on, source, corrects_id) "
    "VALUES (%s, %s, 2.5, '2026-12-01', 'typed', %s)"
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_catalog(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test from an empty catalog."""
    async with db_pool.connection() as conn:
        await clear_catalog(conn)
    yield


async def _scalar(conn: AsyncConnection[Any], query: str, params: tuple[Any, ...] = ()) -> Any:
    cur = await conn.execute(query, params)
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def _party(conn: AsyncConnection[Any], ruc: str = RUC) -> int:
    return int(
        await _scalar(
            conn,
            "INSERT INTO catalog_parties (kind, short_name, ruc, verification) "
            "VALUES ('supplier', 'Cajas', %s, 'verified') RETURNING id",
            (ruc,),
        )
    )


async def _product(conn: AsyncConnection[Any]) -> int:
    group = await _scalar(conn, "SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[1],))
    category = await _scalar(
        conn, "INSERT INTO catalog_categories (group_id, name) VALUES (%s, 'Cajas') RETURNING id", (group,)
    )
    return int(await _scalar(conn, INSERT_PRODUCT, (category,)))


async def test_supplier_without_ruc_is_rejected(db_pool: Pool) -> None:
    """R-C10: a supplier needs a RUC."""
    async with db_pool.connection() as conn:
        with pytest.raises(errors.CheckViolation):
            await conn.execute(
                "INSERT INTO catalog_parties (kind, short_name, verification) "
                "VALUES ('supplier', 'X', 'verified')"
            )


async def test_customer_without_ruc_is_inserted(db_pool: Pool) -> None:
    """R-C10: a customer may have no RUC and keeps several emails."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, emails) VALUES ('customer', 'Cliente', %s)",
            (["a@example.com", "b@example.com"],),
        )
        assert await _scalar(conn, "SELECT count(*) FROM catalog_parties") == 1


async def test_duplicate_ruc_is_rejected(db_pool: Pool) -> None:
    """R-C10: two parties never share a RUC."""
    async with db_pool.connection() as conn:
        await _party(conn)
        with pytest.raises(errors.UniqueViolation):
            await _party(conn)


async def test_malformed_ruc_is_rejected(db_pool: Pool) -> None:
    """R-C10: a RUC is 11 digits."""
    async with db_pool.connection() as conn:
        with pytest.raises(errors.CheckViolation):
            await _party(conn, "123")


async def test_product_factor_zero_is_rejected(db_pool: Pool) -> None:
    """R-C10: a product factor is positive."""
    async with db_pool.connection() as conn:
        group = await _scalar(conn, "SELECT id FROM catalog_groups LIMIT 1")
        category = await _scalar(
            conn, "INSERT INTO catalog_categories (group_id, name) VALUES (%s, 'C') RETURNING id", (group,)
        )
        with pytest.raises(errors.CheckViolation):
            await conn.execute(
                "INSERT INTO catalog_products (name, category_id, factor) VALUES ('P', %s, 0)", (category,)
            )


async def test_product_merged_into_itself_is_rejected(db_pool: Pool) -> None:
    """R-C10: a product is never merged into itself."""
    async with db_pool.connection() as conn:
        product = await _product(conn)
        with pytest.raises(errors.CheckViolation):
            await conn.execute("UPDATE catalog_products SET merged_into = id WHERE id = %s", (product,))


@pytest.mark.parametrize(
    ("column", "value"),
    [("anexo_code", "12a4"), ("services", ["Otro"])],
)
async def test_branch_bad_value_is_rejected(db_pool: Pool, column: str, value: object) -> None:
    """R-C10: a branch anexo code is 4 digits and its services come from the fixed list."""
    async with db_pool.connection() as conn:
        party = await _party(conn)
        with pytest.raises(errors.CheckViolation):
            await conn.execute(
                f"INSERT INTO catalog_branches (party_id, name, {column}) VALUES (%s, 'Sede', %s)",  # noqa: S608  fixed names
                (party, value),
            )


async def test_doubt_pair_must_be_ordered_and_unique(db_pool: Pool) -> None:
    """R-C10: a doubt names its pair once, smaller id first."""
    insert = (
        "INSERT INTO catalog_doubts (product_a, product_b, score, reason) VALUES (%s, %s, 0.8, 'similar')"
    )
    async with db_pool.connection() as conn:
        group = await _scalar(conn, "SELECT id FROM catalog_groups LIMIT 1")
        category = await _scalar(
            conn, "INSERT INTO catalog_categories (group_id, name) VALUES (%s, 'C') RETURNING id", (group,)
        )
        low = await _scalar(conn, INSERT_PRODUCT, (category,))
        high = await _scalar(conn, INSERT_PRODUCT, (category,))
        with pytest.raises(errors.CheckViolation):
            async with conn.transaction():
                await conn.execute(insert, (high, low))
        await conn.execute(insert, (low, high))
        with pytest.raises(errors.UniqueViolation):
            await conn.execute(insert, (low, high))


async def test_price_inserts(db_pool: Pool) -> None:
    """R-C17: a price row can be appended."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_PRICE, (await _product(conn), await _party(conn)))
        assert await _scalar(conn, "SELECT count(*) FROM catalog_prices") == 1


@pytest.mark.parametrize(
    "statement",
    ["UPDATE catalog_prices SET amount = 1", "DELETE FROM catalog_prices", "TRUNCATE catalog_prices"],
)
async def test_price_change_is_refused_by_trigger(db_pool: Pool, statement: str) -> None:
    """R-C17: the append-only trigger refuses update, delete and truncate, even to a superuser (E-D026)."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_PRICE, (await _product(conn), await _party(conn)))
        with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
            await conn.execute(statement)


async def test_price_table_grants_hold_no_change_privileges(db_pool: Pool) -> None:
    """R-C17: the table grant lists insert and select but not update, delete or truncate (E-D026)."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT DISTINCT a.privilege_type FROM pg_class c, aclexplode(c.relacl) a "
            "WHERE c.relname = 'catalog_prices'"
        )
        privileges = {row[0] for row in await cur.fetchall()}
    assert {"INSERT", "SELECT"} <= privileges
    assert not privileges & {"UPDATE", "DELETE", "TRUNCATE"}


async def test_non_superuser_update_is_denied_by_grant(db_pool: Pool) -> None:
    """R-C17: a non-superuser role with the owner's privileges is denied by the grant itself (E-D026)."""
    async with db_pool.connection() as conn:
        product, party = await _product(conn), await _party(conn)
        await conn.execute("CREATE ROLE catalog_probe NOLOGIN")
        owner = await _scalar(conn, "SELECT current_user")
        await conn.execute(sql.SQL("GRANT {} TO catalog_probe").format(sql.Identifier(owner)))
        await conn.execute("SET LOCAL ROLE catalog_probe")
        await conn.execute(INSERT_PRICE, (product, party))
        with pytest.raises(errors.InsufficientPrivilege, match="permission denied for table catalog_prices"):
            await conn.execute("UPDATE catalog_prices SET amount = 1")
        await conn.rollback()


async def test_non_superuser_owner_appends_a_correction_but_cannot_update(db_pool: Pool) -> None:
    """R-C17: a non-superuser who owns the tables adds a correction and is denied an update (E-D026)."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        product, party = await _product(conn), await _party(conn)
        await conn.execute("CREATE ROLE catalog_owner_probe NOLOGIN NOSUPERUSER")
        # Foreign key checks run as the owner of the table they read, so the probe owns them all.
        for table in ("catalog_parties", "catalog_products", "catalog_prices"):
            await conn.execute(f"ALTER TABLE {table} OWNER TO catalog_owner_probe")
        await conn.execute("SET LOCAL ROLE catalog_owner_probe")
        old = await _scalar(conn, INSERT_PRICE, (product, party))
        await conn.execute(INSERT_CORRECTION, (product, party, old))
        with pytest.raises(errors.InsufficientPrivilege, match="permission denied for table catalog_prices"):
            await conn.execute("UPDATE catalog_prices SET amount = 1")


async def test_second_correction_of_a_price_is_rejected(db_pool: Pool) -> None:
    """R-C17: the database lets one row at most correct a price."""
    async with db_pool.connection() as conn:
        product, party = await _product(conn), await _party(conn)
        old = await _scalar(conn, INSERT_PRICE, (product, party))
        await conn.execute(INSERT_CORRECTION, (product, party, old))
        with pytest.raises(errors.UniqueViolation):
            await conn.execute(INSERT_CORRECTION, (product, party, old))


async def test_correction_of_a_missing_price_is_rejected(db_pool: Pool) -> None:
    """R-C17: a correction points at a stored price."""
    async with db_pool.connection() as conn:
        params = (await _product(conn), await _party(conn), 0)
        with pytest.raises(errors.ForeignKeyViolation):
            await conn.execute(INSERT_CORRECTION, params)


async def test_seeded_groups_exist(db_pool: Pool) -> None:
    """R-C10: the two catalog groups of the mock-up are seeded."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT name, purpose FROM catalog_groups WHERE purpose = 'catalog' ORDER BY name"
        )
        rows = await cur.fetchall()
    assert rows == [(name, "catalog") for name in sorted(SEEDED_GROUPS)]


async def test_catalog_fold_strips_accents_and_case(db_pool: Pool) -> None:
    """R-C4: catalog_fold lowercases and drops the Spanish accents it lists."""
    async with db_pool.connection() as conn:
        assert await _scalar(conn, "SELECT catalog_fold('Panetón ÑANDÚ')") == "paneton nandu"


async def test_clear_catalog_empties_prices(db_pool: Pool) -> None:
    """R-C17: the test helper empties the append-only price table despite its triggers."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_PRICE, (await _product(conn), await _party(conn)))
        await clear_catalog(conn)
        assert await _scalar(conn, "SELECT count(*) FROM catalog_prices") == 0


async def test_clear_catalog_keeps_the_expenses_group_and_its_categories(db_pool: Pool) -> None:
    """R-C11: clear_catalog leaves Gastos operativos and its six seeded categories in place."""
    async with db_pool.connection() as conn:
        await clear_catalog(conn)
        cur = await conn.execute(
            "SELECT c.name FROM catalog_categories c JOIN catalog_groups g ON g.id = c.group_id "
            "WHERE g.name = %s",
            (EXPENSES_GROUP,),
        )
        names = {row[0] for row in await cur.fetchall()}
    assert names == set(SEEDED_EXPENSE_CATEGORIES)


async def test_clear_catalog_drops_extra_categories_and_keeps_the_seeded_groups(db_pool: Pool) -> None:
    """R-C11: an extra category in the expenses group or in a catalog group is gone after clear_catalog."""
    async with db_pool.connection() as conn:
        expenses_group = await _scalar(
            conn, "SELECT id FROM catalog_groups WHERE name = %s", (EXPENSES_GROUP,)
        )
        catalog_group = await _scalar(
            conn, "SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],)
        )
        await conn.execute(
            "INSERT INTO catalog_categories (group_id, name) VALUES (%s, 'Extra'), (%s, 'Extra')",
            (expenses_group, catalog_group),
        )
        await clear_catalog(conn)
        extras = await _scalar(conn, "SELECT count(*) FROM catalog_categories WHERE name = 'Extra'")
        cur = await conn.execute("SELECT name FROM catalog_groups")
        groups = {row[0] for row in await cur.fetchall()}
    assert extras == 0
    assert groups == {*SEEDED_GROUPS, EXPENSES_GROUP}
