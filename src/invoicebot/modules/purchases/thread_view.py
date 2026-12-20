""" "Ver hilo": the last messages of a request's thread, read after the commit (R-Q74), E-D378."""

from __future__ import annotations

import asyncio
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import shown, store
from invoicebot.kernel.mail import CompanyMail, ReadMail
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.purchases import thread_mail
from invoicebot.modules.purchases.screens import SCREENS, Seams, button, screen, visible_request

#: Five messages of this size fit one message of the chat.
_MESSAGES = 5
_TEXT_CHARS = 300
_SENDER_CHARS = 80
_READ_SECONDS = 30.0
_SET_ASIDE = frozenset({"SPAM", "TRASH"})


@screen("thread")
async def _thread(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The thread of a request this person may see; without one, the card."""
    if (request := await visible_request(ctx, arg)) is None:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    if (thread := await thread_mail.of(ctx, request)) is None:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    person, thread_id, heading = ctx.person, thread.thread_id, thread.heading
    address, mark = thread.supplier.quote_email or "", ctx.texts["CP-538"]
    ours = await store.people_emails(ctx.conn, active_only=True)

    def entry(mail: ReadMail, zone: ZoneInfo) -> str:
        """Marked unless it left from our mailbox, or its sender is vouched for and known."""
        known = mail.sender in ours or thread_mail.is_suppliers(mail.sender, address)
        text = _entry(mail, zone)
        return text if mail.sent or (mail.verified and known) else f"{mark}\n{text}"

    async def show(task: TaskContext) -> None:
        try:
            async with asyncio.timeout(_READ_SECONDS):
                mails = await _last(seams.mailbox, thread_id)
        except (StorageUnavailable, StorageRefused, TimeoutError):
            mails = []
        zone = ZoneInfo(task.timezone)
        said = "\n\n".join(entry(mail, zone) for mail in mails)
        async with task.transaction() as conn:
            if said:
                await task.notify(
                    conn,
                    person,
                    "CP-010",
                    record=heading,
                    mail=said,
                    buttons=(button("card", ctx.texts["CP-112"], request.id),),
                )
            else:
                await task.notify(conn, person, "CP-195", record=heading)

    ctx.after_commit(show)


async def _last(mailbox: CompanyMail, thread_id: str) -> list[ReadMail]:
    """The newest messages, oldest first, without what was thrown away."""
    found: list[ReadMail] = []
    for message_id in reversed(await mailbox.thread_messages(thread_id)):
        mail = await mailbox.read(message_id)
        if mail is not None and not _SET_ASIDE & mail.labels:
            found.append(mail)
        if len(found) == _MESSAGES:
            break
    return found[::-1]


def _entry(mail: ReadMail, zone: ZoneInfo) -> str:
    """Date, who and the start of the text; the last two are the writer's, so both are cut."""
    sender = shown.address(mail.sender, _SENDER_CHARS)
    text = shown.line(mail.body or mail.snippet, _TEXT_CHARS + 1)  # the cut adds the "…"
    return f"{mail.received.astimezone(zone):%d/%m} {sender}\n{text}"
