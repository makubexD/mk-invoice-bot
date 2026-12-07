"""The kernel's settings seam: loaded at startup, used after the commit (admin spec R-A16, R-A18)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from integration.admin_chat import OWNER, Pool
from integration.settings_shop import Shop, start
from invoicebot.kernel.setting_store import StoredSetting, save_setting

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]


async def test_a_stored_setting_is_in_use_from_startup(db_pool: Pool, tmp_path: Path) -> None:
    """R-A16: the stored value wins over the host file's."""
    async with db_pool.connection() as conn:
        row = StoredSetting("shop.book", {"tab": "2027"}, OWNER, datetime.now(UTC))
        await save_setting(conn, row)
    shop = Shop()

    await start(db_pool, tmp_path, shop)

    assert shop.current.book.tab == "2027"


async def test_a_change_is_used_once_the_message_commits(db_pool: Pool, tmp_path: Path) -> None:
    """R-A18: no restart is needed."""
    shop = Shop()
    chat = await start(db_pool, tmp_path, shop)

    await chat.send(button_id="sh_set")

    assert shop.current.book.first_row == 9


async def test_a_failed_handler_changes_no_setting(db_pool: Pool, tmp_path: Path) -> None:
    """R-A18: a change that did not commit is not used."""
    shop = Shop()
    chat = await start(db_pool, tmp_path, shop)

    await chat.send(button_id="sh_fail")

    assert shop.current.book.first_row == 7
