"""File a mail's files into a tax month as its guide or proof (R-TX10, E-D776).

The mail is held as ``linking`` before the answer, as when filing it into an expense, and the files are read
and saved to Drive outside the database transaction.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.inbox import ids, records, screens, texts_es
from invoicebot.modules.tax import api

logger = logging.getLogger(__name__)

#: Closed months offered at a time: with "Más" and "Volver" they fill the list's buttons.
_PAGE = 8
_KIND_ARG = re.compile(r"([0-9]{1,18})_([0-9]{6})_([a-z]+)")


@dataclass(frozen=True)
class _Order:
    """One filing the admin asked for, as the job after the commit needs it."""

    hold: records.Hold
    message_id: str
    month: api.MonthButton
    kind: str
    person: str


def _pair(arg: str) -> tuple[str, int]:
    """The mail's id and the page after it in a button's ``<mail>-<page>``."""
    entry, _, page = arg.partition("-")
    return entry, max(screens.number(page), 0)


def _closed(slot: SeamSlot, today: date) -> tuple[api.MonthButton, ...]:
    """The closed tax months the inbox may file a mail into (R-TX3)."""
    return api.months_buttons(api.seams_from(slot), today)


def _choice(slot: SeamSlot, today: date, key: str) -> api.MonthButton | None:
    """The closed month a button names, or None when it is no longer offered."""
    return next((one for one in _closed(slot, today) if one.key == key), None)


async def _filable(ctx: ModuleContext, msg: InboundMessage, arg: str) -> records.Entry | None:
    """The listed mail a tax button names, or None with the reason shown.

    With tax off since the button was sent, the mail's card is shown: it no longer offers the button.
    """
    if not ctx.module_on("tax"):
        await screens.card(ctx, msg, arg)
        return None
    return await screens.open_entry(ctx, arg)


class TaxFiling:
    """The screens that file a mail's files into a tax month, over the mailbox and tax's door."""

    def __init__(self, mail: CompanyMail, tax: SeamSlot) -> None:
        self._mail = mail
        self._tax = tax

    @property
    def screens(self) -> dict[str, screens.Screen]:
        """The buttons these answer, by the word after ``bz_``."""
        return {"tax": self._pick_month, "taxmonth": self._ask_kind, "taxkind": self._start}

    async def _pick_month(self, ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
        entry_arg, page = _pair(arg)
        if (entry := await _filable(ctx, msg, entry_arg)) is None:
            return
        months = _closed(self._tax, kernel_screens.today(ctx))
        if not months:
            buttons = [screens.button("open", ctx.texts[texts_es.BACK], entry.id)]
            await screens.reply(ctx, texts_es.NO_MONTHS, buttons)
            return
        if page * _PAGE >= len(months):
            page = 0
        part = months[page * _PAGE : (page + 1) * _PAGE]
        buttons = [screens.button("taxmonth", one.title, f"{entry.id}-{one.key}") for one in part]
        if (page + 1) * _PAGE < len(months):
            buttons.append(screens.button("tax", ctx.texts[texts_es.MORE], f"{entry.id}-{page + 1}"))
        buttons.append(screens.button("open", ctx.texts[texts_es.BACK], entry.id))
        await screens.reply(ctx, api.MONTHS_TEXT, buttons)

    async def _ask_kind(self, ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
        entry_arg, _, key = arg.partition("-")
        if (entry := await _filable(ctx, msg, entry_arg)) is None:
            return
        if _choice(self._tax, kernel_screens.today(ctx), key) is None:
            await screens.reply(ctx, "IM-030")
            return
        buttons = [
            screens.button("taxkind", ctx.texts[api.GUIDE_TEXT], f"{entry.id}_{key}_{api.GUIDE}"),
            screens.button("taxkind", ctx.texts[api.PROOF_TEXT], f"{entry.id}_{key}_{api.PROOF}"),
            screens.button("open", ctx.texts[texts_es.BACK], entry.id),
        ]
        await screens.reply(ctx, texts_es.TAX_KIND, buttons)

    async def _start(self, ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
        found = _KIND_ARG.fullmatch(arg)
        if found is None:
            await screens.reply(ctx, "IM-030")
            return
        entry_arg, key, kind = found[1], found[2], found[3]
        if (entry := await _filable(ctx, msg, entry_arg)) is None:
            return
        month = _choice(self._tax, kernel_screens.today(ctx), key)
        if month is None or kind not in api.KINDS:
            await screens.reply(ctx, "IM-030")
            return
        if (hold := await records.start_link(ctx.conn, entry.id, ctx.person)) is None:
            await screens.open_entry(ctx, str(entry.id))
            return
        await screens.reply(ctx, "BZ-045")
        order = _Order(hold, entry.message_id, month, kind, ctx.person)

        async def job(task: TaskContext) -> None:
            await self._run(task, order)

        ctx.after_commit(job)

    async def _run(self, task: TaskContext, order: _Order) -> None:
        """File the mail; any failure puts it back on the list and says so (R-TX10)."""
        try:
            await self._file(task, order)
        except Exception as err:  # the job's boundary: the admin must hear and the mail must come back
            logger.warning(
                "%s: a mail was not filed: %s at %s", ids.NAME, type(err).__name__, error_where(err)
            )
            await self._give_back(task, order)

    async def _give_back(self, task: TaskContext, order: _Order) -> None:
        async with task.transaction() as conn:
            if (state := await records.release(conn, order.hold)) is None:
                return
            failed = "BZ-038" if state == "ignored" else "BZ-035"
            await task.notify(conn, order.person, failed, record=task.texts[texts_es.TITLE])

    async def _file(self, task: TaskContext, order: _Order) -> None:
        """Read the mail's files, save them to the tax month and mark the mail seen (R-TX10, E-D776)."""
        seams = api.seams_from(self._tax)
        attachments = await self._mail.attachments(order.message_id)
        target = api.Target(order.month.year, order.month.month, order.kind)
        async with task.transaction() as conn:
            recorded = await api.recorded_ids(conn)
        uploaded = await api.upload_mail_files(seams, target, attachments, recorded)
        async with task.transaction() as conn:
            if not await records.still_held(conn, order.hold):
                return
            if not uploaded:
                await records.release(conn, order.hold)
                await task.notify(
                    conn,
                    order.person,
                    "IM-033",
                    record=task.texts[texts_es.TITLE],
                    month=order.month.name,
                    year=order.month.year,
                )
                return
            names = await api.record_mail_files(conn, uploaded, target, order.person)
            await records.finish_seen(conn, order.hold)
            await task.notify(
                conn,
                order.person,
                "IM-032",
                record=task.texts[texts_es.TITLE],
                month=order.month.name,
                year=order.month.year,
                files=", ".join(names),
            )
