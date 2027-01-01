"""What every expense screen shares: the seams it is given and the tables that name it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.files import FileReader, Media, SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import CompanyMail, MailSearch
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.kernel.wiring import InvoiceRegistrar
from invoicebot.modules.expenses.mail_door import MailDoor
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.expenses.texts_es import PIECES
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
    #: The containers a gasto may belong to, as (id, number), newest first (R-W6).
    containers: Callable[[AsyncConnection[Any]], Awaitable[Sequence[tuple[int, str]]]] | None = None
    #: The ids of the gastos Compras opened, which belong to no container (R-W8).
    goods: Callable[[AsyncConnection[Any]], Awaitable[Collection[int]]] | None = None
    #: Capture's door for an invoice found in the mail (R-W19).
    registrar: InvoiceRegistrar | None = None
    #: The company's own RUC (D242).
    company_ruc: str = ""
    #: The company's own mailbox, for the payment proof the owner mailed back (R-G79).
    company_mail: CompanyMail | None = None
    #: The company-mail list, for a receipt taken from a listed mail (R-G80).
    mail_door: MailDoor | None = None
    #: The company mailbox's own address, lower case: only a mail sent to it registers by itself (R-G81).
    company_address: str = ""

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
            self.company_ruc,
            self.company_mail,
        )


type ScreenFn = kernel_screens.Screen[Seams]

TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(PREFIX)
#: What answers a press of ``gas_<name>``, and what is sent at the focus step ``<name>``.
SCREENS, STEPS = TABLE.screens, TABLE.steps
screen, step, button = TABLE.screen, TABLE.step, TABLE.button


def choice(name: str, value: object, token: int, title: str, description: str | None = None) -> Button:
    """Return a choice button of ``name`` tied to the question whose ``token`` it carries (R-C22)."""
    return Button(id=f"{PREFIX}{name}_{value}_{token}", title=title, description=description)


def chosen(arg: str, token: object) -> str | None:
    """Return the value of a pressed choice, or None when it belongs to another question."""
    value, _, pressed = arg.rpartition("_")
    return value if value and pressed == str(token) else None


async def ask_at(ctx: ModuleContext, step_name: str, state: Mapping[str, Any]) -> None:
    """Open ``step_name`` with ``state``, keeping the flow's trail (R-K46)."""
    current = None
    if ctx.focus is not None and ctx.focus.module == ctx.module.name:
        current = (ctx.focus.step, ctx.focus.state)
    await ctx.set_focus(step_name, kernel_screens.with_trail(current, step_name, state))


def later_button(texts: Mapping[str, str]) -> Button:
    """The "Después" button that leaves a question open for later (R-K46)."""
    return button("later", texts[PIECES["later"]])


def back_row(ctx: ModuleContext) -> Button:
    """The "Volver" row of the question just opened at ``ctx.focus`` (R-K46)."""
    focus = ctx.focus
    if focus is None:
        raise RuntimeError("back_row needs the focus ask_at just opened")
    trail = focus.state.get("trail", [])
    return choice("back", f"{len(trail)}.{focus.step}", focus.state["ask"], ctx.texts[PIECES["back"]])
