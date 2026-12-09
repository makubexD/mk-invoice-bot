"""Vincular: pick the expense, ask about the invoice, and file after the commit (R-I10 to R-I12).

The mail is held as ``linking`` before the answer, so a second press files nothing, and is put back on the
list when nothing was filed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.inbox import ids, records, screens, shown, texts_es

logger = logging.getLogger(__name__)

#: Expenses read to choose from; far more than are ever open at once.
_OPEN_MAX = 200
_NAME_MAX = 40


@dataclass(frozen=True)
class _Order:
    """One filing the admin asked for, as the job after the commit needs it."""

    entry_id: int
    message_id: str
    expense_id: int
    as_invoice: bool
    person: str
    areas: frozenset[str]


def _pair(arg: str) -> tuple[str, int]:
    """The mail's id and the number after it in a button's ``<mail>-<number>``."""
    entry, _, other = arg.partition("-")
    return entry, screens.number(other)


def _pdf_name(entry: records.Entry) -> str | None:
    """The first PDF the mail names; the names are already plain text, with a look-alike dot."""
    return next((name for name in entry.files.split(", ") if name.lower().endswith("pdf")), None)


def _plain(names: tuple[str, ...]) -> str:
    return ", ".join(shown.line(name, _NAME_MAX) for name in names)


async def _usable(ctx: ModuleContext, expense_id: int) -> expenses_api.Expense | None:
    """The expense when files may still go to it, else say so."""
    expense = await expenses_api.get_expense(ctx.conn, ctx.areas, person=ctx.person, expense_id=expense_id)
    if expense is None or expense.state == "cancelled":
        await screens.reply(ctx, "BZ-046", [screens.button("list", ctx.texts[texts_es.BACK], 0)])
        return None
    return expense


class Linking:
    """The screens that file a mail's files into an expense, over the mailbox and expenses' environment."""

    def __init__(self, mail: CompanyMail, expenses: SeamSlot) -> None:
        self._mail = mail
        self._expenses = expenses

    @property
    def screens(self) -> dict[str, screens.Screen]:
        """The buttons these answer, by the word after ``bz_``."""
        return {"link": self._choose, "pick": self._picked, "inv": self._invoice, "oth": self._other}

    async def _choose(self, ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
        entry_arg, page = _pair(arg)
        if not ctx.module_on("expenses") or (entry := await screens.open_entry(ctx, entry_arg)) is None:
            return
        rows = await expenses_api.open_expenses(ctx.conn, ctx.areas, person=ctx.person, limit=_OPEN_MAX)
        standings = await expenses_api.standings(ctx.conn, [row.expense_id for row in rows])
        waiting = [row for row in rows if standings[row.expense_id].invoice_missing]
        back = screens.button("open", ctx.texts[texts_es.BACK], entry.id)
        start = max(page, 0) * screens.PAGE
        part = waiting[start : start + screens.PAGE]
        if not part:
            await screens.reply(ctx, "BZ-031", [back])
            return
        lines = [
            ctx.texts[texts_es.EXPENSE_LINE].format(n=n, number=row.number, name=row.short_name)
            for n, row in enumerate(part, 1)
        ]
        buttons = [
            screens.button("pick", str(n), f"{entry.id}-{row.expense_id}") for n, row in enumerate(part, 1)
        ]
        if start + screens.PAGE < len(waiting):
            buttons.append(screens.button("link", ctx.texts[texts_es.MORE], f"{entry.id}-{max(page, 0) + 1}"))
        await screens.reply(ctx, "BZ-030", [*buttons, back], lines="\n".join(lines))

    async def _picked(self, ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
        entry_arg, expense_id = _pair(arg)
        if not ctx.module_on("expenses") or (entry := await screens.open_entry(ctx, entry_arg)) is None:
            return
        if (expense := await _usable(ctx, expense_id)) is None:
            return
        standing = (await expenses_api.standings(ctx.conn, [expense_id]))[expense_id]
        name = _pdf_name(entry)
        if name is None or not standing.invoice_missing:
            await self._start(ctx, entry, expense_id, as_invoice=False)
            return
        buttons = [
            screens.button("inv", ctx.texts[texts_es.IS_INVOICE], arg),
            screens.button("oth", ctx.texts[texts_es.IS_OTHER], arg),
            screens.button("open", ctx.texts[texts_es.CANCEL], entry.id),
        ]
        await screens.reply(ctx, "BZ-032", buttons, file=name, number=expense.number)

    async def _invoice(self, ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
        await self._answered(ctx, arg, as_invoice=True)

    async def _other(self, ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
        await self._answered(ctx, arg, as_invoice=False)

    async def _answered(self, ctx: ModuleContext, arg: str, *, as_invoice: bool) -> None:
        entry_arg, expense_id = _pair(arg)
        if not ctx.module_on("expenses") or (entry := await screens.open_entry(ctx, entry_arg)) is None:
            return
        if await _usable(ctx, expense_id) is not None:
            await self._start(ctx, entry, expense_id, as_invoice=as_invoice)

    async def _start(
        self, ctx: ModuleContext, entry: records.Entry, expense_id: int, *, as_invoice: bool
    ) -> None:
        if not await records.start_link(ctx.conn, entry.id, ctx.person):
            await screens.open_entry(ctx, str(entry.id))
            return
        await ctx.audit("inbox_link", str(entry.id), {"expense": expense_id, "invoice": as_invoice})
        await screens.reply(ctx, "BZ-045")
        order = _Order(entry.id, entry.message_id, expense_id, as_invoice, ctx.person, ctx.areas)

        async def job(task: TaskContext) -> None:
            await self._file(task, order)

        ctx.after_commit(job)

    async def _file(self, task: TaskContext, order: _Order) -> None:
        """Download the files, file them and say what happened; an outage puts the mail back."""
        try:
            files = await self._mail.attachments(order.message_id)
            env = expenses_api.env_from(self._expenses, task.timezone)
            async with env.lock, task.transaction() as conn:
                standing = (await expenses_api.standings(conn, [order.expense_id]))[order.expense_id]
                filed = await expenses_api.file_mail(
                    conn,
                    order.areas,
                    env,
                    person=order.person,
                    expense_id=order.expense_id,
                    files=files,
                    as_invoice=order.as_invoice,
                    now=task.now(),
                )
                if not filed.saved:
                    await records.release(conn, order.entry_id)
                    await task.notify(conn, order.person, "BZ-036", record=task.texts[texts_es.TITLE])
                    return
                number = (await expenses_api.shown(conn, order.expense_id)).number
                await records.finish_link(conn, order.entry_id, order.expense_id, number)
                pending = "BZ-034" if standing.invoice_missing else "BZ-037"
                skipped = ""
                if filed.skipped:
                    skipped = "\n" + task.texts[texts_es.SKIPPED].format(files=_plain(filed.skipped))
                await task.notify(
                    conn,
                    order.person,
                    "BZ-033" if filed.invoice else pending,
                    record=task.texts[texts_es.TITLE],
                    buttons=(expenses_api.open_expense(order.expense_id, number),),
                    files=_plain(filed.saved),
                    number=number,
                    skipped=skipped,
                )
        except (StorageUnavailable, expenses_api.ExpensesDenied, ValueError) as err:
            logger.warning("%s: a mail was not filed: %s", ids.NAME, type(err).__name__)
            async with task.transaction() as conn:
                await records.release(conn, order.entry_id)
                await task.notify(conn, order.person, "BZ-035", record=task.texts[texts_es.TITLE])
            return
        if filed.invoice:
            await expenses_api.sync(env, order.expense_id, person=order.person)(task)
