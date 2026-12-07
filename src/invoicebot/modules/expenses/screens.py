"""What every expense screen shares: the seams it is given and the tables that name it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.files import FileReader, Media, SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import MailSearch
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.sunat.port import SunatPort

PREFIX = "gas_"


@dataclass(frozen=True)
class Seams:
    """The ports and settings the screens need beyond the kernel; without a reader every field is asked."""

    folders: Folders
    sheets: SheetValues
    live: LiveSection[ExpenseSettings]
    data_dir: Path
    media: Media
    reader: FileReader | None
    sunat: SunatPort
    slots: SlowSlots
    lock: asyncio.Lock
    search_lock: asyncio.Lock
    mail: MailSearch | None = None

    @property
    def settings(self) -> ExpenseSettings:
        """The settings as they are now (admin spec R-A18)."""
        return self.live.current

    def env(self, timezone: str) -> ExpensesEnv:
        """Return what the Drive and sheet functions take, in the owner's time zone."""
        return ExpensesEnv(
            self.folders,
            self.sheets,
            self.settings,
            self.data_dir,
            ZoneInfo(timezone),
            self.lock,
            self.search_lock,
            self.reader,
            self.mail,
        )


type ScreenFn = Callable[[ModuleContext, Seams, InboundMessage, str], Awaitable[None]]

#: What answers a press of ``gas_<name>``, and what is sent at the focus step ``<name>``.
SCREENS: dict[str, ScreenFn] = {}
STEPS: dict[str, ScreenFn] = {}


def screen(name: str) -> Callable[[ScreenFn], ScreenFn]:
    """Register the function that answers a press of ``gas_<name>``."""

    def register(function: ScreenFn) -> ScreenFn:
        SCREENS[name] = function
        return function

    return register


def step(name: str) -> Callable[[ScreenFn], ScreenFn]:
    """Register the function that answers a text or a file sent at the focus step ``name``."""

    def register(function: ScreenFn) -> ScreenFn:
        STEPS[name] = function
        return function

    return register


def button(name: str, title: str) -> Button:
    """Return the button that opens the screen ``name``."""
    return Button(id=f"{PREFIX}{name}", title=title)


def choice(name: str, value: object, token: int, title: str, description: str | None = None) -> Button:
    """Return a choice button of ``name`` tied to the question whose ``token`` it carries (R-C22)."""
    return Button(id=f"{PREFIX}{name}_{value}_{token}", title=title, description=description)


def chosen(arg: str, token: object) -> str | None:
    """Return the value of a pressed choice, or None when it belongs to another question."""
    value, _, pressed = arg.rpartition("_")
    return value if value and pressed == str(token) else None
