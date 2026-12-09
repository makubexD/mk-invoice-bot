"""The Menú's module entries: which ERP commands each person may see (R-K11)."""

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import SenderRole
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import RECEIPTS_AREA, Registry
from invoicebot.kernel.store import db_now, db_people, granted_areas
from invoicebot.kernel.texts_es import AYUDA_MENU_DESCRIPTION
from invoicebot.pipeline.commands import menu_entries

logger = logging.getLogger(__name__)

#: Capture's Menú entries of a config profile.
BaseEntries = Callable[[str], list[tuple[str, str]]]
#: Sets the Telegram command list of one chat: ``(chat_id, entries)``.
PublishCommands = Callable[[int, list[tuple[str, str]]], Awaitable[None]]


#: Stands for every person in a list of profile ids to refresh.
EVERYONE = "*"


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
    return [
        (c.name, registry.texts.get(c.description, c.description))
        for m in registry.modules
        if m.area in areas
        for c in m.commands
    ]


#: The capture commands a receipt user may run: their own receipts only (R-U3, R-U6).
RECEIPT_COMMANDS = ("estado", "pendientes", "cancelar", "reprocesar")


def receipts_on(registry: Registry) -> bool:
    """Return whether the receipts module is enabled (R-U2)."""
    return any(m.area == RECEIPTS_AREA for m in registry.modules)


def with_receipt_entries(
    registry: Registry, areas: frozenset[str], entries: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Return ``entries``, then capture's receipt commands for a holder of ``recibos`` (R-U8)."""
    if RECEIPTS_AREA in areas and receipts_on(registry):
        return [*entries, *(e for e in menu_entries(False) if e[0] in RECEIPT_COMMANDS)]
    return entries


def db_person_menu(entries: list[tuple[str, str]], texts: Mapping[str, str]) -> list[tuple[str, str]]:
    """Return a database person's Menú: ``entries``, or one ``ayuda`` entry when there are none.

    It is never empty (R-K15, R-K21): the Bot API does not say whether an empty chat list
    counts as set, and if it does not, the chat shows capture's default Menú.
    """
    return entries or [("ayuda", texts[AYUDA_MENU_DESCRIPTION])]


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


async def module_menus(
    conn: AsyncConnection[Any], registry: Registry, roles: Roles, profile_ids: Iterable[str]
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, int]]:
    """Return each person's Menú entries beyond capture's, and the database people's Telegram ids.

    Those are a profile's ERP module entries (R-K11). Database people count as senders, and each
    one gets a list that is never empty: ``ayuda`` when it has no module commands (R-K15). Only reads.
    """
    now = await db_now(conn)
    people = await db_people(conn)
    by_role: dict[str, SenderRole] = {profile_id: roles.of(profile_id) for profile_id in profile_ids}
    by_role.update({person.profile_id: "sender" for person in people})
    extras = await menu_extras(conn, registry, by_role, now)
    for person in people:
        areas = await granted_areas(conn, person.profile_id, now)
        entries = with_receipt_entries(registry, areas, extras.get(person.profile_id, []))
        extras[person.profile_id] = db_person_menu(entries, registry.texts)
    telegram_ids = {p.profile_id: p.telegram_user_id for p in people if p.telegram_user_id is not None}
    return extras, telegram_ids


@dataclass(frozen=True)
class MenuPorts:
    """The two calls the refresher is given: capture's entries and the Telegram publish."""

    base_entries: BaseEntries
    publish: PublishCommands


class TelegramMenuRefresher:
    """Republishes the Telegram Menú: capture's entries plus the module entries a person may see (R-K15)."""

    def __init__(
        self,
        pool: AsyncConnectionPool[AsyncConnection[Any]],
        registry: Registry,
        roles: Roles,
        db_senders: DbSenders,
        telegram_ids: Mapping[str, int],
        ports: MenuPorts,
    ) -> None:
        self._pool = pool
        self._registry = registry
        self._roles = roles
        self._db_senders = db_senders
        self._telegram_ids = telegram_ids
        self._ports = ports

    async def __call__(self, profile_ids: Iterable[str]) -> None:
        """Publish each Menú (``EVERYONE`` is every person), skipping those with no Telegram id."""
        profile_ids = list(profile_ids)
        everyone = EVERYONE in profile_ids
        chat_ids = self._db_senders.telegram_ids
        if everyone:
            profile_ids = list(dict.fromkeys([*self._telegram_ids, *chat_ids]))
        targets = [(p, chat_ids[p] if p in chat_ids else self._telegram_ids.get(p)) for p in profile_ids]
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("SET TRANSACTION READ ONLY")
            now = await db_now(conn)
            menus = [
                (profile_id, chat_id, await self._entries(conn, profile_id, now))
                for profile_id, chat_id in targets
                if chat_id is not None
            ]
        if everyone:
            # A config person with nothing of their own stays on the default Menú, as at startup (D187):
            # a chat Menú would stop following it.
            menus = [m for m in menus if m[2] != self._ports.base_entries(m[0])]
        for _, chat_id, entries in menus:
            try:
                await self._ports.publish(chat_id, entries)
            except Exception as err:  # top-level boundary: one failed chat must not stop the others
                logger.warning("Menú publish failed (%s)", type(err).__name__)

    async def _entries(
        self, conn: AsyncConnection[Any], profile_id: str, now: datetime
    ) -> list[tuple[str, str]]:
        """Return capture's entries plus the module entries.

        A database person has the module entries, then capture's receipt commands when they hold
        ``recibos`` and the receipts module is on (R-U8).
        """
        areas = areas_for(self._roles.of(profile_id), await granted_areas(conn, profile_id, now))
        entries = module_entries(self._registry, areas)
        if self._db_senders.is_db(profile_id):
            entries = with_receipt_entries(self._registry, areas, entries)
            return db_person_menu(entries, self._registry.texts)
        return [*self._ports.base_entries(profile_id), *entries]
