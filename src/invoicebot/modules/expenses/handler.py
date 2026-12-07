"""The expenses module's entry point: which screen answers a message, and the home (R-G1, R-G3)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.modules.expenses import after, queries, rights
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.expenses.texts_es import PIECES

PREFIX = "gas_"
COMMAND = "gastos"
HOME = "home"
#: ``<book row id>_<sheet row>``, bounded: the id of a button comes from the channel.
_ROW_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,7})")


@dataclass(frozen=True)
class ExpensesHandler:
    """The expenses module's handler, holding what its screens need beyond the kernel."""

    folders: Folders
    sheets: SheetValues
    settings: ExpenseSettings
    data_dir: Path

    def env(self, timezone: str) -> ExpensesEnv:
        """Return what the Drive and sheet functions take, in the owner's time zone."""
        return ExpensesEnv(self.folders, self.sheets, self.settings, self.data_dir, ZoneInfo(timezone))

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or give the typed text to the focus step; else open the home."""
        if msg.button_id is not None:
            name, _, arg = msg.button_id.removeprefix(PREFIX).partition("_")
            function = SCREENS.get(name)
        else:
            arg = (msg.text or "").strip()
            # The Menú command, with or without its slash, opens the home whatever is being asked.
            asked = arg.startswith("/") or arg.lower() == COMMAND
            function = None if asked or ctx.focus is None else STEPS.get(ctx.focus.step)
        if function is None:
            function, arg = SCREENS[HOME], ""
        await function(ctx, self, msg, arg)


type ScreenFn = Callable[[ModuleContext, ExpensesHandler, InboundMessage, str], Awaitable[None]]

#: What answers a press of ``gas_<name>``, and text typed at the focus step ``<name>``.
SCREENS: dict[str, ScreenFn] = {}
STEPS: dict[str, ScreenFn] = {}


def screen(name: str) -> Callable[[ScreenFn], ScreenFn]:
    """Register the function that answers a press of ``gas_<name>``."""

    def register(function: ScreenFn) -> ScreenFn:
        SCREENS[name] = function
        return function

    return register


def _button(name: str, title: str) -> Button:
    return Button(id=f"{PREFIX}{name}", title=title)


@screen(HOME)
async def _home(ctx: ModuleContext, _handler: ExpensesHandler, _msg: InboundMessage, _arg: str) -> None:
    """GA-001 with the count of what the person still has to complete (R-G1, R-G3)."""
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    count = await queries.count_pending(ctx.conn, scope)
    await ctx.set_focus(HOME, {})
    await ctx.reply(
        "GA-001",
        buttons=(
            _button("new", PIECES["new_expense"]),
            _button("pending", PIECES["pending"].format(n=count)),
            _button("search", PIECES["search"]),
            _button("exit", PIECES["exit"]),
        ),
    )


@screen("exit")
async def _exit(ctx: ModuleContext, _handler: ExpensesHandler, _msg: InboundMessage, _arg: str) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES[rights.AREA])


@screen("row")
async def _row(ctx: ModuleContext, handler: ExpensesHandler, _msg: InboundMessage, arg: str) -> None:
    """GA-022's answer, from the person asked or the admin; it needs no focus (D12, R-G20)."""
    found = _ROW_ARG.fullmatch(arg)
    if found is None:
        return
    book_row, sheet_row = int(found[1]), int(found[2])
    asked = ctx.person if await after.was_asked(ctx.conn, book_row, ctx.person) else None
    if not rights.allowed(ctx.areas, "change", person=ctx.person, created_by=asked):
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    env = handler.env(ctx.timezone)
    ctx.after_commit(after.pick_row(env, book_row, sheet_row, person=ctx.person))
