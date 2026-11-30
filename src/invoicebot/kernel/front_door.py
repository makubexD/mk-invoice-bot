"""The claim decision: whether a module takes an inbound message or capture keeps it (R-K6, R-K8)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import Focus, Module, Registry, command_word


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
