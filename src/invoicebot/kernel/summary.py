"""The daily summary and its "Ver pendientes" list, built from the modules' summary sources (R-Q5, R-Q7)."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage, SenderRole
from invoicebot.kernel import store, texts_es
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.capture_lookup import delivered_count
from invoicebot.kernel.context import KernelServices, fit, fit_buttons
from invoicebot.kernel.daily import DailySettings, holders_of, repeat
from invoicebot.kernel.notices import notice_settings
from invoicebot.kernel.registry import (
    AREA_TITLES,
    NOTICE_AREAS,
    Registry,
    SummaryScope,
    SummarySource,
    TaskDegraded,
)
from invoicebot.kernel.texts import LiveTexts
from invoicebot.logging import error_where
from invoicebot.ops.daily import StuckHook
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.db import Pool

#: The id of "Ver pendientes"; the front door answers it, no module owns it.
PENDING_PRESS = "k_pend"
#: The id of "Volver" on the pending list; the front door answers it, no module owns it (R-K46).
BACK_PRESS = "k_back"
#: The first line of the list, as an area's title is for a module (R-K10).
_HEADING = "Resumen"
#: R-Q19: no list shows more records than this.
_MAX_ROWS = 9
_EVERY = timedelta(minutes=1)
_WEEKDAYS = tuple(texts_es.WEEKDAYS)
#: The areas a summary speaks of: those with notices, then the admin's own (R-I13).
_AREAS = (*NOTICE_AREAS, "admin")
_ADMIN_ROLES = ("owner", "admin")
#: What the button names for an owner's or admin's summary: its lines count everyone's records.
_ADMIN_MARK = "admin"

logger = logging.getLogger(__name__)


def is_pending_press(button_id: str) -> bool:
    """Whether the id is "Ver pendientes", with or without what its summary speaks of."""
    return button_id.partition(":")[0] == PENDING_PRESS


def is_back_press(button_id: str) -> bool:
    """Whether the id is the pending list's "Volver" (R-K46)."""
    return button_id == BACK_PRESS


def may_still_read(button_ids: Sequence[str], role: SenderRole, areas: frozenset[str]) -> bool:
    """Whether a held summary speaks only of what its reader still holds (R-Q8, E-D276).

    ``button_ids`` are the summary's own; one that names nothing cannot be checked, so it is refused.
    """
    named = {name for each in button_ids for name in each.partition(":")[2].split(",") if name}
    holds = set(areas) - {_ADMIN_MARK}
    if role in _ADMIN_ROLES:
        holds.add(_ADMIN_MARK)
    return bool(named) and named <= holds


def _sources(registry: Registry, areas: frozenset[str]) -> Iterator[tuple[str, SummarySource]]:
    """The summary sources of the modules in ``areas``, each with its area, in the summary's order."""
    for area in _AREAS:
        for module in registry.modules:
            read_under = module.summary_area or module.area
            if read_under == area and area in areas and module.summary is not None:
                yield area, module.summary


def _sentence(part: str) -> str:
    """A summary part as a closed sentence, so the parts of one area never run together."""
    part = part.rstrip()
    return part if part.endswith((".", "!", "?", "…")) else f"{part}."


async def _area_lines(
    conn: AsyncConnection[Any],
    registry: Registry,
    texts: Mapping[str, str],
    scope: SummaryScope,
    areas: frozenset[str],
) -> dict[str, str]:
    """One K-013 line per area that has something to say, by area."""
    parts: dict[str, list[str]] = {}
    for area, source in _sources(registry, areas):
        for line in await source.lines(conn, scope):
            parts.setdefault(area, []).append(_sentence(texts[line.text_id].format(**line.values)))
    return {
        area: texts[texts_es.SUMMARY_AREA_LINE].format(area=AREA_TITLES[area], parts=" ".join(said))
        for area, said in parts.items()
    }


async def compose_summary(
    conn: AsyncConnection[Any],
    registry: Registry,
    scope: SummaryScope,
    areas: frozenset[str],
    day: date,
) -> tuple[str, tuple[Button, ...]] | None:
    """Build the day's K-012 text and its "Ver pendientes" button; None when no line (R-Q5, R-Q7).

    The scope carries the texts, the time zone and whether the person is an admin.
    """
    texts, admin = scope.texts, scope.everyone
    said = await _area_lines(conn, registry, texts, scope, areas)
    named = [*said, _ADMIN_MARK] if admin else list(said)
    lines = list(said.values())
    if admin:
        saved = await delivered_count(conn, day - timedelta(days=1), scope.timezone)
        if saved:
            lines.append(texts[texts_es.SUMMARY_INVOICES].format(n=saved))
    if not lines:
        return None
    text = texts[texts_es.SUMMARY_TEXT].format(
        weekday=texts[_WEEKDAYS[day.weekday()]],
        date=f"{day:%d/%m}",
        lines="\n".join(lines),
    )
    press = f"{PENDING_PRESS}:{','.join(named)}"  # a held copy is checked by these names
    buttons = fit_buttons((Button(id=press, title=texts[texts_es.BUTTON_PENDING]),))
    return fit(text, buttons), buttons


@dataclass(frozen=True)
class Summary:
    """The kernel's summary: a tick for the daily message and the answer to its button."""

    registry: Registry
    pool: Pool
    texts: LiveTexts
    services: KernelServices
    settings: DailySettings
    on_stuck: StuckHook | None = None

    async def run(self) -> None:
        """Tick until cancelled."""
        await repeat("kernel_summary", _EVERY, self.tick, self.on_stuck)

    async def tick(self) -> None:
        """After ``notices.summary_at``, send today's summary to whoever has not been decided yet.

        The hour is read each time, so a change applies without a restart. Only today is considered.
        """
        local = self.settings.clock().astimezone(ZoneInfo(self.services.timezone))
        if local.time() < notice_settings(self.services.settings).summary_at:
            return
        failed = await self._bring_up_to_date(local)
        for person, areas in (await self._holders()).items():
            try:
                await self._decide(person, areas, local.date())
            # The job runner's boundary: one person's failure must not leave the rest without theirs.
            except Exception as err:
                failed += 1
                logger.error(
                    "daily summary failed: %s at %s",
                    type(err).__name__,
                    error_where(err),
                    extra={"profile_id": person},
                )
        if failed:
            raise TaskDegraded(f"{failed} summary step(s) failed")

    async def _bring_up_to_date(self, local: datetime) -> int:
        """Run each module's step before the summary; return how many failed."""
        failed = 0
        for module in self.registry.modules:
            if module.before_summary is None:
                continue
            try:
                async with self.pool.connection() as conn, conn.transaction():
                    await module.before_summary(conn, local)
            # The job runner's boundary: a module's failure must not leave everyone without a summary.
            except Exception as err:
                failed += 1
                logger.error(
                    "before the summary, %s failed: %s at %s",
                    module.name,
                    type(err).__name__,
                    error_where(err),
                )
        return failed

    async def _holders(self) -> dict[str, frozenset[str]]:
        """Each person who holds an area of the summary, with those areas."""
        roles = Roles(self.settings.owner, self.settings.admins)
        held: dict[str, set[str]] = {}
        async with self.pool.connection() as conn:
            for area in _AREAS:
                for person in await holders_of(conn, roles, area):
                    held.setdefault(person, set()).add(area)
        return {person: frozenset(areas) for person, areas in held.items()}

    async def _decide(self, person: str, areas: frozenset[str], day: date) -> None:
        """Decide the person's day once: mark it, and queue the message when there is a line (R-Q7)."""
        admin = Roles(self.settings.owner, self.settings.admins).of(person) in _ADMIN_ROLES
        scope = SummaryScope(person, admin, self.services.settings, self.texts, self.services.timezone)
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "INSERT INTO k_notice_sent (profile_id, day) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (person, day),
            )
            if cur.rowcount == 0:
                return
            composed = await compose_summary(conn, self.registry, scope, areas, day)
            if composed is None:
                return
            body, buttons = composed
            to = Addressee(self.services.recipient_channel(person), person)
            await queue_message(conn, to, body, rule_id=texts_es.SUMMARY_TEXT, buttons=buttons)


async def answer_pending(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    registry: Registry,
    texts: Mapping[str, str],
    services: KernelServices,
) -> None:
    """Queue the open items as they are now, each row opening its record, or K-016 (R-Q5)."""
    granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
    areas = areas_for(msg.sender_role, granted)
    admin = msg.sender_role in _ADMIN_ROLES
    scope = SummaryScope(msg.profile_id, admin, services.settings, texts, services.timezone)
    rows: list[Button] = []
    for _, source in _sources(registry, areas):
        items = await source.pending(conn, scope)
        rows.extend(Button(id=item.button_id, title=item.title) for item in items)
    text_id = texts_es.PENDING_LIST if rows else texts_es.NOTHING_PENDING
    buttons = fit_buttons((*rows[:_MAX_ROWS], Button(id=BACK_PRESS, title=texts[texts_es.BUTTON_BACK])))
    body = fit(f"{_HEADING}\n{texts[text_id]}", buttons)
    to = Addressee(msg.channel, msg.profile_id)
    await queue_message(conn, to, body, rule_id=text_id, buttons=buttons)


async def answer_summary(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    registry: Registry,
    texts: Mapping[str, str],
    services: KernelServices,
) -> None:
    """Queue today's summary again on "Volver", or K-016 when nothing is open (R-K46)."""
    granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
    areas = areas_for(msg.sender_role, granted)
    admin = msg.sender_role in _ADMIN_ROLES
    scope = SummaryScope(msg.profile_id, admin, services.settings, texts, services.timezone)
    day = msg.received_at.astimezone(ZoneInfo(services.timezone)).date()
    composed = await compose_summary(conn, registry, scope, areas, day)
    to = Addressee(msg.channel, msg.profile_id)
    if composed is None:
        buttons: tuple[Button, ...] = ()
        body = fit(f"{_HEADING}\n{texts[texts_es.NOTHING_PENDING]}", buttons)
        rule_id = texts_es.NOTHING_PENDING
    else:
        body, buttons = composed
        rule_id = texts_es.SUMMARY_TEXT
    await queue_message(conn, to, body, rule_id=rule_id, buttons=buttons)
