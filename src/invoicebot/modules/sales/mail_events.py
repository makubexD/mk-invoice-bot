"""What becomes of ``sales`` mail (R-Q11, R-Q24, R-Q33, R-Q46): a quotation's, and a customer's own."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel import notices, store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import sent_by_bot
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.kernel.shown import line
from invoicebot.kernel.wiring import CallableSlot
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.sales import drafts, mail_records, payments, records, replies, requests
from invoicebot.modules.sales.audit import By, audit_change
from invoicebot.modules.sales.screens import button

logger = logging.getLogger(__name__)

_AREAS = frozenset({"admin"})
#: A customer's own subject is shown cut to this, with its links broken (R-I5).
_SUBJECT_MAX = 150
#: Who the audit names for what was done in Gmail itself.
_GMAIL = "gmail"
_PARTNER_ADDRESS_SQL = (
    "SELECT EXISTS ("
    " SELECT 1 FROM partner_emails e"
    " JOIN partner_companies c ON c.id = e.company_id"
    " WHERE c.active AND lower(e.address) = lower(%s)"
    ")"
)


@dataclass(frozen=True)
class SalesMail:
    """Moves a quotation along as its mail leaves, fails, bounces or is sent from Gmail."""

    roles: Roles
    account: str
    partner_mail: CallableSlot[Callable[..., Awaitable[bool]]]

    def _admins(self) -> tuple[str, ...]:
        return notices.admins(self.roles.owner_profile, self.roles.admin_profiles)

    async def claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Take a new mail whose sender is verified and on exactly one customer's card (R-Q10, R-Q24)."""
        if not mail.verified:
            return False
        if await _is_partner_address(conn, mail.sender):
            return False
        found = await catalog_api.customers_by_email(conn, _AREAS, mail.sender)
        if len(found) > 1:
            logger.warning("mail %s left: its sender is on more than one customer card", mail.id)
        if len(found) != 1:
            return False
        await requests.record(task, conn, self.roles.owner_profile, found[0], mail)
        return True

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Mark it sent and tell who sent it (R-Q33, R-E20).

        A draft becomes "Enviada" and uses the money in favour (E-D355); a held one stays "Aceptada".
        """
        quote_id, version = _version_of(send.record)
        quote = await records.get_quote(conn, quote_id, lock=True)
        if quote is None:
            return
        done = await mail_records.set_sent(conn, quote_id, version, send.sent_by)
        by = By(send.sent_by, task.now())
        await audit_change(conn, by, "send", quote.number, {"version": version})
        # Not for a late "it left after all" of a version that is no longer the draft.
        if quote.state == "draft" and quote.current_version == version:
            await payments.apply_favor(conn, by, quote_id)
        if quote.current_version == version:
            await _tell_purchases(task, conn, quote)
        customer = await catalog_api.get_customer(conn, _AREAS, quote.customer_id)
        name = "" if customer is None else customer.short_name
        names = await records.people_names(conn)
        who = names.get(send.sent_by, send.sent_by)
        if done.previous is not None:
            await task.notify(conn, send.sent_by, "VE-042", file=done.pdf_name or "", prev=done.previous)
        else:
            own = task.texts["VE-201"].format(number=quote.number, customer=name)
            subject = own if done.reply_subject is None else line(done.reply_subject, _SUBJECT_MAX)
            values: dict[str, Any] = {"from": self.account, "subject": subject, "sender": who}
            values["to"] = "" if customer is None else ", ".join(customer.emails)
            text_id = "VE-038" if done.reply_subject is None else "VE-037"
            await task.notify(conn, send.sent_by, text_id, **values)

        async def tell(profile_id: str) -> None:
            await task.notify(
                conn,
                profile_id,
                "VE-088",
                who=who,
                number=quote.number,
                customer=name,
                total=drafts.money(quote.currency, done.total),
            )

        await notices.send_notice(task.settings, "quote_sent", self._admins(), tell, actor=send.sent_by)

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Nothing left: the quotation stays as it was (VE-041)."""
        quote_id, version = _version_of(send.record)
        await records.get_quote(conn, quote_id, lock=True)
        if await mail_records.release(conn, quote_id, version):
            await task.notify(conn, send.sent_by, send.held_text or "VE-041")

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """A message of the quotation's thread.

        What one of our people writes, such as an answer on the copy the sender receives, is only recorded
        (E-D692); a sender on a customer's card is the customer. A verified partner sender is handed to
        partner instead (R-PD11).
        """
        quote_id = int(record.partition(":")[0])
        if mail.sent:
            await sent_from_gmail(task, conn, quote_id, mail)
        elif mail.verified and await _is_partner_address(conn, mail.sender):
            await self._partner_message(task, conn, quote_id, mail)
        else:
            await self._reply(task, conn, quote_id, mail)

    async def _partner_message(
        self, task: TaskContext, conn: AsyncConnection[Any], quote_id: int, mail: ReadMail
    ) -> None:
        """Hand a verified partner mail to partner; empty slot notes it, a decline takes the normal path."""
        if self.partner_mail.held is None:
            await mail_records.add_event(conn, quote_id, "gmail_sent", mail.id)
        elif not await self.partner_mail.held(task, conn, quote_id, mail):
            await self._reply(task, conn, quote_id, mail)

    async def _reply(
        self, task: TaskContext, conn: AsyncConnection[Any], quote_id: int, mail: ReadMail
    ) -> None:
        """Note our people's own mail; a customer's reply is handed to replies.arrived (E-D692)."""
        if await _is_staff(conn, mail.sender):
            await mail_records.add_event(conn, quote_id, "gmail_sent", mail.id)
        else:
            await replies.arrived(task, conn, self._admins(), quote_id, mail)

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Unsend the version, and tell the sender and the creator the way to fix it (R-Q46).

        A report of only our own copy is not the customer's bounce. While another of the customer's
        addresses may have it, the version stays "Enviada" and the same people are told. Once a send
        has bounced, a later report must not take back a version that was sent again.
        """
        quote_id, version = _version_of(send.record)
        quote = await records.get_quote(conn, quote_id, lock=True)
        if quote is None:
            return
        ours = await store.people_emails(conn)
        failed = [a for a in send.failed_to if a not in ours]
        copy_only = bool(send.failed_to) and not failed
        reports = await mail_records.bounce_reports(conn, quote_id, send.send_id)
        if copy_only or None in reports:
            return
        customer = await catalog_api.get_customer(conn, _AREAS, quote.customer_id)
        before = {address for report in reports if report for address in report.split(",")}
        emails = () if customer is None else customer.emails
        if failed and any(e.lower() not in before.union(failed) for e in emails):
            if not before.issuperset(failed):
                await mail_records.add_event(conn, quote_id, "bounce", send.send_id, ",".join(failed))
                await _partly(task, conn, quote, send, ", ".join(failed))
            return
        # A report has no message of ours to name: the send it is about stands for it.
        await mail_records.add_event(conn, quote_id, "bounce", send.send_id)
        known = "" if customer is None else ", ".join(customer.emails)
        # What "Corregir correo" may replace: the address that failed, or the card's when none was named.
        await mail_records.add_event(conn, quote_id, "bounced_to", send.send_id, ", ".join(failed) or known)
        unsent = await mail_records.set_bounced(conn, quote_id, version)
        if not unsent and not await _agreed(conn, quote, version):
            return
        await audit_change(conn, By(_GMAIL, task.now()), "bounce", quote.number, {"version": version})
        await _undelivered(task, conn, quote, send, ", ".join(failed) or known, editable=unsent)


async def _tell_purchases(task: TaskContext, conn: AsyncConnection[Any], quote: records.Quote) -> None:
    """Tell Compras the lines of a version after the first, while it is on (R-Q66)."""
    if quote.current_version < 2 or quote.state == "cancelled":
        return
    if (compras := task.as_module("purchases")) is None:
        return
    version = await records.current_version(conn, quote)
    sold = [(line.product_id, line.quantity) for line in await records.version_lines(conn, version.id)]
    await purchases_api.sale_changed(compras, conn, quote.number, quote.current_version, sold)


async def _agreed(conn: AsyncConnection[Any], quote: records.Quote, version: int) -> bool:
    """Whether the operation already uses ``version``: it is not unsent, but the bounce is told."""
    sale = await records.sale(conn, quote.id)
    return quote.state == "accepted" and sale is not None and sale.agreed_version == version


async def _undelivered(
    task: TaskContext,
    conn: AsyncConnection[Any],
    quote: records.Quote,
    send: MailSend,
    to: str,
    *,
    editable: bool,
) -> None:
    """VE-086, or VE-179 for a held quotation; "Corregir correo" only while it can be sent again."""
    fix = (button("readdr", task.texts["VE-173"], quote.id),) if editable else ()
    buttons = (*fix, button("open", task.texts["VE-174"], quote.id), button("exit", task.texts["VE-175"]))
    text_id = "VE-179" if quote.state == "accepted" else "VE-086"
    reason = task.texts["VE-512" if send.address_unknown else "VE-513"]
    for person in dict.fromkeys((send.sent_by, quote.created_by)):
        await task.notify(
            conn,
            person,
            text_id,
            record=quote.number,
            buttons=buttons,
            to=to,
            reason=reason,
        )


async def _partly(
    task: TaskContext, conn: AsyncConnection[Any], quote: records.Quote, send: MailSend, to: str
) -> None:
    """VE-108: some addresses did not get it."""
    for person in dict.fromkeys((send.sent_by, quote.created_by)):
        await task.notify(conn, person, "VE-108", record=quote.number, number=quote.number, to=to)


async def _is_partner_address(conn: AsyncConnection[Any], address: str) -> bool:
    """Whether ``address`` is a partner company's address (R-PD11)."""
    row = await (await conn.execute(_PARTNER_ADDRESS_SQL, (address,))).fetchone()
    return bool(row and row[0])


async def _is_staff(conn: AsyncConnection[Any], sender: str) -> bool:
    """Say whether ``sender`` is one of our people and on no customer's card (E-D692)."""
    if sender not in await store.people_emails(conn):
        return False
    return not await catalog_api.customers_by_email(conn, _AREAS, sender)


async def sent_from_gmail(
    task: TaskContext, conn: AsyncConnection[Any], quote_id: int, mail: ReadMail
) -> bool:
    """Note a company mail the bot did not send; True when it was the draft's own PDF (R-Q11)."""
    quote = await records.get_quote(conn, quote_id, lock=True)
    if quote is None:
        return False
    known = await sent_by_bot(conn, (mail.id,)) | await records.mail_events(conn, quote_id)
    if mail.id in known:
        return False
    await mail_records.add_event(conn, quote_id, "gmail_sent", mail.id, task.texts["VE-524"])
    today = mail.received.astimezone(ZoneInfo(task.timezone)).date()
    names = mail.attachment_names
    if not await mail_records.set_sent_from_gmail(conn, quote, mail.received, today, names):
        return False
    by = By(_GMAIL, task.now())
    await audit_change(conn, by, "send", quote.number, {"from": _GMAIL})
    # A held quotation's money stays that of the agreed version (R-E20).
    if quote.state == "draft":
        await payments.apply_favor(conn, by, quote_id)
    await _tell_purchases(task, conn, quote)
    return True


def _version_of(record: str) -> tuple[int, int]:
    quote_id, _, version = record.partition(":")
    return int(quote_id), int(version)
