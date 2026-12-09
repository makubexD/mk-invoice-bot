"""Mails in a request's thread after the request mail, and handing any mail to the kernel (E-D375)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.mail_send import MailSender, is_sending, thread_of
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, mail_records, mails, records
from invoicebot.modules.purchases.screens import Seams

#: The kinds of mail that go into the thread.
ORDER = "order"
CHANGE = "change"
ORIGINAL = "original"
REMINDER = "reminder"
PAYMENT = "payment"
DIFFERENCE = "difference"
#: The send job's deadline, well inside :data:`mail_records.STALE`.
#: Above the kernel's own deadline for one delivery attempt.
_JOB_SECONDS = 300.0
#: Domains anyone can open a mailbox at: sharing one does not make two addresses one supplier.
#: shortcut: a deny-list, so a provider missing here passes by its domain.
_PUBLIC_DOMAINS = frozenset(
    [
        "gmail.com",
        "googlemail.com",
        "hotmail.com",
        "hotmail.es",
        "outlook.com",
        "outlook.es",
        "live.com",
        "msn.com",
        "yahoo.com",
        "yahoo.es",
        "yahoo.com.pe",
        "icloud.com",
        "me.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "gmx.com",
        "terra.com.pe",
        "speedy.com.pe",
        "pm.me",
        "mail.com",
        "mac.com",
        "zoho.com",
        "yandex.com",
        "gmx.net",
        "gmx.es",
        "yahoo.com.ar",
        "yahoo.com.co",
        "yahoo.com.mx",
        "hotmail.co.uk",
        "live.com.mx",
        "qq.com",
        "163.com",
        "ymail.com",
        "rocketmail.com",
        "hotmail.fr",
        "outlook.com.br",
        "yahoo.com.br",
        "web.de",
    ]
)


def is_suppliers(sender: str, address: str) -> bool:
    """Whether ``sender`` is the supplier's quote ``address``, or of its own domain (E-D374).

    ``sender`` is the mail's ``From``, which is not authenticated.
    """
    known = address.lower()
    if not known:
        return False
    if sender == known:
        return True
    name, _, domain = sender.rpartition("@")
    return bool(name) and domain not in _PUBLIC_DOMAINS and domain == known.rpartition("@")[2]


@dataclass(frozen=True)
class Thread:
    """Where a follow-up mail of a request goes: ``supplier`` holds the thread's address (E-D390)."""

    request: records.Request
    supplier: catalog_api.Party
    thread_id: str

    @property
    def heading(self) -> str:
        return f"{self.request.number} · {self.supplier.short_name}"


async def of(ctx: ModuleContext, request: records.Request) -> Thread | None:
    """The request's thread; None while it was not asked by mail, bounced, or has no address."""
    if request.state == "draft":
        return None
    record = mail_records.record_of(request.id)
    if (thread_id := await thread_of(ctx.conn, ids.NAME, record)) is None:
        return None
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    if supplier is None:
        return None
    address = await mail_records.address_of(ctx.conn, request.id, supplier.quote_email)
    if not address:
        return None
    return Thread(request, replace(supplier, quote_email=address), thread_id)


async def compose(ctx: ModuleContext, thread: Thread, text_id: str, **values: str) -> MailDraft:
    """The reply ``text_id`` as this person would sign it."""
    name = (await records.people_names(ctx.conn)).get(ctx.person, "")
    draft = await mails.follow_up(ctx.conn, ctx.texts, thread.supplier, name, text_id, values)
    return replace(draft, thread_id=thread.thread_id)


async def already_sent(ctx: ModuleContext, request_id: int, kind: str) -> bool:
    """Whether the mail of this kind left, or is leaving."""
    record = mail_records.record_of(request_id, kind)
    sent = await thread_of(ctx.conn, ids.NAME, record) is not None
    return sent or await is_sending(ctx.conn, ids.NAME, record)


async def post(ctx: ModuleContext, seams: Seams, thread: Thread, kind: str, draft: MailDraft) -> bool:
    """Queue ``draft`` to leave after the commit; False, with CP-191, while one is on its way.

    The send is written with the screen's changes, so a stop does not lose it (E-D390). The caller
    makes a second press harmless: a state it changes or a focus it closes.
    """
    record = mail_records.record_of(thread.request.id, kind)
    leave = None
    # Looked at first: the insert alone would wait for the kernel's transaction that is closing the
    # earlier mail, which waits for the request's lock held here.
    if not await is_sending(ctx.conn, ids.NAME, record):
        creator = thread.request.created_by
        leave = await _sender(seams).queue(ctx.conn, ids.NAME, record, draft, ctx.person, creator)
    if leave is None:
        await ctx.reply("CP-191", record=thread.heading)
        return False
    ctx.after_commit(leave)
    return True


async def hand_over(
    task: TaskContext,
    seams: Seams,
    record: str,
    draft: MailDraft,
    people: tuple[str, str],
    heading: str,
) -> None:
    """Give the mail to the kernel; ``people`` are who pressed and the request's creator."""
    sender = _sender(seams)
    person, creator = people
    async with asyncio.timeout(_JOB_SECONDS):
        if await sender.send(task, ids.NAME, record, draft, person, creator) is None:
            async with task.transaction() as conn:
                await task.notify(conn, person, "CP-191", record=heading)


def _sender(seams: Seams) -> MailSender:
    if seams.mail.held is None:
        raise RuntimeError("purchases is on without the company mail")
    return seams.mail.held
