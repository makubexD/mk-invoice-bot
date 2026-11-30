"""Build the ERP front door from ``erp.yaml`` at startup, or nothing when ERP is off (R-K17)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path

import yaml
from pydantic import ValidationError

from invoicebot.config.models import Config
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig, load_erp_config
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.store import sync_config_people
from invoicebot.kernel.texts import merge
from invoicebot.pipeline.commands import COMMANDS
from invoicebot.pipeline.intake_config import admin_profiles
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)

#: Builds one module from the ERP config and capture's roles; ``modules.AVAILABLE`` maps names to these.
type ModuleFactory = Callable[[ErpConfig, Roles], Module]

_MODULES_OFF = "every ERP module stays off"


async def erp_wiring(
    pool: Pool, config_dir: Path, cfg: Config, available: Mapping[str, ModuleFactory]
) -> FrontDoor | None:
    """Return the front door for the enabled modules, or None so capture runs alone.

    ERP config never stops capture (R-K17): a missing file, an invalid one, an unknown
    module name or modules that clash all leave every module off, the last three with an
    error log. Only an enabled setup touches the database, to mirror the config profiles
    into ``k_people``.
    """
    erp = _load(config_dir)
    if erp is None or not erp.enabled:
        return None
    unknown = sorted(set(erp.enabled) - set(available))
    if unknown:
        logger.error("erp.yaml names unknown modules %s: %s", unknown, _MODULES_OFF)
        return None
    roles = Roles(cfg.owner.profile, admin_profiles(cfg))
    try:
        registry = Registry.build((available[name](erp, roles) for name in erp.enabled), frozenset(COMMANDS))
        texts = merge(registry.catalogs())
    except ValueError as err:
        logger.error("ERP modules rejected (%s): %s", err, _MODULES_OFF)
        return None
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT now()")
        row = await cur.fetchone()
        if row is None:
            raise RuntimeError("SELECT now() returned no row")
        await sync_config_people(conn, {pid: profile.name for pid, profile in cfg.profiles.items()}, row[0])
    return FrontDoor(registry, timedelta(minutes=erp.focus_timeout_minutes), texts)


def _load(config_dir: Path) -> ErpConfig | None:
    """Load ``erp.yaml``, logging why an unreadable or invalid file turns ERP off."""
    try:
        return load_erp_config(config_dir)
    except (ValidationError, yaml.YAMLError, OSError) as err:
        # The error type only: a validation message can echo the file's values.
        logger.error("erp.yaml rejected (%s): %s", type(err).__name__, _MODULES_OFF)
        return None
