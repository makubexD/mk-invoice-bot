"""``/impuestos``: the tax home, the other months and one month's card (R-TX3, R-TX4)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.files import FileReader, Media
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import Folders
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import ids, records, state, texts_es
from invoicebot.modules.tax.settings import TaxSettings

_MONTH_ARG = re.compile(r"([0-9]{4})([0-9]{2})")
#: How many months "Otro mes" offers at a time: with "Más" and "Volver" they fill the list's 10 rows.
_PAGE = 8
#: The states of a refund that is still in progress (R-TX3).
_OPEN_REFUNDS = frozenset({"filed", "approved"})


class Searcher(Protocol):
    """The mailbox search of R-TX18; ``search.MailSearcher`` implements it."""

    @property
    def ready(self) -> bool:
        """Whether a sender is set, so a search can find anything."""
        ...

    async def run(self, task: TaskContext, target: tuple[int, int] | None) -> None:
        """Queue the tax mails of the last 90 days, those of ``target`` only when given."""
        ...

    async def file_now(self, task: TaskContext) -> None:
        """File the queued mails at once; a failure is left to the periodic pass."""
        ...


@dataclass(frozen=True)
class Seams:
    """What the tax screens need beyond the kernel: its live settings, Drive and the media seam."""

    live: LiveSection[TaxSettings]
    folders: Folders
    media: Media
    #: The expenses module's seams, for the bank line a proposal answers (R-TX16).
    expenses: SeamSlot = field(default_factory=SeamSlot)
    #: The mailbox search, None while the module has no company mailbox (R-TX18).
    search: Searcher | None = None
    #: Reads a refund resolution's photo or PDF text, None when the deployment has no reader (R-TX22).
    reader: FileReader | None = None

    @property
    def settings(self) -> TaxSettings:
        """The settings as they are now (R-TX11)."""
        return self.live.current


#: The ``imp_`` screens; none needs more than the context and its seams.
TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(ids.PREFIX)
screen, step, button = TABLE.screen, TABLE.step, TABLE.button


_MONTHS_IN_YEAR = 12


def month_key(year: int, month: int) -> str:
    """The ``YYYYMM`` argument that names a month in a button."""
    return f"{year:04d}{month:02d}"


def month_label(month: int) -> str:
    """A month's capitalised Spanish name, as the home and its buttons show it."""
    return bank_api.month_name(month).capitalize()


def amount_text(amount: Decimal) -> str:
    """An amount with its cents and no currency mark, for a text that already says ``S/``."""
    return f"{amount:,.2f}"


def typed_soles(text: str) -> Decimal | None:
    """The soles amount typed, or None when it is not one: over zero, at most two decimals (R-TX2)."""
    found = expenses_api.typed_amount(text)
    if found is None or found[1] == "USD":
        return None
    return found[0]


def typed_amount(ctx: ModuleContext, amount: Decimal | None) -> str:
    """The typed guide amount, or IM-517 while the guide has none."""
    return ctx.texts[texts_es.AMOUNT_MISSING] if amount is None else amount_text(amount)


def parse_month(arg: str) -> tuple[int, int] | None:
    """The ``(year, month)`` of a ``YYYYMM`` argument; None when it is not one."""
    found = _MONTH_ARG.fullmatch(arg)
    if found is None:
        return None
    year, month = int(found[1]), int(found[2])
    return (year, month) if 1 <= month <= 12 else None


def closed(seams: Seams, today: date) -> list[tuple[int, int]]:
    """The closed months, newest first (R-TX3)."""
    return state.closed_months(today, seams.settings.first)


def allowed_month(ctx: ModuleContext, seams: Seams, arg: str) -> tuple[int, int] | None:
    """The month a button names, when it is a closed month from the first one on; else None."""
    found = parse_month(arg)
    if found is None or found not in closed(seams, kernel_screens.today(ctx)):
        return None
    return found


def _month_button(year: int, month: int, with_year: bool = False) -> Button:
    label = f"{month_label(month)} {year}" if with_year else month_label(month)
    return button("month", label, month_key(year, month))


def _offset(arg: str) -> int:
    return int(arg) if arg.isascii() and arg.isdigit() and len(arg) <= 4 else 0


async def _present_ids(ctx: ModuleContext, months: Sequence[records.Month]) -> set[int]:
    """The ids of the linked book rows that are still present (E-D771)."""
    row_ids = {row for one in months for row in one.row_ids}
    if not row_ids:
        return set()
    return {move.id for move in await expenses_api.present_moves(ctx.conn, row_ids)}


def _home_buttons(ctx: ModuleContext, seams: Seams, today: date) -> tuple[Button, ...]:
    buttons = [_month_button(year, month) for year, month in closed(seams, today)[:2]]
    buttons.append(button("other", ctx.texts[texts_es.OTHER_MONTH], 0))
    buttons.append(button("refunds", ctx.texts[texts_es.REFUNDS], 0))
    return tuple(buttons)


@screen(kernel_screens.HOME)
async def _home(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """This year's months with data, newest first, and the refunds still in progress (R-TX3)."""
    await ctx.close_focus()
    today = kernel_screens.today(ctx)
    first = seams.settings.first
    current = (today.year, today.month)
    months = [
        one for one in await records.months(ctx.conn, today.year) if first <= (one.year, one.month) <= current
    ]
    present = await _present_ids(ctx, months)
    lines = [
        ctx.texts[state.month_line(one, any(row in present for row in one.row_ids))].format(
            month=month_label(one.month), amount=typed_amount(ctx, one.amount)
        )
        for one in months
    ]
    open_refunds = [one for one in await records.refunds(ctx.conn) if one.state in _OPEN_REFUNDS]
    if open_refunds:
        total = sum((one.amount for one in open_refunds), Decimal(0))
        lines.append(
            ctx.texts[texts_es.REFUNDS_OPEN_LINE].format(count=len(open_refunds), amount=amount_text(total))
        )
    buttons = _home_buttons(ctx, seams, today)
    if not lines:
        await ctx.reply("IM-002", year=today.year, buttons=buttons)
        return
    await ctx.reply("IM-001", year=today.year, lines="\n".join(lines), buttons=buttons)


@screen("other")
async def _other(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The closed months to pick from, eight at a time, newest first (R-TX3)."""
    await ctx.close_focus()
    months = closed(seams, kernel_screens.today(ctx))
    offset = _offset(arg)
    if offset >= len(months):
        offset = 0
    # A month name repeats once the list is longer than a year: then each label carries its year.
    with_year = len(months) > _MONTHS_IN_YEAR
    buttons = [_month_button(year, month, with_year) for year, month in months[offset : offset + _PAGE]]
    if offset + _PAGE < len(months):
        buttons.append(button("other", ctx.texts[texts_es.MORE], offset + _PAGE))
    buttons.append(button("home", ctx.texts[texts_es.BACK]))
    await ctx.reply("IM-027", buttons=tuple(buttons))


@screen("month")
@screen("back")
async def _month(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """One month's card, when the month is closed and from the first one on (R-TX3)."""
    await ctx.close_focus()
    found = allowed_month(ctx, seams, arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    await show_month(ctx, seams, *found)


def _guide(ctx: ModuleContext, month: records.Month) -> str:
    if month.guides:
        if month.amount is None:
            return f"{month.guides[-1]} · {ctx.texts[texts_es.AMOUNT_MISSING]}"
        return ctx.texts[texts_es.GUIDE_VALUE].format(file=month.guides[-1], amount=amount_text(month.amount))
    if month.amount is not None:
        return ctx.texts[texts_es.GUIDE_VALUE].format(
            file=ctx.texts[texts_es.NOTHING], amount=amount_text(month.amount)
        )
    return ctx.texts[texts_es.NOTHING]


def _payment(ctx: ModuleContext, moves: Sequence[expenses_api.BookMove]) -> str:
    if not moves:
        return ctx.texts[texts_es.NOTHING]
    return ", ".join(
        ctx.texts[texts_es.PAYMENT_VALUE].format(date=f"{move.day:%d/%m}", amount=amount_text(move.amount))
        for move in moves
    )


async def show_month(ctx: ModuleContext, seams: Seams, year: int, month: int) -> None:
    """The month's card: its guide, its present payments and its proof (R-TX3, R-TX4, E-D771)."""
    found = await records.get_month(ctx.conn, year, month)
    moves = await expenses_api.present_moves(ctx.conn, found.row_ids)
    proof = found.proofs[-1] if found.proofs else ctx.texts[texts_es.NOTHING]
    key = month_key(year, month)
    buttons: tuple[Button, ...] = (
        button("pay", ctx.texts[texts_es.MARK], key),
        button("attach", ctx.texts[texts_es.ATTACH], key),
        button("amount", ctx.texts[texts_es.TYPE_AMOUNT], key),
    )
    if seams.search is not None and seams.search.ready:
        buttons = (*buttons, button("find", ctx.texts[texts_es.FIND_MAIL], key))
    buttons = (*buttons, button("home", ctx.texts[texts_es.BACK]))
    await ctx.reply(
        "IM-010",
        month=bank_api.month_name(month),
        year=year,
        guide=_guide(ctx, found),
        payment=_payment(ctx, moves),
        proof=proof,
        buttons=buttons,
    )
