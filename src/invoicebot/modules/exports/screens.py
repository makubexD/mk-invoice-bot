"""What the exports screens share: how a button finds its screen."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import ids

type Screen = Callable[[ModuleContext, InboundMessage, str], Awaitable[None]]

#: Button screens by the word after ``emb_``.
SCREENS: dict[str, Screen] = {}


def screen(name: str) -> Callable[[Screen], Screen]:
    """Register the screen the button ``emb_<name>[_<arg>]`` opens."""

    def register(function: Screen) -> Screen:
        SCREENS[name] = function
        return function

    return register


def button(name: str, title: str, arg: object) -> Button:
    """An ``emb_`` button; ``arg`` reaches the screen as text."""
    return Button(id=f"{ids.PREFIX}{name}_{arg}", title=title)
