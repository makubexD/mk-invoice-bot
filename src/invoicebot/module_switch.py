"""``invoicebot module on|off|original <name>``: the owner's switch from the server, audited (R-A32).

The chat's Módulos screen is owner only. This command does the same on the host: it stores the same
``switch/<name>`` row (``original`` removes it, so ``erp.yaml`` decides again), refuses what the screen
refuses (a module that would not start, a module that would stop with it) and writes the same audit rows
with ``before``, ``after`` and ``via: cli``, masked as the admin history masks them (R-A40).
Unlike the chat it does not restart the bot: a stored switch applies at the next start, and the person
restarts. Without ``--yes`` it only says what would happen.
"""

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from invoicebot.kernel.module_control import cannot_start, would_stop
from invoicebot.kernel.module_setup import SWITCH
from invoicebot.kernel.registry import ModuleProblem, ModuleState
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.kernel.store import AuditEntry, audit, db_now
from invoicebot.modules.admin.history import masked
from invoicebot.store.db import Pool

#: The states the modules would have with the given stored rows; empty when none would run.
StatesFor = Callable[[Sequence[StoredSetting]], Awaitable[Mapping[str, ModuleState]]]

type Action = Literal["on", "off", "original"]

REFUSED_EXIT: Final = 1
_ADMIN: Final = "admin"


def _problems(states: Mapping[str, ModuleState]) -> dict[str, ModuleProblem]:
    """The modules that are enabled but would not start, with why."""
    return {name: state for name, state in states.items() if isinstance(state, ModuleProblem)}


def _off_text(problem: ModuleProblem) -> str:
    return f"{problem.kind}: {', '.join(problem.names)}" if problem.names else problem.kind


@dataclass(frozen=True, slots=True)
class SwitchRequest:
    """What the person at the terminal asked for."""

    name: str
    #: ``on``, ``off``, or ``original``: remove the stored choice so ``erp.yaml`` decides again.
    action: Action
    #: The owner's profile id, kept as the row's author and the audit actor.
    actor: str
    #: Say what would happen and store nothing: the default until ``--yes``.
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
    name = request.name
    if name not in known or name == _ADMIN:
        show(f"module {name}: not a module that can be switched")
        return REFUSED_EXIT
    async with pool.connection() as conn, conn.transaction():
        await lock_settings(conn)
        stored = await stored_settings(conn)
        row_key = f"{SWITCH}{name}"
        now = await db_now(conn)
        was = next((kept.value for kept in stored if kept.key == row_key), None)
        kept_rows = [kept for kept in stored if kept.key != row_key]
        row = StoredSetting(row_key, request.action == "on", request.actor, now)
        rows = kept_rows if request.action == "original" else [*kept_rows, row]
        before = await states_for(stored)
        after = await states_for(rows)
        enabled = after.get(name, "off") != "off" if request.action == "original" else request.action == "on"
        if enabled and after.get(name) != "on":
            problem = cannot_start(name, _problems(after))
            reason = (
                _off_text(problem) if problem else "the ERP would not start with this change (see the log)"
            )
            show(f"{name} would not start: {reason}. Nothing changed")
            return REFUSED_EXIT
        stopping = would_stop(name, _problems(before), _problems(after), before)
        if not enabled and stopping:
            show(f"{name} cannot go off while {', '.join(sorted(stopping))} needs it. Nothing changed")
            return REFUSED_EXIT
        result = "original" if request.action == "original" else request.action
        if request.dry_run:
            show(f"dry run: {name} would go {result}; nothing stored. Add --yes to apply")
            return 0
        if request.action == "original":
            await delete_setting(conn, row_key)
            audit_action, detail = "module_choice_removed", {"before": was, "after": None}
        else:
            await save_setting(conn, row)
            audit_action, detail = "module_switched", {"before": was, "after": row.value}
        entry = AuditEntry(
            request.actor, _ADMIN, audit_action, row_key, {**masked(row_key, detail), "via": "cli"}
        )
        await audit(conn, now, entry)
    show(f"{name}: {result}. Restart the bot for it to apply")
    return 0
