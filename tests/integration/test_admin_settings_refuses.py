"""R-G41: Admin → Ajustes refuses a value the models take but must not be saved today."""

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from pydantic import BaseModel, ConfigDict

from integration.admin_chat import OWNER, Pool
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import PURCHASES, LiveSection, Setting, TextKind
from invoicebot.kernel.registry import Module
from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses.settings import ItfStart, itf_start_is_past

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

KEY = "shop.since"
YAML = """
enabled: [admin, shop]
modules:
  shop: {}
"""
CATALOG = Catalog("SH-", {"SH-1": "Desde"}, title="Tienda", kinds={"SH-1": LABEL})


class SinceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    since: ItfStart = None


class Since(Shop):
    """A made-up module with one start date that /admin refuses when it is past."""

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        kind = TextKind(falta_if_empty=True)
        items = (Setting(KEY, PURCHASES, "SH-1", kind, admin_refuses=itf_start_is_past),)
        self.section = LiveSection(erp.modules["shop"], SinceSettings.model_validate, items)
        return Module(
            name="shop",
            area="admin",
            title="Tienda",
            commands=(),
            button_prefix="sh_",
            handle=_ignore,
            catalog=CATALOG,
            settings=self.section,
        )


async def _ignore(*_args: object) -> None:
    return None


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    shop = Since()
    yield Owner(await start(db_pool, tmp_path, shop, yaml_text=YAML), shop)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def test_a_past_start_is_refused_and_not_saved(owner: Owner) -> None:
    """R-G41: a start before this month gets no preview and nothing is stored."""
    await owner.change(KEY)

    [reply] = await owner.say("01/01/2020")

    assert "Guardar" not in [button.title for button in reply.buttons]
    assert await owner.rows() == {}


async def test_the_first_of_this_month_is_saved(owner: Owner) -> None:
    """R-G41: the current month is accepted."""
    today = datetime.now(ZoneInfo("America/Lima")).date()
    typed = today.replace(day=1).strftime("%d/%m/%Y")
    await owner.change(KEY)

    [preview] = await owner.say(typed)
    await owner.press(preview, "Guardar")

    assert await owner.rows() == {KEY: typed}
