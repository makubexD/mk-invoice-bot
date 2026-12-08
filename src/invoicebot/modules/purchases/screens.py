"""What the purchases screens share: their table, their buttons and the seams they are handed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button, InboundMessage
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids
from invoicebot.modules.purchases.settings import PurchasesSettings


@dataclass(frozen=True)
class Seams:
    """What the screens need beyond the kernel's context."""

    settings: LiveSection[PurchasesSettings]
    folders: Folders
    operations_folder_id: str
    matching: catalog_api.Matching


type Screen = Callable[[ModuleContext, Seams, InboundMessage, str], Awaitable[None]]

#: Button screens by the word after ``com_``.
SCREENS: dict[str, Screen] = {}
#: Typed-answer screens by focus step.
STEPS: dict[str, Screen] = {}


def screen(name: str) -> Callable[[Screen], Screen]:
    """Register the screen the button ``com_<name>[_<arg>]`` opens."""

    def register(function: Screen) -> Screen:
        SCREENS[name] = function
        return function

    return register


def step(name: str) -> Callable[[Screen], Screen]:
    """Register the screen that takes what a person types at the focus step ``name``."""

    def register(function: Screen) -> Screen:
        STEPS[name] = function
        return function

    return register


def button(name: str, title: str, arg: object = "", description: str | None = None) -> Button:
    """A ``com_`` button; ``arg`` reaches the screen as text, and a long description is cut."""
    suffix = f"_{arg}" if arg != "" else ""
    return Button(
        id=f"{ids.PREFIX}{name}{suffix}",
        title=title,
        description=description and description[:BUTTON_DESCRIPTION_MAX],
    )
