"""The Menú's module entries: which ERP commands each person may see (R-K11)."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from psycopg import AsyncConnection

from invoicebot.channels.base import SenderRole
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.registry import Registry
from invoicebot.kernel.store import granted_areas


class MenuRefresher(Protocol):
    """Republishes the Telegram Menú of the given people, after the message's transaction commits (R-K15)."""

    async def __call__(self, profile_ids: Iterable[str]) -> None:
        """Refresh the Menú of each profile id."""


@dataclass(eq=False)
class MenuSlot:
    """Holds the ``MenuRefresher``, set late because the front door is built before the Telegram client."""

    refresher: MenuRefresher | None = None


def module_entries(registry: Registry, areas: frozenset[str]) -> list[tuple[str, str]]:
    """Return ``(name, description)`` of each command whose module area is in ``areas``, in registry order."""
    return [(c.name, c.description) for m in registry.modules if m.area in areas for c in m.commands]


async def menu_extras(
    conn: AsyncConnection[Any], registry: Registry, roles: Mapping[str, SenderRole], now: datetime
) -> dict[str, list[tuple[str, str]]]:
    """Return each profile id's module entries; profiles with none are left out. Does not commit."""
    extras: dict[str, list[tuple[str, str]]] = {}
    for profile_id, role in roles.items():
        areas = areas_for(role, await granted_areas(conn, profile_id, now))
        if entries := module_entries(registry, areas):
            extras[profile_id] = entries
    return extras
