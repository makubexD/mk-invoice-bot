"""``/correo``: the list, one mail, "Ya está visto" and the ignored addresses (R-I6 to R-I9)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from functools import partial
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import shown
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.inbox import ids, records, texts_es

type Screen = Callable[[ModuleContext, InboundMessage, str], Awaitable[None]]

PAGE = 5

#: Button screens by the word after ``bz_``.
SCREENS: dict[str, Screen] = {}


def button(name: str, title: str, arg: object) -> Button:
    """A ``bz_`` button; ``arg`` reaches the screen as text."""
    return Button(id=f"{ids.PREFIX}{name}_{arg}", title=title)


async def reply(ctx: ModuleContext, text_id: str, buttons: Iterable[Button] = (), **values: object) -> None:
    """Answer under the "Correo" heading."""
    await ctx.reply(text_id, record=ctx.texts[texts_es.TITLE], buttons=tuple(buttons), **values)


def number(arg: str) -> int:
    """The id or page in a button's argument; -1 for anything else."""
    return int(arg) if arg.isdecimal() and len(arg) < 18 else -1


def sender_of(ctx: ModuleContext, entry: records.Entry) -> str:
    """The address, or what is said when there is none."""
    return shown.address(entry.sender) or ctx.texts[texts_es.NO_SENDER]


#: The card line for each reason the scan left a mail on the list (R-I16).
_SCAN_NOTES = {"unconfirmed": texts_es.UNCONFIRMED, "sunat_down": texts_es.SUNAT_DOWN}


def warning(ctx: ModuleContext, entry: records.Entry) -> str:
    """The lines for a sender the mailbox does not vouch for (R-I7) or SUNAT does not confirm (R-I16)."""
    lines = [] if entry.verified else [ctx.texts[texts_es.UNVERIFIED]]
    if entry.scan_note in _SCAN_NOTES:
        lines.append(ctx.texts[_SCAN_NOTES[entry.scan_note]])
    return "".join(f"\n{line}" for line in lines)


def _when(ctx: ModuleContext, at: datetime) -> str:
    return f"{at.astimezone(ZoneInfo(ctx.timezone)):%d/%m %H:%M}"


async def listing(ctx: ModuleContext, page: int = 0, *, look_back: bool = False) -> None:
    """The pending mails, newest first, five to a page (R-I6, R-K45); ``look_back`` adds R-I20's button."""
    await ctx.close_focus()
    page = max(page, 0)
    entries, total = await records.page(ctx.conn, page * PAGE, PAGE)
    if not entries and page > 0:
        await listing(ctx, look_back=look_back)
        return
    extras = [button("ignored", ctx.texts[texts_es.IGNORED], 0)]
    if look_back:
        extras.append(button("lb", ctx.texts[texts_es.LOOK_BACK], 0))
    if not entries:
        await reply(ctx, "BZ-011", extras)
        return
    lines = [
        ctx.texts[texts_es.MAIL_LINE].format(
            n=n,
            sender=sender_of(ctx, entry),
            subject=entry.subject or ctx.texts[texts_es.NO_SUBJECT],
            when=_when(ctx, entry.received_at),
        )
        for n, entry in enumerate(entries, 1)
    ]
    buttons = [button("open", str(n), entry.id) for n, entry in enumerate(entries, 1)]
    turns = page_turns(
        page,
        (page + 1) * PAGE < total,
        button("list", ctx.texts[texts_es.MORE], page + 1),
        button("list", ctx.texts[texts_es.BACK], 0),
    )
    await reply(ctx, "BZ-010", [*buttons, *turns, *extras], count=total, lines="\n".join(lines))


async def open_entry(ctx: ModuleContext, arg: str) -> records.Entry | None:
    """The pending mail of a button, or say it is no longer there and return None."""
    entry = await records.get_open(ctx.conn, number(arg))
    if entry is None:
        await reply(ctx, "BZ-042", [button("list", ctx.texts[texts_es.SEE], 0)])
    return entry


async def _link_buttons(ctx: ModuleContext, entry: records.Entry) -> list[Button]:
    """Vincular, with the expense linked before from this thread or address first (R-I11)."""
    if not entry.files or not ctx.module_on("expenses"):
        return []
    buttons = [button("link", ctx.texts[texts_es.LINK], entry.id)]
    if (last := await records.last_link(ctx.conn, entry)) is None:
        return buttons
    expense_id, expense_number = last
    expense = await expenses_api.get_expense(ctx.conn, ctx.areas, person=ctx.person, expense_id=expense_id)
    if expense is None or expense.state == "cancelled":
        return buttons
    title = ctx.texts[texts_es.LINK_TO].format(number=expense_number)
    return [button("pick", title, f"{entry.id}-{expense_id}"), *buttons]


def _may_register(ctx: ModuleContext) -> bool:
    """Whether the viewer may open an expense and Gastos is on."""
    return ctx.module_on("expenses") and "gastos" in ctx.areas


def _has_pdf(entry: records.Entry) -> bool:
    """Whether a file the mail names is a PDF; the names are plain text, with a look-alike dot (R-I5)."""
    return any(name.lower().endswith(("․pdf", ".pdf")) for name in entry.files.split(", "))


async def card_buttons(ctx: ModuleContext, entry: records.Entry) -> list[Button]:
    """What can be done with a mail (R-I8 to R-I11, R-TX10)."""
    buttons = [*await _link_buttons(ctx, entry)]
    # Shown before any file is read (R-I10): expenses reads the files after the tap (R-G80).
    if entry.files and entry.verified and not entry.oversized and _has_pdf(entry) and _may_register(ctx):
        buttons.append(expenses_api.abroad_mail_button(entry.id, ctx.texts[texts_es.ABROAD]))
    if entry.files and ctx.module_on("tax"):
        buttons.append(button("tax", ctx.texts[texts_es.TAX_MONTH], entry.id))
    buttons.append(button("seen", ctx.texts[texts_es.SEEN], entry.id))
    if entry.sender:
        buttons.append(button("ign", ctx.texts[texts_es.IGNORE], entry.id))
    buttons.append(button("list", ctx.texts[texts_es.BACK], 0))
    return buttons


async def card(ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
    """One mail, with a warning when the mailbox does not vouch for its sender (R-I7).

    A mail the scan registered is off the list; its card says which invoice it became (R-I19).
    """
    held = await records.get_any(ctx.conn, number(arg))
    if held is not None and held.capture_id is not None:
        await reply(
            ctx, texts_es.REGISTERED, [button("list", ctx.texts[texts_es.SEE], 0)], id=held.capture_id
        )
        return
    if (entry := await open_entry(ctx, arg)) is None:
        return
    await reply(
        ctx,
        "BZ-021" if entry.oversized else "BZ-020",
        await card_buttons(ctx, entry),
        sender=sender_of(ctx, entry),
        subject=entry.subject or ctx.texts[texts_es.NO_SUBJECT],
        when=_when(ctx, entry.received_at),
        text=entry.snippet or ctx.texts[texts_es.NO_TEXT],
        files=entry.files or ctx.texts[texts_es.NO_FILES],
        warning=warning(ctx, entry),
    )


async def _list(ctx: ModuleContext, _msg: InboundMessage, arg: str, *, look_back: bool = False) -> None:
    await listing(ctx, number(arg), look_back=look_back)


async def _seen(ctx: ModuleContext, _msg: InboundMessage, arg: str, *, look_back: bool = False) -> None:
    if not await records.mark_seen(ctx.conn, number(arg), ctx.person):
        await open_entry(ctx, arg)
        return
    await listing(ctx, look_back=look_back)


async def _ask_ignore(ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
    if (entry := await open_entry(ctx, arg)) is None:
        return
    if not entry.sender:  # nothing to ignore: show the card, which offers no such button
        await card(ctx, msg, arg)
        return
    buttons = [
        button("ignok", ctx.texts[texts_es.CONFIRM], entry.id),
        button("open", ctx.texts[texts_es.CANCEL], entry.id),
    ]
    await reply(ctx, "BZ-040", buttons, sender=sender_of(ctx, entry))


async def _ignore(ctx: ModuleContext, msg: InboundMessage, arg: str, *, look_back: bool = False) -> None:
    if (entry := await open_entry(ctx, arg)) is None:
        return
    if not entry.sender:  # nothing to ignore: show the card, which offers no such button
        await card(ctx, msg, arg)
        return
    await records.ignore(ctx.conn, entry.sender, ctx.person, verified=entry.verified)
    await ctx.audit("inbox_ignore", str(entry.id), {})
    await listing(ctx, look_back=look_back)


async def _ignored(ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
    page = max(number(arg), 0)
    rows, total = await records.ignored(ctx.conn, page * PAGE, PAGE)
    if not rows and page > 0:
        await _ignored(ctx, msg, "0")
        return
    back = button("list", ctx.texts[texts_es.BACK], 0)
    if not rows:
        await reply(ctx, "BZ-043", [back])
        return
    line = ctx.texts[texts_es.SENDER_LINE]
    lines = [line.format(n=n, sender=shown.address(address)) for n, (_, address) in enumerate(rows, 1)]
    buttons = [button("unign", str(n), row_id) for n, (row_id, _) in enumerate(rows, 1)]
    if (page + 1) * PAGE < total:
        buttons.append(button("ignored", ctx.texts[texts_es.MORE], page + 1))
    await reply(ctx, "BZ-041", [*buttons, back], lines="\n".join(lines))


async def _unignore(ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
    address = await records.unignore(ctx.conn, number(arg))
    if address is None:
        await _ignored(ctx, msg, "0")
        return
    await ctx.audit("inbox_unignore", arg, {})
    await reply(ctx, "BZ-044", [button("list", ctx.texts[texts_es.SEE], 0)], sender=shown.address(address))


SCREENS.update(
    {
        "list": _list,
        "open": card,
        "seen": _seen,
        "ign": _ask_ignore,
        "ignok": _ignore,
        "ignored": _ignored,
        "unign": _unignore,
    }
)


def with_look_back() -> dict[str, Screen]:
    """The screens that return to the list, with the list showing "Buscar facturas" (R-I20)."""
    return SCREENS | {
        name: partial(screen, look_back=True)
        for name, screen in (("list", _list), ("seen", _seen), ("ignok", _ignore))
    }
