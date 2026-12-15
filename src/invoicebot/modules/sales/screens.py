"""What the sales screens share: their table, their buttons and the seams they are handed."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from invoicebot.channels.base import Button
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.access import Roles
from invoicebot.kernel.files import Media, SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.report_format import date_format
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
        seams.matching,
        date_format(task.settings),
    )


type Screen = kernel_screens.Screen[Seams]

TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(ids.PREFIX)
#: Button screens by the word after the prefix, and typed-answer screens by focus step.
SCREENS, STEPS = TABLE.screens, TABLE.steps
screen, step, button = TABLE.screen, TABLE.step, TABLE.button


def buy_buttons(ctx: ModuleContext, quote_id: int) -> tuple[Button, ...]:
    """ "Pedir a proveedor", for a ``compras`` holder while purchases is on (R-Q25, R-Q29, R-Q52)."""
    if "compras" not in ctx.areas or not ctx.module_on("purchases"):
        return ()
    return (button("buy", ctx.texts["VE-112"], quote_id),)
