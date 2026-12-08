"""What the mailbox says about a request's mail (R-Q56): the kernel's ``MailHandler`` of purchases.

Every method writes in the kernel's transaction and never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import notices
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, mail_records, records
from invoicebot.modules.purchases.audit import By, audit_change
from invoicebot.modules.purchases.screens import button, listing_of

_AREAS = frozenset({ids.AREA})


def _request_id(record: str) -> int:
    """The request of a ``<request id>:<kind>`` record."""
    return int(record.partition(":")[0])


@dataclass(frozen=True)
class _About:
    """The request a mail is about, its supplier and the heading of what is said."""

    request: records.Request
    supplier: catalog_api.Party | None

    @property
    def name(self) -> str:
        return "" if self.supplier is None else self.supplier.short_name

    @property
    def heading(self) -> str:
        return f"{self.request.number} · {self.name}"


async def _about(conn: AsyncConnection[Any], record: str) -> _About | None:
    """The locked request of ``record``, or None."""
    request = await records.get_request(conn, _request_id(record), lock=True)
    if request is None:
        return None
    supplier = await catalog_api.get_supplier(conn, _AREAS, request.supplier_id)
    return _About(request, supplier)


@dataclass(frozen=True)
class PurchasesMail:
    """Moves a request along as its mail leaves, fails, bounces or is answered."""

    roles: Roles

    def _admins(self) -> tuple[str, ...]:
        return notices.admins(self.roles.owner_profile, self.roles.admin_profiles)

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """ "Enviada", CP-011 to who pressed, and ``quote_sent`` to the admins (R-Q56)."""
        if (about := await _about(conn, send.record)) is None:
            return
        request = about.request
        await mail_records.set_sent(conn, request.id)
        by = By(send.sent_by, task.now())
        await audit_change(conn, by, "send", request.number, {"request": request.id})
        await task.notify(conn, send.sent_by, "CP-011", record=about.heading, supplier=about.name)
        asked = await records.get_version(conn, request.id, 0)
        lines = [] if asked is None else await records.version_lines(conn, asked.id)
        listed = await listing_of(conn, _AREAS, lines)
        who = (await records.people_names(conn)).get(send.sent_by, send.sent_by)

        async def tell(profile_id: str) -> None:
            await task.notify(
                conn,
                profile_id,
                "CP-086",
                record=about.heading,
                who=who,
                supplier=about.name,
                lines=listed,
            )

        await notices.send_notice(task.settings, "quote_sent", self._admins(), tell, actor=send.sent_by)

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Nothing left: free the request and say so, with the way to try again."""
        if (about := await _about(conn, send.record)) is None:
            return
        await mail_records.unstamp(conn, about.request.id)
        buttons = (
            button("send", task.texts["CP-115"], about.request.id),
            button("card", task.texts["CP-156"], about.request.id),
        )
        await task.notify(
            conn,
            send.sent_by,
            "CP-192",
            record=about.heading,
            supplier=about.name,
            buttons=buttons,
        )

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """A message of the request's thread."""

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Back to "Borrador" and CP-085 to who sent and who created (R-Q76, E-D371).

        Only the first report of a send counts: a later one must not take back a request that was
        sent again.
        """
        if (about := await _about(conn, send.record)) is None:
            return
        request = about.request
        if await mail_records.has_bounced(conn, send.send_id):
            return
        if not await mail_records.set_bounced(conn, request.id):
            return
        await mail_records.add_event(conn, request.id, "bounce", send.send_id)
        buttons = (
            button("addr", task.texts["CP-155"], request.id),
            button("card", task.texts["CP-156"], request.id),
            button("later", task.texts["CP-131"], request.id),
        )
        to = "" if about.supplier is None else about.supplier.quote_email or ""
        for profile_id in dict.fromkeys((send.sent_by, request.created_by)):
            await task.notify(
                conn,
                profile_id,
                "CP-085",
                record=about.heading,
                to=to,
                reason=task.texts["CP-520"],
                buttons=buttons,
            )
