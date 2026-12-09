"""``invoicebot module on|off <name>``: the owner's switch from the server, audited (R-A32).

The chat's Módulos screen is owner only. This command does the same on the host: it stores the same
``switch/<name>`` row, refuses what the screen refuses (a module that would not start, a running module
that needs the one being turned off) and writes the same ``module_switched`` audit row, marked ``via: cli``.
It changes nothing until the bot restarts, as in the chat; ``--dry-run`` only says what would happen.
"""

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.kernel.module_setup import SWITCH
from invoicebot.kernel.registry import ModuleProblem, ModuleState
from invoicebot.kernel.setting_store import StoredSetting, lock_settings, save_setting, stored_settings
from invoicebot.kernel.store import AuditEntry, audit
from invoicebot.store.db import Pool

#: The states the modules would have with the given stored rows; empty when none would run.
StatesFor = Callable[[Sequence[StoredSetting]], Awaitable[Mapping[str, ModuleState]]]

REFUSED_EXIT: Final = 1
_NOW_SQL = "SELECT now()"
_ADMIN: Final = "admin"


async def _db_now(conn: AsyncConnection[Any]) -> datetime:
    """The database clock, as every kernel time is (E-D007)."""
    row = await (await conn.execute(_NOW_SQL)).fetchone()
    if row is None:
        raise RuntimeError("the database gave no time")
    now: datetime = row[0]
    return now


def _off_text(state: ModuleState) -> str:
    if isinstance(state, ModuleProblem):
        return f"{state.kind}: {', '.join(state.names)}" if state.names else state.kind
    return "not asked for"


@dataclass(frozen=True, slots=True)
class SwitchRequest:
    """What the person at the terminal asked for."""

    name: str
    on: bool
    #: The owner's profile id, kept as the row's author and the audit actor.
    actor: str
    #: Say what would happen and store nothing.
    dry_run: bool


async def switch_module(
    pool: Pool,
    request: SwitchRequest,
    *,
    known: Collection[str],
    states_for: StatesFor,
    show: Callable[[str], None],
) -> int:
    """Turn ``name`` on or off for the next start; return the exit code (0 done, 1 refused).

    Args:
        pool: the database pool, opened by the caller.
        request: the module, the wanted state, who asks and whether it is a dry run.
        known: the module names of this build. The admin module is never switched.
        states_for: how the modules would start with a set of stored rows (the same build startup does).
        show: where the lines for the person at the terminal go.
    """
    name, on = request.name, request.on
    if name not in known or name == _ADMIN:
        show(f"module {name}: not a module that can be switched")
        return REFUSED_EXIT
    async with pool.connection() as conn, conn.transaction():
        await lock_settings(conn)
        stored = await stored_settings(conn)
        row_key = f"{SWITCH}{name}"
        now = await _db_now(conn)
        row = StoredSetting(row_key, on, request.actor, now)
        rows = [*(kept for kept in stored if kept.key != row_key), row]
        before = await states_for(stored)
        after = await states_for(rows)
        if on and after.get(name) != "on":
            show(f"{name} would not start: {_off_text(after.get(name, 'off'))}. Nothing changed")
            return REFUSED_EXIT
        stopping = [
            other
            for other, state in before.items()
            if other != name and state == "on" and after.get(other) != "on"
        ]
        if not on and stopping:
            show(f"{name} cannot go off while {', '.join(sorted(stopping))} needs it. Nothing changed")
            return REFUSED_EXIT
        word = "on" if on else "off"
        if request.dry_run:
            show(f"dry run: {name} would go {word}; nothing stored")
            return 0
        await save_setting(conn, row)
        await audit(
            conn, now, AuditEntry(request.actor, _ADMIN, "module_switched", row_key, {"on": on, "via": "cli"})
        )
    show(f"{name}: {word}. Restart the bot for it to apply")
    return 0
