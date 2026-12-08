"""What the sales screens share: their table, their buttons and the seams they are handed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button, InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.files import Media, SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.kernel.wiring import MailSenderSlot
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, ids
from invoicebot.modules.sales.settings import SalesSettings
from invoicebot.sunat.port import SunatPort


@dataclass(frozen=True)
class Seams:
    """What the screens need beyond the kernel's context."""

    settings: LiveSection[SalesSettings]
    folders: Folders
    sheets: SheetValues
    sunat: SunatPort
    operations_folder_id: str
    matching: catalog_api.Matching
    media: Media
    data_dir: Path
    slots: SlowSlots
    roles: Roles
    mail: CompanyMail
    mail_sender: MailSenderSlot
    #: The company mailbox's address, for the links into Gmail.
    account: str
    turns: drive.Turns = field(default_factory=drive.Turns)
    #: One Gmail job per quotation at a time.
    mail_turns: drive.Turns = field(default_factory=drive.Turns)


def files_of(task: TaskContext, seams: Seams) -> drive.Files:
    """What a file job run after the commit works with."""
    return drive.Files(
        task.transaction,
        seams.folders,
        seams.sheets,
        seams.settings.current,
        seams.operations_folder_id,
        task.timezone,
        seams.turns,
    )


type Screen = Callable[[ModuleContext, Seams, InboundMessage, str], Awaitable[None]]

#: Button screens by the word after ``ven_``.
SCREENS: dict[str, Screen] = {}
#: Typed-answer screens by focus step.
STEPS: dict[str, Screen] = {}


def screen(name: str) -> Callable[[Screen], Screen]:
    """Register the screen the button ``ven_<name>[_<arg>]`` opens."""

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
    """A ``ven_`` button; ``arg`` reaches the screen as text, and a long description is cut."""
    suffix = f"_{arg}" if arg != "" else ""
    return Button(
        id=f"{ids.PREFIX}{name}{suffix}",
        title=title,
        description=description and description[:BUTTON_DESCRIPTION_MAX],
    )


def buy_buttons(ctx: ModuleContext, quote_id: int) -> tuple[Button, ...]:
    """ "Pedir a proveedor", for a ``compras`` holder while purchases is on (R-Q25, R-Q29, R-Q52)."""
    if "compras" not in ctx.areas or not ctx.module_on("purchases"):
        return ()
    return (button("buy", ctx.texts["VE-112"], quote_id),)
