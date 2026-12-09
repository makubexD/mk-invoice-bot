"""Build each enabled module on its own, saying why one did not start (R-K17, admin spec R-A29)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

import yaml
from pydantic import ValidationError

from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import DRIVE_ACCOUNT_USERS, ErpConfig
from invoicebot.kernel.registry import Module, ModuleOff, ModuleProblem, ProblemKind

if TYPE_CHECKING:
    from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory

logger = logging.getLogger(__name__)


def build_modules(
    erp: ErpConfig,
    roles: Roles,
    available: Mapping[str, ModuleFactory],
    deps: ModuleDeps | None,
    level: int = logging.ERROR,
) -> tuple[list[Module], dict[str, ModuleProblem]]:
    """Return the modules that started and why each other enabled one did not.

    A module that failed is taken out of ``enabled`` and the rest are built again, so one that
    needs it sees it is not there. ``level`` is how loudly a module that stays off is logged:
    a build that only asks what would happen is not an error.
    """
    off = {name: ModuleProblem("unknown") for name in erp.enabled if name not in available}
    for name in off:
        logger.log(level, "ERP module %s stays off: there is no module of that name", name)
    while True:
        enabled = tuple(name for name in erp.enabled if name not in off)
        current = erp.model_copy(update={"enabled": enabled})
        built: list[Module] = []
        failed: dict[str, ModuleProblem] = {}
        for name in enabled:
            result = _build(name, current, roles, available[name], deps, level)
            if isinstance(result, ModuleProblem):
                failed[name] = result
            else:
                built.append(result)
        if not failed:
            return built, off
        off |= failed


def _build(
    name: str,
    erp: ErpConfig,
    roles: Roles,
    factory: ModuleFactory,
    deps: ModuleDeps | None,
    level: int,
) -> Module | ModuleProblem:
    section = f"modules.{name}"
    detail = ""
    if section in erp.rejected:
        problem = ModuleProblem("invalid", (section,))
    else:
        try:
            return factory(erp, roles, deps)
        except ModuleOff as err:
            # A factory's own words name keys and seams, never a value.
            problem, detail = _of_rejected(err.problem, erp.rejected), f" ({err})"
            if problem.kind == "server" and name in DRIVE_ACCOUNT_USERS and erp.drive_account is None:
                problem = ModuleProblem("missing", ("modules.expenses.account",))
        except (ValueError, OSError, yaml.YAMLError) as err:
            problem = _problem(name, erp, err)
    # Keys only otherwise: an error's message can echo the values of the file.
    names = ", ".join(problem.names)
    logger.log(level, "ERP module %s stays off: %s %s%s", name, problem.kind, names, detail)
    return problem


def _of_rejected(problem: ModuleProblem, rejected: tuple[str, ...]) -> ModuleProblem:
    """A key left out for its value is a bad one, not a missing one."""
    bad = tuple(key for key in problem.names if key in rejected)
    return ModuleProblem("invalid", bad) if problem.kind == "missing" and bad else problem


def _problem(name: str, erp: ErpConfig, err: Exception) -> ModuleProblem:
    """What a factory's error says about the module's section, by key names alone."""
    section = f"modules.{name}"
    if isinstance(err, ValidationError):
        errors = err.errors(include_input=False, include_context=False, include_url=False)
        kinds: tuple[tuple[str, ProblemKind], ...] = (
            ("missing", "missing"),
            ("extra_forbidden", "unknown_key"),
        )
        for error_type, kind in kinds:
            found = [error for error in errors if error["type"] == error_type]
            if found:
                return ModuleProblem(kind, _keys(section, [error["loc"] for error in found]))
        return ModuleProblem("invalid", _keys(section, [error["loc"] for error in errors]))
    if name not in erp.modules:
        return ModuleProblem("missing", (section,))
    return ModuleProblem("invalid", (section,))


def _keys(section: str, locations: list[tuple[int | str, ...]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(".".join((section, *map(str, loc))) for loc in locations))
