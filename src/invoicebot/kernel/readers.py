"""Whether a person may still read a message about an area (R-Q8, R-K11, E-D277).

The outbox asks right before a send, and the release of held messages asks before it queues them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import SenderRole
from invoicebot.kernel import store, texts_es
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.registry import BUSINESS_AREAS, Module
from invoicebot.kernel.summary import may_still_read
from invoicebot.queue.outbox import OutboxRow

#: The text id prefixes that tell their area, kept here so a switched-off module's rows are checked too.
#: ``AD-`` is not one: its cover notices go to people without ``admin``.
_AREAS_BY_PREFIX: Final = {"BA-": "admin", "CA-": "catalogo", "GA-": "gastos", "RC-": "recibos"}


@dataclass(frozen=True)
class Reader:
    """What one person holds now, and which text id prefix needs which area."""

    role: SenderRole
    areas: frozenset[str]
    areas_by_prefix: Mapping[str, str]

    def may_read(self, rule_id: str, button_ids: Sequence[str]) -> bool:
        """Whether a message under ``rule_id`` may still reach them; an area-less one always may."""
        if rule_id == texts_es.SUMMARY_TEXT:
            return may_still_read(button_ids, self.role, self.areas)
        return all(
            area in self.areas for prefix, area in self.areas_by_prefix.items() if rule_id.startswith(prefix)
        )


async def reader(
    conn: AsyncConnection[Any], profile_id: str, role: SenderRole, modules: Iterable[Module]
) -> Reader:
    """Read ``profile_id``'s areas on the database clock; someone deactivated holds none (R-K19).

    ``modules`` are the enabled ones, so a module with no line above is checked too. Does not commit.
    """
    if await store.person_left(conn, profile_id):
        areas: frozenset[str] = frozenset()
    else:
        granted = await store.granted_areas(conn, profile_id, await store.db_now(conn))
        areas = areas_for(role, granted)
    enabled = {m.catalog.prefix: m.area for m in modules if m.area in BUSINESS_AREAS}
    return Reader(role, areas, {**_AREAS_BY_PREFIX, **enabled})


@dataclass(frozen=True)
class SendCheck:
    """The outbox's last question before a row goes out."""

    roles: Roles
    modules: tuple[Module, ...] = ()

    async def __call__(self, conn: AsyncConnection[Any], row: OutboxRow) -> bool:
        """Whether the row's person may still read it; a row with no rule id is not about an area."""
        rule_id = row.payload.get("rule_id")
        if not rule_id:
            return True
        now = await reader(conn, row.to, self.roles.of(row.to), self.modules)
        return now.may_read(rule_id, [button["id"] for button in row.payload.get("buttons") or []])
