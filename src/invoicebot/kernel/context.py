"""The kernel's ``ModuleContext``: what one claimed message lets a module do (R-K8, R-K10, R-K13)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, ChannelName, SenderRole
from invoicebot.kernel import store
from invoicebot.kernel.registry import AREA_TITLES, Focus, Module
from invoicebot.pipeline.outgoing import Addressee, queue_message


@dataclass(eq=False)
class KernelContext:
    """The context for one claimed message; every write lands in the caller's transaction.

    ``focus`` follows the handler's ``set_focus`` and ``close_focus`` calls, so the
    kernel can stamp the focus the handler leaves behind.
    """

    conn: AsyncConnection[Any]
    person: str
    role: SenderRole
    areas: frozenset[str]
    now: datetime
    focus: Focus | None
    module: Module
    channel: ChannelName
    texts: Mapping[str, str]

    async def reply(self, text_id: str, *, buttons: tuple[Button, ...] = (), **values: object) -> None:
        """Queue the catalog text under the module's area heading, with ``rule_id=text_id`` (R-K10)."""
        heading = AREA_TITLES[self.module.area]
        text = f"{heading}\n{self.texts[text_id].format(**values)}"
        to = Addressee(self.channel, self.person)
        await queue_message(self.conn, to, text, rule_id=text_id, buttons=buttons)

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        """Open or move the person's focus to ``step`` of this module (R-K8)."""
        await store.set_focus(self.conn, self.person, self.module.name, step, state, self.now)
        self.focus = Focus(module=self.module.name, step=step, state=state, last_activity_at=self.now)

    async def close_focus(self) -> None:
        """End the person's focus (R-K8)."""
        await store.close_focus(self.conn, self.person)
        self.focus = None

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        """Write one audit row for a change this person made through this module (R-K13)."""
        entry = store.AuditEntry(self.person, self.module.name, action, subject, detail)
        await store.audit(self.conn, self.now, entry)
