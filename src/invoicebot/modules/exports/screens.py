"""What the exports screens share: their seams, and how a button finds its screen."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.files import FileReader, Media, SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.exports import ids, records
from invoicebot.modules.exports.settings import ExportsSettings


@dataclass(frozen=True, slots=True)
class Seams:
    """What the screens need from outside a message."""

    roles: Roles
    settings: LiveSection[ExportsSettings]
    folders: Folders
    operations_folder_id: str
    media: Media
    slots: SlowSlots
    reader: FileReader | None


type Screen = Callable[[ModuleContext, Seams, InboundMessage, str], Awaitable[None]]

#: Button screens by the word after ``emb_``.
SCREENS: dict[str, Screen] = {}


#: What takes a typed answer, by the focus step that asked for it.
STEPS: dict[str, Screen] = {}


#: What takes the text read from a filed document, by its kind, and answers in place of the file list.
type Filed = Callable[[ModuleContext, Seams, records.Operation, str], Awaitable[None]]
FILED: dict[str, Filed] = {}


def _register(table: dict[str, Screen], name: str, function: Screen) -> None:
    if name in table:
        raise ValueError(f"two screens named {name!r}")  # the second would silently take the buttons
    table[name] = function


def step(name: str) -> Callable[[Screen], Screen]:
    """Register the screen that takes what a person types at the focus step ``name``."""

    def register(function: Screen) -> Screen:
        _register(STEPS, name, function)
        return function

    return register


def screen(name: str) -> Callable[[Screen], Screen]:
    """Register the screen the button ``emb_<name>[_<arg>]`` opens."""

    def register(function: Screen) -> Screen:
        _register(SCREENS, name, function)
        return function

    return register


def button(name: str, title: str, arg: object) -> Button:
    """An ``emb_`` button; ``arg`` reaches the screen as text."""
    return Button(id=f"{ids.PREFIX}{name}_{arg}", title=title)
