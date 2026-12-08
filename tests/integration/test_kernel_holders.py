"""R-K11: who holds an area, as a module's task sees it."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module, ModuleContext, ModuleTask, TaskContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring

pytestmark = pytest.mark.asyncio(loop_scope="session")

_EXAMPLE = load_config(Path(__file__).resolve().parents[2] / "config" / "example.yaml")
OWNER = _EXAMPLE.owner.profile
ADMIN = "asistente"
CFG = _EXAMPLE.model_copy(
    update={
        "profiles": {
            **_EXAMPLE.profiles,
            ADMIN: _EXAMPLE.profiles[ADMIN].model_copy(update={"admin": True}),
        }
    }
)

type Db = AsyncConnectionPool[AsyncConnection[Any]]


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler these tests never call."""


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Db) -> AsyncIterator[None]:
    """Leave no person or grant behind."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_grants")
            await conn.execute("DELETE FROM k_people")

    await wipe()
    yield
    await wipe()


async def test_the_owner_admins_and_live_grants_hold_an_area_once(db_pool: Db, tmp_path: Path) -> None:
    """R-K11: role holders always; granted people while the grant lasts; no one twice."""
    found: list[tuple[str, ...]] = []

    async def look(ctx: TaskContext) -> None:
        async with ctx.transaction() as conn:
            found.append(await ctx.holders(conn, "ventas"))

    def demo(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        catalog = Catalog("DM-", {"DM-001": "Hola"})
        task = ModuleTask("look", time(7, 0), look)
        return Module("demo", "ventas", "Demo", (), "de_", _ignore, catalog, (task,))

    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, CFG, {"demo": demo}, code_key=CODE_KEY)
    assert erp is not None
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        granted, revoked, covering, ended, other = [
            (await store.add_db_person(conn, name, now=now)).profile_id
            for name in ("Granted", "Revoked", "Covering", "Ended", "Other")
        ]
        for person in (granted, revoked, covering):
            await store.grant(conn, person, "ventas", OWNER, now)
        await store.revoke(conn, revoked, "ventas")
        await store.grant(conn, other, "compras", OWNER, now)
        # ``covering`` holds the area twice: their own grant and a cover that still runs.
        for person, ends_at in ((covering, now + timedelta(days=1)), (ended, now - timedelta(days=1))):
            await conn.execute(
                "INSERT INTO k_grants (profile_id, area, granted_by, granted_at, ends_at,"
                " covers_profile_id) VALUES (%s, 'ventas', %s, %s, %s, %s)",
                (person, OWNER, now - timedelta(days=2), ends_at, granted),
            )

    [task] = erp.daily_tasks
    await task.run()

    assert sorted(found[0]) == sorted([OWNER, ADMIN, granted, covering])
