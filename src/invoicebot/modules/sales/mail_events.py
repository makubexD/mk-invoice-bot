"""What becomes of a quotation's mail (R-Q33): it leaves, or it does not."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import notices
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, mail_records, payments, records
from invoicebot.modules.sales.audit import By, audit_change

_AREAS = frozenset({"admin"})
#: A customer's own subject is shown cut to this.
_SUBJECT_MAX = 150


@dataclass(frozen=True)
class SalesMail:
    """Moves a quotation along as its mail leaves or fails."""

    roles: Roles
    account: str

    def _admins(self) -> tuple[str, ...]:
        return notices.admins(self.roles.owner_profile, self.roles.admin_profiles)

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """ "Enviada", the money in favour used, and who sent it told (R-Q33, E-D355)."""
        quote_id, version = _version_of(send.record)
        quote = await records.get_quote(conn, quote_id, lock=True)
        if quote is None:
            return
        done = await mail_records.set_sent(conn, quote_id, version, send.sent_by)
        by = By(send.sent_by, task.now())
        await audit_change(conn, by, "send", quote.number, {"version": version})
        await payments.apply_favor(conn, by, quote_id)
        customer = await catalog_api.get_customer(conn, _AREAS, quote.customer_id)
        name = "" if customer is None else customer.short_name
        names = await records.people_names(conn)
        who = names.get(send.sent_by, send.sent_by)
        if version > 1:
            await task.notify(conn, send.sent_by, "VE-042", file=done.pdf_name or "", prev=version - 1)
        else:
            own = task.texts["VE-201"].format(number=quote.number, customer=name)
            subject = own if done.reply_subject is None else done.reply_subject[:_SUBJECT_MAX]
            values: dict[str, Any] = {"from": self.account, "subject": subject, "sender": who}
            values["to"] = "" if customer is None else ", ".join(customer.emails)
            text_id = "VE-038" if done.reply_subject is None else "VE-037"
            await task.notify(conn, send.sent_by, text_id, **values)
        total = (await records.current_version(conn, quote)).total

        async def tell(profile_id: str) -> None:
            await task.notify(
                conn,
                profile_id,
                "VE-088",
                who=who,
                number=quote.number,
                customer=name,
                total=drafts.money(quote.currency, total),
            )

        await notices.send_notice(task.settings, "quote_sent", self._admins(), tell, actor=send.sent_by)

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Nothing left: the quotation stays "Borrador" (VE-041)."""
        quote_id, version = _version_of(send.record)
        await records.get_quote(conn, quote_id, lock=True)
        await mail_records.release(conn, quote_id, version)
        await task.notify(conn, send.sent_by, "VE-041")

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """A message of the quotation's thread."""

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """A mail that could not be delivered."""


def _version_of(record: str) -> tuple[int, int]:
    quote_id, _, version = record.partition(":")
    return int(quote_id), int(version)
