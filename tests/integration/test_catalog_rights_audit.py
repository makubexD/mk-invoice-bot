"""Integration tests for the catalog rights and audit helpers."""

from collections.abc import Set as AbstractSet
from datetime import UTC, datetime
from typing import Any, get_args

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.catalog.audit import audit_change, subject_of
from invoicebot.modules.catalog.rights import Action, CatalogDenied, allowed, require

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("areas", "action", "expected"),
    [
        ({"compras"}, "add_supplier", True),
        ({"compras"}, "add_customer", False),
        ({"ventas"}, "add_product", True),
        ({"ventas"}, "add_price", False),
        ({"ventas"}, "view_prices", False),
        ({"compras", "ventas"}, "add_customer", True),
        ({"compras"}, "merge", False),
        (frozenset(), "view_products", False),
    ],
)
def test_allowed_by_areas_matches_rights_table(
    areas: AbstractSet[str], action: Action, expected: bool
) -> None:
    """R-C18: an area set allows the union of what each of its areas allows."""
    assert allowed(areas, action) is expected


@pytest.mark.parametrize("action", get_args(Action))
def test_allowed_admin_allows_every_action(action: Action) -> None:
    """R-C18: the admin does everything."""
    assert allowed({"admin"}, action) is True


def test_require_without_right_raises_denied_with_action() -> None:
    """R-C18: only the admin hides; the refusal names the action."""
    with pytest.raises(CatalogDenied, match="hide") as denied:
        require({"ventas"}, "hide")

    assert denied.value.action == "hide"


@pytest.mark.asyncio(loop_scope="session")
async def test_audit_change_writes_one_catalog_row(db_pool: Pool) -> None:
    """R-C19: a change writes an audit row with the record and the fields changed."""
    detail = {"fields": {"terms": "30 días"}}
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        await audit_change(conn, NOW, "ana", "supplier_edited", subject_of("supplier", 3), detail)
        cur = await conn.execute(
            "SELECT at, actor_profile_id, module, action, subject, detail FROM k_audit "
            "WHERE actor_profile_id = 'ana' AND at = %s",
            (NOW,),
        )
        rows = await cur.fetchall()

    assert rows == [(NOW, "ana", "catalog", "supplier_edited", "supplier:3", detail)]
