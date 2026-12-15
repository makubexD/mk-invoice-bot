"""A customer's answer in a quotation's thread (R-Q37 to R-Q39): told, and answered once by a person.

The bot never guesses what the mail means and writes nothing back to the customer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import Any, Final
from urllib.parse import quote as url_quote
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import notice_holds, notices
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.shown import line as unlinked
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, drive, ids, records, reply_files
from invoicebot.modules.sales.audit import By, audit_change
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen
from invoicebot.modules.sales.screens_card import owing, visible_quote

_SNIPPET_MAX: Final = 300
_THREAD_URL: Final = "https://mail.google.com/mail/?authuser={account}#all/{thread}"

_INSERT_SQL = """
    INSERT INTO sales_events (quote_id, kind, message_id, snippet, attachments, verified)
    VALUES (%s, 'reply', %s, %s, %s, %s)
    RETURNING id
"""
_EVENT_SQL = """
    SELECT id, quote_id, message_id, attachments, answer, answered_by, answered_at, verified
    FROM sales_events WHERE id = %s AND kind = 'reply' FOR UPDATE
"""
_ANSWER_SQL = "UPDATE sales_events SET answer = %s, answered_by = %s, answered_at = %s WHERE id = %s"
_ACCEPT_SQL = """
    UPDATE sales_quotes SET state = 'accepted', accepted_at = %s
    WHERE id = %s AND state = 'sent'
"""
_SHARE_SQL = (
    "SELECT receipt_id, amount FROM sales_shares WHERE quote_id = %s ORDER BY receipt_id DESC LIMIT 1"
)
_EVIDENCE_SQL = "SELECT file_id FROM sales_shares WHERE quote_id = %s AND receipt_id = %s"
_THREAD_SQL = "SELECT thread_id FROM sales_quotes WHERE id = %s"


@dataclass(frozen=True)
class Reply:
    """One reply of a customer, and who answered it."""

    id: int
    quote_id: int
    message_id: str
    attachments: list[reply_files.File]
    answer: str | None
    answered_by: str | None
    answered_at: datetime | None
    #: The sender passed the mailbox check and is on the customer's card (R-Q24, E-D693).
    verified: bool


def thread_link(account: str, thread_id: str) -> str:
    """The thread in the company's Gmail."""
    return _THREAD_URL.format(account=url_quote(account), thread=url_quote(thread_id))


async def get_reply(conn: AsyncConnection[Any], event_id: int) -> Reply | None:
    """The reply, locked to the commit, so one answer wins (R-Q39)."""
    async with conn.cursor(row_factory=class_row(Reply)) as cursor:
        await cursor.execute(_EVENT_SQL, (event_id,))
        return await cursor.fetchone()


async def accept(conn: AsyncConnection[Any], by: By, quote: records.Quote, reply: Reply, answer: str) -> None:
    """Note the answer; a sent quotation becomes "Aceptada"."""
    await conn.execute(_ANSWER_SQL, (answer, by.actor, by.at, reply.id))
    await conn.execute(_ACCEPT_SQL, (by.at, quote.id))
    await audit_change(conn, by, "accept", quote.number, {"answer": answer})


async def lapsed(conn: AsyncConnection[Any], quote: records.Quote, today: date) -> date | None:
    """The date it lapsed on, when it is "Vencida" or a sent one past its validity (R-Q37)."""
    if quote.state not in ("sent", "lapsed"):
        return None
    until = (await records.current_version(conn, quote)).valid_until
    if until is None or (quote.state == "sent" and until >= today):
        return None
    return until


async def arrived(
    task: TaskContext,
    conn: AsyncConnection[Any],
    admins: tuple[str, ...],
    quote_id: int,
    mail: ReadMail,
) -> None:
    """Keep the reply and send VE-044, or VE-045 for a lapsed one, to the creator and the admin.

    A reply is trusted only from a sender the mailbox verified who is on the customer's card. Any other
    keeps no files (nothing is saved to Drive), is stored as not trusted and is sent as VE-527 with no
    acceptance button (R-Q24, E-D693).
    """
    quote = await records.get_quote(conn, quote_id, lock=True)
    if quote is None:
        return
    customer = await catalog_api.get_customer(conn, frozenset({"admin"}), quote.customer_id)
    on_card = customer is not None and mail.sender.lower() in {e.lower() for e in customer.emails}
    trusted = mail.verified and on_card
    files = reply_files.listed(mail.attachment_names) if trusted else []
    cursor = await conn.execute(_INSERT_SQL, (quote_id, mail.id, mail.snippet, Jsonb(files), trusted))
    row = await cursor.fetchone()
    event_id = 0 if row is None else row[0]
    name = "" if customer is None else customer.short_name
    until = await lapsed(conn, quote, task.now().astimezone(ZoneInfo(task.timezone)).date())
    shown = _named(task.texts, files)
    values: dict[str, object] = {"customer": name, "snippet": unlinked(mail.snippet, _SNIPPET_MAX)}
    if until is None:
        values["files"] = shown
    else:
        values["valid_until"] = shown_date(task.settings, until)
    paying = task.as_module("expenses") is not None and await owing(conn, quote)
    buttons = _choices(task.texts, quote, event_id, until is not None, paying=paying)
    text_id = "VE-044" if until is None else "VE-045"
    if not trusted:
        # R-Q24: nobody is offered an acceptance on a sender not authenticated or not on the card.
        text_id = "VE-527"
        values.pop("valid_until", None)
        if quote.state == "cancelled":
            buttons = ()
        else:
            other = button("rother", task.texts["VE-146"], event_id)
            buttons = (button("rver", task.texts["VE-147"], event_id), other) if until else (other,)

    async def tell(profile_id: str) -> None:
        await task.notify(conn, profile_id, text_id, record=quote.number, buttons=buttons, **values)
        if trusted and mail.oversized:
            await task.notify(conn, profile_id, "VE-189", record=quote.number)

    recipients = (quote.created_by, *admins)
    if trusted:
        await notices.send_reply_notice(conn, task.settings, f"{ids.AREA}:{quote.id}", recipients, tell)
    else:  # a warning about an unverified sender is never held back (E-D720)
        await notices.send_notice(task.settings, "reply", recipients, tell)


def _choices(
    texts: Mapping[str, str], quote: records.Quote, event_id: int, late: bool, *, paying: bool
) -> tuple[Button, ...]:
    """A cancelled quotation gets no buttons; a draft, nothing to accept.

    ``paying`` says whether "Aceptó y pagó" could register a payment (E-D310).
    """
    if quote.state == "cancelled":
        return ()
    other = button("rother", texts["VE-146"], event_id)
    if late:
        return (button("rver", texts["VE-147"], event_id), other)
    if quote.state == "draft":
        return (other,)
    accepted = button("racc", texts["VE-145"], event_id)
    if not paying:
        return (accepted, other)
    return (button("rpay", texts["VE-144"], event_id), accepted, other)


async def offer_without_payment(ctx: ModuleContext, quote: records.Quote, reply: Reply) -> None:
    """VE-044 again for an old "Aceptó y pagó" that can register nothing: the rest still answers."""
    await ctx.reply(
        "VE-044",
        record=quote.number,
        buttons=_choices(ctx.texts, quote, reply.id, False, paying=False),
        files=_named(ctx.texts, reply.attachments),
        **await _said(ctx, quote, reply),
    )


def _named(texts: Mapping[str, str], files: list[reply_files.File]) -> str:
    """VE-523 per file, each on a new line."""
    return "".join("\n" + texts["VE-523"].format(name=reply_files.shown_name(file)) for file in files)


async def _said(ctx: ModuleContext, quote: records.Quote, reply: Reply) -> dict[str, str]:
    """Who replied and what, for a notice sent again."""
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    cursor = await ctx.conn.execute("SELECT snippet FROM sales_events WHERE id = %s", (reply.id,))
    row = await cursor.fetchone()
    return {
        "customer": "" if customer is None else customer.short_name,
        "snippet": unlinked("" if row is None else row[0] or "", _SNIPPET_MAX),
    }


async def open_reply(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, accepting: bool = False
) -> tuple[Reply, records.Quote] | None:
    """The reply still to be answered and its quotation; else say what became of it.

    State and date are read again under the lock: a cancelled one is only shown, and so is the
    quotation of a reply that is not trusted when the press would accept it (E-D693).
    """
    reply = await get_reply(ctx.conn, int(arg)) if arg.isdecimal() else None
    if reply is None or (seen := await visible_quote(ctx, str(reply.quote_id))) is None:
        return None
    quote = await records.get_quote(ctx.conn, seen.id, lock=True)
    if quote is None:
        return None
    if reply.answered_by is not None:
        await already(ctx, quote, reply)
        return None
    if quote.state == "cancelled" or (accepting and not reply.verified):
        await SCREENS["open"](ctx, seams, msg, str(quote.id))
        return None
    return reply, quote


async def already(ctx: ModuleContext, quote: records.Quote, reply: Reply) -> None:
    """VE-048: who answered first, when and what, with the way to the evidence and to correct it."""
    names = await records.people_names(ctx.conn)
    buttons: tuple[Button, ...] = ()
    # VE-516 needs an amount: a paid answer whose payment was moved away keeps the button's words.
    named = {"accepted_paid": "VE-144", "accepted": "VE-517"}
    what = ctx.texts[named.get(reply.answer or "", "VE-518")]
    if reply.answer == "accepted_paid":
        row = await (await ctx.conn.execute(_SHARE_SQL, (quote.id,))).fetchone()
        if row is not None:
            what = ctx.texts["VE-516"].format(amount=drafts.money(quote.currency, row[1]))
            buttons = (
                button("rproof", ctx.texts["VE-151"], f"{quote.id}_{row[0]}"),
                button("fix", ctx.texts["VE-152"], f"{row[0]}_{quote.id}"),
            )
    at = reply.answered_at or ctx.now
    await ctx.reply(
        "VE-048",
        record=quote.number,
        buttons=buttons,
        who=names.get(reply.answered_by or "", reply.answered_by or ""),
        time=f"{at.astimezone(ZoneInfo(ctx.timezone)):%H:%M}",
        what=what,
    )


async def _send_lapsed(ctx: ModuleContext, quote: records.Quote, reply: Reply, until: date) -> None:
    """A reply that lapsed since its notice takes the VE-045 path."""
    await ctx.reply(
        "VE-045",
        record=quote.number,
        buttons=(
            button("rver", ctx.texts["VE-147"], reply.id),
            button("rother", ctx.texts["VE-146"], reply.id),
        ),
        valid_until=shown_date(ctx.settings, until),
        **await _said(ctx, quote, reply),
    )


async def still_open(ctx: ModuleContext, quote: records.Quote, reply: Reply) -> bool:
    """Whether it may still be accepted; a lapsed one is answered with VE-045 instead (R-Q37)."""
    until = await lapsed(ctx.conn, quote, ctx.now.astimezone(ZoneInfo(ctx.timezone)).date())
    if until is not None:
        await _send_lapsed(ctx, quote, reply, until)
    return until is None


@screen("racc")
async def _accepted(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Aceptó, sin pago" (R-Q38)."""
    if (found := await open_reply(ctx, seams, msg, arg, accepting=True)) is None:
        return
    reply, quote = found
    if quote.state == "draft":
        await SCREENS["open"](ctx, seams, msg, str(quote.id))  # a new version was started since the notice
        return
    if not await still_open(ctx, quote, reply):
        return
    await accept(ctx.conn, By(ctx.person, ctx.now), quote, reply, "accepted")
    buttons = (button("rthread", ctx.texts["VE-150"], quote.id), button("exit", ctx.texts["VE-149"]))
    await ctx.reply("VE-047", record=quote.number, buttons=buttons)


@screen("rother")
async def _something_else(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Otra cosa": noted, and nothing changes."""
    if (found := await open_reply(ctx, seams, msg, arg)) is None:
        return
    reply, quote = found
    await ctx.conn.execute(_ANSWER_SQL, ("other", ctx.person, ctx.now, reply.id))
    by = By(ctx.person, ctx.now)
    await audit_change(ctx.conn, by, "reply_other", quote.number, {"event": reply.id})
    buttons = [button("rthread", ctx.texts["VE-148"], quote.id), button("exit", ctx.texts["VE-149"])]
    if quote.state in records.REOPENS:
        buttons.insert(0, button("newver", ctx.texts["VE-147"], quote.id))
    await ctx.reply("VE-046", record=quote.number, buttons=tuple(buttons))


@screen("rver")
async def _new_version(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Nueva versión" of a lapsed quotation, answering the reply."""
    if (found := await open_reply(ctx, seams, msg, arg)) is None:
        return
    reply, quote = found
    if quote.state not in records.REOPENS or await records.editable(ctx.conn, quote.id):
        # No version can be made (one is already being written): answer nothing, show the card.
        await SCREENS["open"](ctx, seams, msg, str(quote.id))
        return
    if await drafts.refused_closed(ctx, quote):  # versions are closed by the packing list (R-E20)
        return
    await ctx.conn.execute(_ANSWER_SQL, ("other", ctx.person, ctx.now, reply.id))
    by = By(ctx.person, ctx.now)
    await audit_change(ctx.conn, by, "reply_other", quote.number, {"event": reply.id})
    await SCREENS["newver"](ctx, seams, msg, str(quote.id))


@screen("rthread")
async def _thread(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ver hilo" and "Responder": the thread in Gmail (VE-016)."""
    if (quote := await visible_quote(ctx, arg)) is None:
        return
    row = await (await ctx.conn.execute(_THREAD_SQL, (quote.id,))).fetchone()
    if row is not None and row[0] is not None:
        await ctx.reply("VE-016", record=quote.number, link=thread_link(seams.account, row[0]))


@screen("rproof")
async def _proof(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ver comprobante" (VE-079)."""
    quote_id, _, receipt_id = arg.partition("_")
    if (quote := await visible_quote(ctx, quote_id)) is None or not receipt_id.isdecimal():
        return
    cursor = await ctx.conn.execute(_EVIDENCE_SQL, (quote.id, int(receipt_id)))
    row = await cursor.fetchone()
    if row is not None and row[0] is not None:
        await ctx.reply("VE-079", record=quote.number, link=drive.pdf_link(row[0]))


async def tell_held(roles: Roles, task: TaskContext) -> None:
    """Send one notice per quotation whose reply notices waited past the window (question 42)."""
    admins = notices.admins(roles.owner_profile, roles.admin_profiles)
    gap = notices.notice_settings(task.settings).reply_gap_minutes
    async with task.transaction() as conn:
        for held in await notice_holds.due(conn, f"{ids.AREA}:", gap):
            quote = await records.get_quote(conn, int(held.record.partition(":")[2]))
            if quote is None:
                continue
            customer = await catalog_api.get_customer(conn, frozenset({"admin"}), quote.customer_id)
            name = "" if customer is None else customer.short_name
            await notices.send_notice(
                task.settings,
                "reply",
                (quote.created_by, *admins),
                partial(_tell_count, task, conn, quote, name, held.count),
            )


async def _tell_count(
    task: TaskContext,
    conn: AsyncConnection[Any],
    quote: records.Quote,
    name: str,
    count: int,
    profile_id: str,
) -> None:
    """Queue VE-538 for one person: how many replies came since the last notice."""
    thread = button("rthread", task.texts["VE-150"], quote.id)
    await task.notify(
        conn, profile_id, "VE-538", record=quote.number, buttons=(thread,), customer=name, n=count
    )
