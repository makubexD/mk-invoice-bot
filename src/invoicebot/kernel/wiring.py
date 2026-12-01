"""Build the ERP front door and kernel services from ``erp.yaml``, or nothing when ERP is off (R-K17)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import yaml
from pydantic import ValidationError

from invoicebot.config.models import Config
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig, load_erp_config
from invoicebot.kernel.context import KernelServices, address_taken_for, recipient_channel_for
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.store import DbPerson, db_now, db_people, sync_config_people
from invoicebot.kernel.texts import merge
from invoicebot.pipeline.commands import COMMANDS
from invoicebot.pipeline.intake_config import admin_profiles
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)

#: Builds one module from the ERP config and capture's roles; ``modules.AVAILABLE`` maps names to these.
type ModuleFactory = Callable[[ErpConfig, Roles], Module]

_MODULES_OFF = "every ERP module stays off"


@dataclass(frozen=True, slots=True)
class ErpWiring:
    """The front door and the kernel services it shares with the channel builders (R-K19)."""

    front_door: FrontDoor
    services: KernelServices


async def erp_wiring(
    pool: Pool, config_dir: Path, cfg: Config, available: Mapping[str, ModuleFactory]
) -> ErpWiring | None:
    """Return the front door and services for the enabled modules, or None so capture runs alone.

    Only an enabled setup touches the database: it mirrors the config profiles into ``k_people``
    and loads the database people into the one ``DbSenders`` the channels share (R-K19).
    """
    built = erp_registry(config_dir, cfg, available)
    if built is None:
        return None
    registry, erp = built
    try:
        texts = merge(registry.catalogs())
    except ValueError as err:
        logger.error("ERP modules rejected (%s): %s", err, _MODULES_OFF)
        return None
    async with pool.connection() as conn:
        now = await db_now(conn)
        await sync_config_people(conn, {pid: profile.name for pid, profile in cfg.profiles.items()}, now)
        people = await db_people(conn)
    _log_shadowed_people(cfg, people)
    senders = DbSenders()
    senders.load(people)
    services = KernelServices(
        senders,
        recipient_channel_for(cfg, senders),
        address_taken_for(cfg, senders),
        cfg.owner.timezone,
        MenuSlot(),
    )
    front_door = FrontDoor(registry, timedelta(minutes=erp.focus_timeout_minutes), texts, services)
    return ErpWiring(front_door, services)


def _log_shadowed_people(cfg: Config, people: Iterable[DbPerson]) -> None:
    """Log each database person whose address a config profile also holds; the config one wins."""
    for person in people:
        addresses = {"telegram": person.telegram_user_id, "whatsapp": person.whatsapp}
        for channel, address in addresses.items():
            if address is None:
                continue
            for config_profile_id, profile in cfg.profiles.items():
                if profile.sender_id(channel) == str(address):
                    # Ids only: the number or Telegram id must never reach the log.
                    logger.error(
                        "erp database person shadowed by config",
                        extra={
                            "profile_id": person.profile_id,
                            "config_profile_id": config_profile_id,
                            "channel": channel,
                        },
                    )


def erp_registry(
    config_dir: Path, cfg: Config, available: Mapping[str, ModuleFactory]
) -> tuple[Registry, ErpConfig] | None:
    """Return the registry of the enabled modules and their config, or None; no database access.

    ERP config never stops capture (R-K17): a missing file, an invalid one, an unknown
    module name or modules that clash all leave every module off, the last three with an
    error log.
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
    except ValueError as err:
        logger.error("ERP modules rejected (%s): %s", err, _MODULES_OFF)
        return None
    return registry, erp


def _load(config_dir: Path) -> ErpConfig | None:
    """Load ``erp.yaml``, logging why an unreadable or invalid file turns ERP off."""
    try:
        return load_erp_config(config_dir)
    except (ValidationError, yaml.YAMLError, OSError, UnicodeDecodeError) as err:
        # The error type only: a validation message can echo the file's values.
        logger.error("erp.yaml rejected (%s): %s", type(err).__name__, _MODULES_OFF)
        return None
