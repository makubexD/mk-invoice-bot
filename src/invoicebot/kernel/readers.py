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
_AREAS_BY_PREFIX: Final = {
    "AD-": "admin",
    "BA-": "admin",
    "CA-": "catalogo",
    "CP-": "compras",
    "EM-": "embarques",
    "GA-": "gastos",
    "IM-": "admin",
    "RC-": "recibos",
    "RS-": "admin",
    "VE-": "ventas",
}
#: What a module's buttons need, for the pending list (K-015), whose rows are records of several areas.
_AREAS_BY_BUTTON: Final = {
    "ban_": "admin",
    "cat_": "catalogo",
    "com_": "compras",
    "emb_": "embarques",
    "gas_": "gastos",
    "imp_": "admin",
    "rc_": "recibos",
    "res_": "admin",
    "ven_": "ventas",
}
#: Cover and address notices go to people without ``admin``; AD-006 answers taking away one's own.
_ANYONE: Final = frozenset({"AD-006", "AD-026", "AD-027", "AD-029", "AD-033", "AD-034"})
#: The outcome of a claim the person sent (approved, rejected, repaid): theirs while they are still with the
#: bot, whatever area they hold now (receipts spec, E-D503).
_OWN_OUTCOMES: Final = frozenset({"RC-019", "RC-020", "RC-023", "RC-025"})
#: Module texts that Ajustes answers a refused value with, to someone who may hold only ``admin``.
ADMIN_ANSWERS: Final = frozenset(
    {
        "CA-370",
        "CP-532",
        "EM-036",
        "EM-541",
        "EM-613",
        "EM-618",
        "GA-540",
        "GA-541",
        "GA-544",
        "GA-548",
        "GA-560",
    }
    | {"VE-534", "VE-535", "VE-536"}
)
#: The partner module's owner screens (R-PD14): the owner and config admins never hold ``colaborador``.
#: The approval texts are the owner's too (R-PD8), so a collaborator does not read them.
PARTNER_REFUSAL: Final = "PD-070"
PARTNER_OWNER_TEXTS: Final = (
    frozenset(f"PD-{n:03d}" for n in range(90, 115))
    | frozenset(f"PD-{n:03d}" for n in range(50, 70))
    | frozenset({"PD-035", "PD-036", "PD-041", "PD-042", "PD-044"})
)
#: The partner texts both the collaborator and the owner read (R-PD8): missing rate and stale tap.
PARTNER_SHARED_TEXTS: Final = frozenset({"PD-046", "PD-049"})


@dataclass(frozen=True)
class Reader:
    """What one person holds now, and which text and button id prefixes need which area."""

    role: SenderRole
    areas: frozenset[str]
    #: False once the person was removed from the bot (R-K19).
    active: bool
    areas_by_prefix: Mapping[str, str]
    areas_by_button: Mapping[str, str]
    #: The texts a module names for a guest area, by text id (R-E5).
    guest_texts: Mapping[str, str]

    def may_read(self, rule_id: str, button_ids: Sequence[str]) -> bool:
        """Whether a message under ``rule_id`` may still reach them; an area-less one always may."""
        if rule_id == texts_es.SUMMARY_TEXT:
            return may_still_read(button_ids, self.role, self.areas)
        if rule_id in _ANYONE or self.guest_texts.get(rule_id) in self.areas:
            return True
        if rule_id in _OWN_OUTCOMES and not button_ids:  # a button would open the area again
            return self.active
        if (
            rule_id in ADMIN_ANSWERS
            or rule_id in PARTNER_OWNER_TEXTS
            or rule_id in PARTNER_SHARED_TEXTS
            or rule_id == PARTNER_REFUSAL
        ):
            return "admin" in self.areas or (
                rule_id not in PARTNER_OWNER_TEXTS and self._holds(rule_id, self.areas_by_prefix)
            )
        if rule_id == texts_es.PENDING_LIST:
            return all(self._holds(button_id, self.areas_by_button) for button_id in button_ids)
        return self._holds(rule_id, self.areas_by_prefix)

    def _holds(self, ident: str, needed: Mapping[str, str]) -> bool:
        return all(area in self.areas for prefix, area in needed.items() if ident.startswith(prefix))


async def reader(
    conn: AsyncConnection[Any], profile_id: str, role: SenderRole, modules: Iterable[Module]
) -> Reader:
    """Read ``profile_id``'s areas on the database clock; someone deactivated holds none (R-K19).

    ``modules`` are the enabled ones, so a module with no line above is checked too. Does not commit.
    """
    active = not await store.person_left(conn, profile_id)
    if not active:
        areas: frozenset[str] = frozenset()
    else:
        granted = await store.granted_areas(conn, profile_id, await store.db_now(conn))
        areas = areas_for(role, granted)
    modules = tuple(modules)
    business = [m for m in modules if m.area in BUSINESS_AREAS]
    return Reader(
        role,
        areas,
        active,
        {**_AREAS_BY_PREFIX, **{m.catalog.prefix: m.area for m in business}},
        {**_AREAS_BY_BUTTON, **{m.button_prefix: m.area for m in business}},
        {text_id: m.guest.area for m in modules if m.guest for text_id in m.guest.text_ids},
    )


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
