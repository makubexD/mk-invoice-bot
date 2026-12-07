"""The ``k_settings`` store (admin spec R-A16)."""

from datetime import UTC, datetime

import pytest

from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.store.db import Pool

WHEN = datetime(2026, 12, 7, 12, tzinfo=UTC)

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]


async def test_save_replaces_and_delete_reports_whether_there_was_a_row(db_pool: Pool) -> None:
    """R-A16: one row per key; "Original" removes it."""
    async with db_pool.connection() as conn:
        await lock_settings(conn)
        await save_setting(conn, StoredSetting("shop.book", {"tab": "2026"}, "ana", WHEN))
        await save_setting(conn, StoredSetting("shop.book", {"tab": "2027"}, "luis", WHEN))

        assert await stored_settings(conn) == [StoredSetting("shop.book", {"tab": "2027"}, "luis", WHEN)]
        assert await delete_setting(conn, "shop.book")
        assert not await delete_setting(conn, "shop.book")
        assert await stored_settings(conn) == []
