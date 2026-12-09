"""Integration tests for ``invoicebot module on|off``: the owner's audited switch from the server (R-A32)."""

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.module_setup import SWITCH
from invoicebot.kernel.registry import ModuleProblem, ModuleState
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.module_switch import REFUSED_EXIT, StatesFor, SwitchRequest, switch_module

pytestmark = pytest.mark.asyncio(loop_scope="session")

OWNER = "p-owner-switch"
KNOWN = ("admin", "catalog", "bank")


@pytest_asyncio.fixture(loop_scope="session")
async def clean(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], empty_settings: None
) -> AsyncIterator[None]:
    """Remove the audit rows a test made; ``empty_settings`` removes the settings."""
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_audit WHERE actor_profile_id = %s", (OWNER,))


def _states(*, catalog: ModuleState = "on", bank: ModuleState = "off", needs: bool = False) -> StatesFor:
    """States by rows: a module is on with its switch stored as on, as startup would read ``switch/``."""

    async def states_for(rows: Sequence[StoredSetting]) -> Mapping[str, ModuleState]:
        switched = {row.key.removeprefix(SWITCH): row.value for row in rows if row.key.startswith(SWITCH)}
        state: dict[str, ModuleState] = {"admin": "on"}
        state["catalog"] = catalog if switched.get("catalog") else "off"
        state["bank"] = bank if switched.get("bank") else "off"
        if needs and not switched.get("catalog"):
            state["bank"] = ModuleProblem("needs", ("catalog",))  # bank needs the catalog
        return state

    return states_for


async def _switch(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    name: str,
    on: bool | None,
    states_for: StatesFor,
    *,
    dry_run: bool = False,
) -> tuple[int, list[str]]:
    shown: list[str] = []
    code = await switch_module(
        pool,
        SwitchRequest(name, ("original" if on is None else "on" if on else "off"), OWNER, dry_run),
        known=KNOWN,
        states_for=states_for,
        show=shown.append,
    )
    return code, shown


async def _audit(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT module, action, subject, detail FROM k_audit WHERE actor_profile_id = %s", (OWNER,)
        )
        return await cur.fetchall()


@pytest.mark.usefixtures("clean")
async def test_on_stores_the_switch_and_an_audit_row_marked_cli(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A32: turning a module on stores switch/<name> and writes module_switched with via cli."""
    code, shown = await _switch(db_pool, "catalog", True, _states())

    assert code == 0
    assert shown == ["catalog: on. Restart the bot for it to apply"]
    async with db_pool.connection() as conn:
        rows = [(r.key, r.value, r.changed_by) for r in await stored_settings(conn)]
    assert rows == [("switch/catalog", True, OWNER)]
    assert await _audit(db_pool) == [
        ("admin", "module_switched", "switch/catalog", {"before": None, "after": True, "via": "cli"})
    ]


@pytest.mark.usefixtures("clean")
async def test_dry_run_stores_nothing(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-A32: --dry-run says what would happen and writes no setting and no audit row."""
    code, shown = await _switch(db_pool, "catalog", True, _states(), dry_run=True)

    assert (code, shown) == (0, ["dry run: catalog would go on; nothing stored. Add --yes to apply"])
    async with db_pool.connection() as conn:
        assert await stored_settings(conn) == []
    assert await _audit(db_pool) == []


@pytest.mark.usefixtures("clean")
async def test_on_is_refused_when_the_module_would_not_start(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A32: a module that would not start is refused with its reason and nothing is stored."""
    problem = ModuleProblem("missing", ("modules.catalog.folder",))

    code, shown = await _switch(db_pool, "catalog", True, _states(catalog=problem))

    assert code == REFUSED_EXIT
    assert shown == ["catalog would not start: missing: modules.catalog.folder. Nothing changed"]
    async with db_pool.connection() as conn:
        assert await stored_settings(conn) == []
    assert await _audit(db_pool) == []


@pytest.mark.usefixtures("clean")
async def test_off_is_refused_while_a_running_module_needs_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A32: a module that another running module needs cannot go off."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_settings (key, value, changed_by, changed_at) VALUES"
            " ('switch/catalog', 'true', %s, now()), ('switch/bank', 'true', %s, now())",
            (OWNER, OWNER),
        )

    code, shown = await _switch(db_pool, "catalog", False, _states(bank="on", needs=True))

    assert code == REFUSED_EXIT
    assert shown == ["catalog cannot go off while bank needs it. Nothing changed"]
    assert await _audit(db_pool) == []
    async with db_pool.connection() as conn:
        assert {r.key: r.value for r in await stored_settings(conn)} == {
            "switch/catalog": True,
            "switch/bank": True,
        }


@pytest.mark.usefixtures("clean")
@pytest.mark.parametrize("name", ["admin", "nope"])
async def test_admin_and_unknown_names_are_not_switched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], name: str
) -> None:
    """R-A32: the admin module and a name this build lacks are refused before any change."""
    code, shown = await _switch(db_pool, name, True, _states())

    assert code == REFUSED_EXIT
    assert shown == [f"module {name}: not a module that can be switched"]
    assert await _audit(db_pool) == []


@pytest.mark.usefixtures("clean")
async def test_off_stores_false_and_an_audit_row(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-A32: turning a module off stores switch/<name> = false and audits on false via cli."""
    code, shown = await _switch(db_pool, "catalog", False, _states())

    assert (code, shown) == (0, ["catalog: off. Restart the bot for it to apply"])
    async with db_pool.connection() as conn:
        assert [(r.key, r.value) for r in await stored_settings(conn)] == [("switch/catalog", False)]
    assert await _audit(db_pool) == [
        ("admin", "module_switched", "switch/catalog", {"before": None, "after": False, "via": "cli"})
    ]


@pytest.mark.usefixtures("clean")
async def test_original_removes_the_choice_and_audits_before_and_after(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A32: original deletes switch/<name> and audits module_choice_removed with the old value."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_settings (key, value, changed_by, changed_at)"
            " VALUES ('switch/catalog', 'true', %s, now())",
            (OWNER,),
        )

    code, shown = await _switch(db_pool, "catalog", None, _states())

    assert (code, shown) == (0, ["catalog: original. Restart the bot for it to apply"])
    async with db_pool.connection() as conn:
        assert await stored_settings(conn) == []
    assert await _audit(db_pool) == [
        ("admin", "module_choice_removed", "switch/catalog", {"before": True, "after": None, "via": "cli"})
    ]


@pytest.mark.usefixtures("clean")
async def test_the_audit_row_holds_the_value_the_choice_had_before(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A32: switching a module that already has a stored choice audits that choice as before."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_settings (key, value, changed_by, changed_at)"
            " VALUES ('switch/catalog', 'false', %s, now())",
            (OWNER,),
        )

    code, _shown = await _switch(db_pool, "catalog", True, _states())

    assert code == 0
    assert await _audit(db_pool) == [
        ("admin", "module_switched", "switch/catalog", {"before": False, "after": True, "via": "cli"})
    ]
