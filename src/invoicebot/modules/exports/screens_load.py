"""Booking and loading data: "Datos de carga" asks what is missing, "Cambiar carga" edits (R-E11)."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, time
from functools import partial
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.mail_send import MailSender
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import ids, mail_out, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.notice import due_notice, offer_notice
from invoicebot.modules.exports.screens import Seams, back_button, button, screen, step
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_place import load_at, show_places, workable
from invoicebot.modules.exports.screens_send import offer_confirmation

#: A date further back than this is next year's.
_PAST_DAYS = 183
_BOOKING = re.compile(r"[A-Za-z0-9][A-Za-z0-9 /-]{2,29}")
_DAY = re.compile(r"(\d{1,2})/(\d{1,2})")
_HOUR = re.compile(r"(\d{1,2})(?::(\d{2}))?")
#: A typed container type or port is one line no longer than these.
_TYPE_MAX = 30
_PORT_MAX = 60

#: Each typed fact: the column it fills and the question that asks it (also EM-066's hint).
_ASKS = {
    "booking": ("booking", "EM-013"),
    "type": ("container_type", "EM-035"),
    "date": ("load_date", "EM-014"),
    "hour": ("load_time", "EM-015"),
    "port": ("destination_port", "EM-016"),
}
#: The rows of "Cambiar carga" and their labels; "contact" only with a branch.
_EDITS = {
    "booking": "EM-161",
    "type": "EM-196",
    "date": "EM-195",
    "hour": "EM-184",
    "port": "EM-197",
    "place": "EM-198",
    "contact": "EM-199",
}


def load_day(text: str, today: date) -> date | None:
    """The day ``dd/mm`` means, or None.

    A day up to six months past keeps its year, even across New Year; an older one is next year's.
    """
    if (found := _DAY.fullmatch(text)) is None:
        return None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            day = date(year, int(found[2]), int(found[1]))
        except ValueError:
            continue
        if (today - day).days <= _PAST_DAYS:
            return day
    return None


def load_time(text: str) -> time | None:
    """``19``, ``7:30`` or ``19:00`` as a time of day, or None."""
    if (found := _HOUR.fullmatch(text)) is None:
        return None
    hour, minute = int(found[1]), int(found[2] or 0)
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _read(ctx: ModuleContext, fact: str, text: str) -> object:
    """The typed ``text`` as the value of ``fact``, or None when it is not one."""
    if fact in ("date", "hour", "booking"):
        text = unicodedata.normalize("NFKC", text)  # full-width digits and slash
    if fact == "date":
        return load_day(text, ctx.now.astimezone(ZoneInfo(ctx.timezone)).date())
    if fact == "hour":
        return load_time(text)
    if fact == "booking":
        return text.upper() if _BOOKING.fullmatch(text) else None
    longest = _TYPE_MAX if fact == "type" else _PORT_MAX
    return text if 0 < len(text) <= longest and "\n" not in text else None


async def _ask(ctx: ModuleContext, seams: Seams, operation: records.Operation, fact: str) -> None:
    """Ask one fact; the type and the hour also offer the usual answer."""
    await ctx.set_focus(fact, {"operation": operation.id})
    buttons: tuple[Button, ...] = ()
    if fact == "type":
        buttons = (
            button("hc", ctx.texts["EM-172"], operation.id),
            button("typed", ctx.texts["EM-173"], f"{operation.id}_type"),
        )
    elif fact == "hour":
        usual = seams.settings.current.load_hour
        buttons = (
            button("usual", usual, operation.id),
            button("typed", ctx.texts["EM-176"], f"{operation.id}_hour"),
        )
    await ctx.reply(
        _ASKS[fact][1],
        record=operation.number,
        buttons=(*buttons, back_button(ctx.texts, operation.id)),
    )


async def _carry_on(ctx: ModuleContext, seams: Seams, operation_id: int) -> None:
    """Ask the first loading fact still missing; when none is, the notice or the card."""
    operation = await records.get_operation(ctx.conn, operation_id)
    if operation is None:
        await home(ctx)
        return
    if operation.load_mode is None:
        await show_places(ctx, operation)
        return
    for fact, (column, _) in _ASKS.items():
        if getattr(operation, column) is None:
            await _ask(ctx, seams, operation, fact)
            return
    await offer_confirmation(ctx, operation)
    await offer_notice(ctx, seams, operation.id)


async def _save(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, fact: str, value: object
) -> None:
    changes = {_ASKS[fact][0]: value}
    await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await ctx.close_focus()
    await _carry_on(ctx, seams, operation.id)


async def _typed(ctx: ModuleContext, seams: Seams, fact: str, text: str) -> None:
    """Take a typed answer for the operation the focus names; refuse what is not one (EM-066)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    if (value := _read(ctx, fact, text)) is None:
        hint = ctx.texts[_ASKS[fact][1]]
        await ctx.reply(
            "EM-066",
            record=operation.number,
            hint=hint,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    await _save(ctx, seams, operation, fact, value)


@step("booking")
async def _booking(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _typed(ctx, seams, "booking", text)


@step("type")
async def _type(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _typed(ctx, seams, "type", text)


@step("date")
async def _date(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _typed(ctx, seams, "date", text)


@step("hour")
async def _hour(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _typed(ctx, seams, "hour", text)


@step("port")
async def _port(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _typed(ctx, seams, "port", text)


@screen("load")
async def _load(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (operation := await workable(ctx, arg)) is not None:
        await _carry_on(ctx, seams, operation.id)


def _may_answer(ctx: ModuleContext, operation: records.Operation, fact: str) -> bool:
    """Whether a button's answer for ``fact`` may be saved: the fact is still missing, or this person is at
    its question. An old card never overwrites a settled fact."""
    focus = ctx.focus
    at_question = (
        focus is not None
        and focus.module == "exports"
        and focus.step == fact
        and focus.state.get("operation") == operation.id
    )
    return at_question or getattr(operation, _ASKS[fact][0]) is None


@screen("hc")
async def _hc(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (operation := await workable(ctx, arg)) is not None:
        if _may_answer(ctx, operation, "type"):
            await _save(ctx, seams, operation, "type", ctx.texts["EM-172"])
        else:
            await _carry_on(ctx, seams, operation.id)  # an old card: what is still missing, not the value


@screen("usual")
async def _usual(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (operation := await workable(ctx, arg)) is not None:
        if _may_answer(ctx, operation, "hour"):
            await _save(ctx, seams, operation, "hour", load_time(seams.settings.current.load_hour))
        else:
            await _carry_on(ctx, seams, operation.id)


@screen("typed")
async def _other(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Otro tipo" and "Otra hora": the question again, to be typed."""
    operation_id, _, fact = arg.partition("_")
    if fact not in _ASKS or (operation := await workable(ctx, operation_id)) is None:
        return
    await ctx.set_focus(fact, {"operation": operation.id})
    await ctx.reply(
        _ASKS[fact][1],
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


@screen("reload")
async def _reload(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Cambiar carga": which of the loading facts."""
    if (operation := await workable(ctx, arg)) is None:
        return
    rows = tuple(
        button("edit", ctx.texts[label], f"{operation.id}_{fact}")
        for fact, label in _EDITS.items()
        if fact != "contact" or operation.branch_id is not None
    )
    back = button("open", ctx.texts["EM-117"], operation.id)
    await ctx.reply("EM-111", record=operation.number, buttons=(*rows, back))


@screen("edit")
async def _edit(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    operation_id, _, fact = arg.partition("_")
    if fact not in _EDITS or (operation := await workable(ctx, operation_id)) is None:
        return
    if fact in _ASKS:
        await _ask(ctx, seams, operation, fact)
        return
    if fact == "contact" and operation.branch_id is not None:
        branch = await catalog_api.get_branch(ctx.conn, ctx.areas, operation.branch_id)
        if branch is not None:
            await load_at(ctx, seams, operation, branch)  # the same branch: only its contact is asked
            return
    await show_places(ctx, operation)


@screen("ntell")
async def _send_notice(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Enviar" on EM-018: the notice by mail, as a thread of its own (R-E33)."""
    operation_id, _, shown = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    notice = await due_notice(ctx, operation)
    sender = None if seams.mail_sender is None else seams.mail_sender.held
    if sender is None or notice is None or not notice.email or notice.mark != shown:
        await offer_notice(ctx, seams, operation.id)
        return
    body = await mail_out.signed(ctx.conn, ctx.texts, ctx.person, notice.text)
    values = {"number": operation.number, "booking": operation.booking or "—"}
    draft = MailDraft((notice.email,), body, subject=ctx.texts["EM-209"].format(**values))
    record = mail_out.record_of(operation.id, mail_out.NOTICE, 0)
    ctx.after_commit(partial(_post, sender=sender, record=record, draft=draft, person=ctx.person))


async def _post(task: TaskContext, sender: MailSender, record: str, draft: MailDraft, person: str) -> None:
    await sender.send(task, ids.NAME, record, draft, person)


@screen("told")
async def _told(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, arg, told=True)


@screen("untold")
async def _untold(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, arg, told=False)


async def _answer(ctx: ModuleContext, seams: Seams, arg: str, *, told: bool) -> None:
    operation_id, _, shown = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    notice = await due_notice(ctx, operation)
    if notice is None or notice.mark != shown:  # answered, or the facts changed since
        await offer_notice(ctx, seams, operation.id)
        return
    await records.answer_notice(ctx.conn, By(ctx.person, ctx.now), operation, told=told)
    await offer_notice(ctx, seams, operation.id)  # answered, so this shows the card
