"""The ``{lines}`` of the Compras texts (spec §5)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.screens import listing_of
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: Products that do not exist: the listing shows their quantity with no name.
_LINES = [records.Line(900_000 + n, 900_000 + n, Decimal(n + 1)) for n in range(11)]


async def test_a_listing_past_nine_lines_ends_with_the_effective_cp_540(db_pool: Pool) -> None:
    """R-A3, spec §5: nine lines are shown, then CP-540 as the admin may have changed it."""
    async with db_pool.connection() as conn:
        text = await listing_of(conn, frozenset({"admin"}), _LINES, {"CP-540": "y {n} otras"})

    assert text.splitlines()[0] == "1 × "
    assert len(text.splitlines()) == 9
    assert text.endswith("9 ×  y 2 otras")


async def test_a_listing_of_nine_lines_or_fewer_ends_with_its_last_line(db_pool: Pool) -> None:
    """R-A3, spec §5: nothing is added when every line is shown."""
    async with db_pool.connection() as conn:
        text = await listing_of(conn, frozenset({"admin"}), _LINES[:9], {"CP-540": "y {n} otras"})

    assert text.endswith("9 × ")
