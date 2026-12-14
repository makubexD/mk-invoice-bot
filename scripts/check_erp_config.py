#!/usr/bin/env python3
"""Validate the ERP module config file (R-K17, admin spec R-A29).

Usage: ``check_erp_config.py [path]``. Prints ``ok`` and exits 0, or prints one line per problem
and exits 1. Every module that is enabled or has a section is built as startup builds it, with
seams that are never used, so a module that would stay off is named. With a ``config.yaml``
beside the file, the Google accounts the modules name must be in it, and an enabled expenses
needs an active bank account. With ``DATABASE_URL`` set, what /admin stored is put on top of the
file, as startup does (E-D520); without it the file is judged alone and stderr says so.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import httpx
import psycopg
import yaml
from pydantic import ValidationError

from invoicebot.config.loader import load_config
from invoicebot.erp_seams import dry_deps
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import (
    DRIVE_ACCOUNT_USERS,
    ErpConfig,
    read_erp_config,
    usable_erp_config,
)
from invoicebot.kernel.files import MediaSlot
from invoicebot.kernel.module_health import build_modules
from invoicebot.kernel.module_setup import apply
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.catalog.normalize import load_dictionary
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.pipeline.intake_config import admin_profiles
from invoicebot.settings import Settings

DEFAULT_CONFIG_PATH = "config/erp.example.yaml"
_STAND_IN = Path(__file__).resolve().parents[1] / "config" / "example.yaml"
_DATABASE_TIMEOUT_S = 10


def _check_catalog(erp: ErpConfig) -> None:
    """Load what the catalog reads at startup.

    Raises:
        ValueError: a bad ``modules.catalog`` section or dictionary content.
        yaml.YAMLError: the dictionary is not YAML.
        OSError: the dictionary cannot be read.
    """
    settings = CatalogSettings.from_erp(erp)
    if settings.dictionary is not None:
        load_dictionary(settings.dictionary)


def _check_expenses(erp: ErpConfig) -> None:
    """Load the expenses section and, when the module is on, check it has an account to pay from.

    Raises:
        ValueError: a bad section or no active account.
    """
    settings = ExpenseSettings.from_erp(erp)
    if "expenses" in erp.enabled and not any(account.active for account in settings.accounts):
        raise ValueError("modules.bank.accounts has no active account to pay from")


#: The modules whose own check says more than a startup would: it may quote the file.
_SECTION_CHECKS: Mapping[str, Callable[[ErpConfig], object]] = {
    "catalog": _check_catalog,
    "bank": BankSettings.from_erp,
    "expenses": _check_expenses,
}


def _section_problems(erp: ErpConfig, names: tuple[str, ...]) -> dict[str, str]:
    problems: dict[str, str] = {}
    for name, check in _SECTION_CHECKS.items():
        if name not in names:
            continue
        try:
            check(erp)
        except (ValueError, yaml.YAMLError, OSError) as exc:
            problems[name] = " ".join(str(exc).split())
    return problems


def _startup_problems(erp: ErpConfig, config_dir: Path, names: tuple[str, ...]) -> dict[str, str]:
    """What startup would say of each of ``names`` that would stay off.

    The example ``config.yaml`` stands in for the host's: the seams only need it to have one.
    """
    cfg = load_config(_STAND_IN)
    checked = erp.model_copy(update={"enabled": names})
    bare = ModuleDeps(
        sunat=object(),  # type: ignore[arg-type]  # a module only holds it while it is built
        company_ruc=cfg.owner.ruc,
        media=MediaSlot(),
        data_dir=config_dir,
    )
    # The seams are built for the modules checked, not for the file's own ``enabled``.
    deps = dry_deps(bare, cfg, config_dir, httpx.AsyncClient(), checked)
    roles = Roles(cfg.owner.profile, admin_profiles(cfg))
    _, off = build_modules(checked, roles, AVAILABLE, deps)
    return {name: " ".join((problem.kind, *problem.names)) for name, problem in off.items()}


def _account_problems(erp: ErpConfig, config: Path) -> dict[str, str]:
    """The Google accounts of the enabled modules that ``config`` does not list, by section.

    Raises:
        yaml.YAMLError: ``config`` is not YAML.
        OSError: ``config`` cannot be read.
    """
    document = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    known = (document.get("google") or {}).get("accounts") or {}
    on = set(erp.enabled)
    expenses = erp.modules.get("expenses", {})
    named = [
        ("modules.expenses", {"expenses"}, expenses.get("account")),
        ("modules.expenses", {"expenses"}, expenses.get("mailbox_account")),
        ("modules.expenses", set(DRIVE_ACCOUNT_USERS), erp.drive_account),
        ("mail", {"sales", "purchases"}, None if erp.mail is None else erp.mail.account),
    ]
    return {
        section: f"Google account '{name}' is not under google.accounts of {config.name}"
        for section, users, name in named
        if on & users and name and name not in known
    }


async def _stored_choices(url: str) -> list[StoredSetting]:
    """Return what /admin stored in the database at ``url``.

    Raises:
        psycopg.Error: the database cannot be read.
    """
    # One connection, not a pool: a pool logs libpq's message, which names the host and the user.
    async with await psycopg.AsyncConnection.connect(url, connect_timeout=_DATABASE_TIMEOUT_S) as conn:
        return await stored_settings(conn)


def _still_rejected(exc: ValidationError, rejected: tuple[str, ...]) -> list[str]:
    """One line per error of the file under a key of ``rejected``, without the value."""
    located = ((".".join(map(str, error["loc"])), error["msg"]) for error in exc.errors())
    under = tuple(f"{key}." for key in rejected)
    return [f"{where}: {message}" for where, message in located if f"{where}.".startswith(under)]


def _problems(path: Path, choices: Sequence[StoredSetting]) -> list[str]:
    """Every problem of the file at ``path`` with ``choices`` on top.

    Raises:
        ValueError: the file as a whole does not load.
        yaml.YAMLError: it, or the ``config.yaml`` beside it, is not YAML.
        OSError: one of them cannot be read.
    """
    file = usable_erp_config(path)
    erp = apply(file, choices)
    lines: list[str] = []
    # Only what startup would still leave out: a stored choice replaces a bad value.
    if erp.rejected:
        try:
            read_erp_config(path)
        except ValidationError as exc:
            lines += _still_rejected(exc, erp.rejected)
    lines += [f"enabled: there is no module '{name}'" for name in erp.enabled if name not in AVAILABLE]
    names = tuple(name for name in erp.enabled if name in AVAILABLE)
    # An expenses section is checked even while off: bank reads its account.
    extra = ("expenses",) if "expenses" in erp.modules else ()
    found = {
        f"modules.{name}": problem
        for name, problem in (
            _startup_problems(erp, path.parent, names) | _section_problems(erp, (*names, *extra))
        ).items()
    }
    config = path.with_name("config.yaml")
    if config.exists():
        for section, problem in _account_problems(erp, config).items():
            found.setdefault(section, problem)
    return lines + [f"{section}: {problem}" for section, problem in found.items()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the ERP module configuration.")
    parser.add_argument(
        "path",
        nargs="?",
        default=DEFAULT_CONFIG_PATH,
        help=f"config file to validate (default: {DEFAULT_CONFIG_PATH})",
    )
    args = parser.parse_args(argv)
    # The problems are printed below; the module builder's log lines would say them twice.
    logging.getLogger("invoicebot").addHandler(logging.NullHandler())
    url = Settings().database_url
    choices: list[StoredSetting] = []
    if url is None:
        print("note: no DATABASE_URL, so what was chosen in /admin is not read", file=sys.stderr)
    else:
        try:
            choices = asyncio.run(_stored_choices(url))
        except psycopg.Error as exc:
            # The class only: the message can name the database's user and host.
            print(f"database: what /admin stored could not be read ({type(exc).__name__})")
            return 1
    try:
        lines = _problems(Path(args.path), choices)
    except (ValueError, yaml.YAMLError, OSError) as exc:
        print(exc)
        return 1
    print("\n".join(lines) or "ok")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
