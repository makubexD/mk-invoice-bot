"""The front door: whether a module takes an inbound message, and running it when one does.

``decide`` is the pure claim decision (R-K6, R-K8); ``FrontDoor`` runs a claimed message
with capture's per-message guarantees (R-K7, R-K12, R-K14).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.context import KernelContext
from invoicebot.kernel.registry import AREA_TITLES, Focus, Module, Registry, command_word
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound

logger = logging.getLogger(__name__)

#: The per-sender lock capture takes too, so a module and capture never interleave (R-K7).
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(%s))"

#: The step a focus starts at when another module's command takes it over (R-K8).
FOCUS_START = "start"

_NO_ACCESS = "K-002"
_MODULE_FAILED = "K-001"


@dataclass(frozen=True)
class Pass:
    """Capture handles the message; the focus, if any, stays open."""


@dataclass(frozen=True)
class PassAndCloseFocus:
    """Capture handles the message and the person's focus ends."""


@dataclass(frozen=True)
class Claim:
    """A module takes the message, for the given reason."""

    module: Module
    reason: Literal["command", "button", "focus"]


type Decision = Pass | PassAndCloseFocus | Claim


def _focus_decision(msg: InboundMessage, registry: Registry, focus: Focus, timeout: timedelta) -> Decision:
    if msg.received_at - focus.last_activity_at > timeout:
        return Pass()
    stale = focus.module not in {module.name for module in registry.modules}
    if msg.attachments or stale:
        return PassAndCloseFocus()
    return Claim(registry.by_name(focus.module), "focus")


def decide(
    msg: InboundMessage,
    registry: Registry,
    focus: Focus | None,
    timeout: timedelta,
    bot_commands: frozenset[str],
) -> Decision:
    """Decide who handles ``msg``; "now" is ``msg.received_at``.

    Order: a button press, a module command, a bot command, then an open and fresh focus (R-K6, R-K8).
    """
    if msg.button_id is not None:
        module = registry.by_button(msg.button_id)
        return Pass() if module is None else Claim(module, "button")
    module = registry.by_command(msg.text)
    if module is not None:
        return Claim(module, "command")
    if command_word(msg.text) in bot_commands:
        return Pass() if focus is None else PassAndCloseFocus()
    if focus is None:
        return Pass()
    return _focus_decision(msg, registry, focus, timeout)


@dataclass(frozen=True)
class FrontDoor:
    """Claims module messages before capture sees them (E-D001).

    ``texts`` is the merged catalog (``merge(registry.catalogs())``).
    """

    registry: Registry
    focus_timeout: timedelta
    texts: Mapping[str, str]

    async def __call__(self, conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
        """Run ``msg`` through a module and return True, or return False with the connection idle."""
        async with conn.transaction():
            focus = await store.get_focus(conn, msg.profile_id)
        decision = decide(msg, self.registry, focus, self.focus_timeout, self.registry.bot_commands)
        if isinstance(decision, Pass):
            return False
        if isinstance(decision, PassAndCloseFocus):
            async with conn.transaction():
                await store.close_focus(conn, msg.profile_id)
            return False
        async with conn.transaction():
            await self._run(conn, msg, decision)
        return True

    async def _run(self, conn: AsyncConnection[Any], msg: InboundMessage, claim: Claim) -> None:
        """Lock, deduplicate, refresh the window, check the area, then run the handler (R-K7, R-K12)."""
        await conn.execute(_LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        if not await store_inbound(conn, msg):
            return
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        ctx = await self._context(conn, msg, claim.module)
        if claim.module.area not in ctx.areas:
            await ctx.reply(_NO_ACCESS, area=AREA_TITLES[claim.module.area])
            return
        if claim.reason == "command" and ctx.focus is not None and ctx.focus.module != claim.module.name:
            await ctx.set_focus(FOCUS_START, {})
        if await _handle_safely(ctx, msg) and ctx.focus is not None:
            await ctx.set_focus(ctx.focus.step, ctx.focus.state)

    async def _context(
        self, conn: AsyncConnection[Any], msg: InboundMessage, module: Module
    ) -> KernelContext:
        """Build the context under the lock, so the focus and grants are current."""
        granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
        return KernelContext(
            conn=conn,
            person=msg.profile_id,
            role=msg.sender_role,
            areas=areas_for(msg.sender_role, granted),
            now=msg.received_at,
            focus=await store.get_focus(conn, msg.profile_id),
            module=module,
            channel=msg.channel,
            texts=self.texts,
        )


async def _handle_safely(ctx: KernelContext, msg: InboundMessage) -> bool:
    """Run the handler in a savepoint; on an error roll it back and send ``K-001`` (R-K14)."""
    step = ctx.focus.step if ctx.focus is not None else None
    try:
        async with ctx.conn.transaction():
            await ctx.module.handle(ctx, msg)
    except Exception:  # R-K14: any module failure is contained here, logged and answered
        logger.exception(
            "ERP module %s failed at step %s",
            ctx.module.name,
            step,
            extra={"erp_module": ctx.module.name, "step": step},
        )
        await ctx.reply(_MODULE_FAILED)
        return False
    return True
