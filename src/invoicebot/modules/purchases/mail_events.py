"""What the mailbox says about a request's mail (R-Q56): the kernel's ``MailHandler`` of purchases.

Every method writes in the kernel's transaction and never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import notices, store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, mail_records, records, thread_mail
from invoicebot.modules.purchases.audit import By, audit_change
from invoicebot.modules.purchases.screens import (
    CLOSED_STATES,
    OPEN_STATES,
    button,
    listing_of,
)

_AREAS = frozenset({ids.AREA})
#: A reply's attachment names kept, and the length of each.
_NAMES_KEPT = 10
_NAME_CHARS = 100
#: Files of one reply that get their own message.
_FILES_SHOWN = 5
#: One message of a reply notice: its text, its values and its buttons.
type _Said = tuple[str, dict[str, str], tuple[Button, ...]]
#: Keeps CP-020, with its heading, under 1024 characters.
_SNIPPET_CHARS = 800
#: The longest address mail allows; a longer one is not shown.
_ADDRESS_CHARS = 254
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
    ]
)


#: Follow-ups whose tap already says what happened: no CP-064 when they leave.
_SAID_AT_TAP = frozenset({thread_mail.ORIGINAL})


def _request_id(record: str) -> int:
    """The request of a ``<request id>:<kind>`` record."""
    return int(record.partition(":")[0])


def _kind(record: str) -> str:
    """The kind of a record; what follows a "-" only tells mails of one kind apart."""
    return record.partition(":")[2].partition("-")[0]


@dataclass(frozen=True)
class _About:
    """The request a mail is about, its supplier and the heading of what is said."""

    request: records.Request
    supplier: catalog_api.Party | None
    unnamed: str

    @property
    def name(self) -> str:
        return self.unnamed if self.supplier is None else self.supplier.short_name

    @property
    def heading(self) -> str:
        return f"{self.request.number} · {self.name}"


async def _about(task: TaskContext, conn: AsyncConnection[Any], record: str) -> _About | None:
    """The locked request of ``record``, or None."""
    request = await records.get_request(conn, _request_id(record), lock=True)
    if request is None:
        return None
    supplier = await catalog_api.get_supplier(conn, _AREAS, request.supplier_id)
    return _About(request, supplier, task.texts["CP-185"])


def _is_suppliers(sender: str, supplier: catalog_api.Party | None) -> bool:
    """Whether ``sender`` is the supplier's quote address, or of its own domain (E-D374).

    ``sender`` is the mail's ``From``, which is not authenticated.
    shortcut: the address is the catalog's of today, since a send does not keep where it went.
    """
    known = "" if supplier is None else (supplier.quote_email or "").lower()
    if not known:
        return False
    if sender == known:
        return True
    name, _, domain = sender.rpartition("@")
    return bool(name) and domain not in _PUBLIC_DOMAINS and domain == known.rpartition("@")[2]


def _base_name(name: str) -> str:
    """The file name a sender gave, without any path, cut in the middle so its ending stays."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if base in (".", ".."):
        return ""
    if len(base) <= _NAME_CHARS:
        return base
    return f"{base[: _NAME_CHARS - 9]}…{base[-8:]}"


def _text_buttons(task: TaskContext, request: records.Request, event_id: int) -> tuple[Button, ...]:
    """What a person can do about a reply with no file; an ordered request takes no price by hand."""
    if request.state in CLOSED_STATES:
        return ()
    texts = task.texts
    price = (button("price", texts["CP-117"], request.id),) if request.state in OPEN_STATES else ()
    return (
        button("wait", texts["CP-122"], request.id),
        *price,
        button("inbox", texts["CP-114"], f"{request.id}_{event_id}"),
    )


def _file_buttons(
    task: TaskContext, request: records.Request, name: str, held: str | None
) -> tuple[Button, ...]:
    """What a person can do about one file (R-Q57, E-D379).

    ``held`` names the file for the buttons that read it; None when the mail is not vouched for, so
    none is offered.
    """
    if request.state in CLOSED_STATES:
        return ()
    texts = task.texts
    invoice = () if held is None else (button("mailinv", texts["CP-160"], held),)
    other = button("ignore", texts["CP-161"], request.id)
    if name.lower().endswith(".xml"):
        return (*invoice, other)
    if held is None:
        price = button("price", texts["CP-117"], request.id)
    else:
        price = button("price", texts["CP-120"], held)
    if request.state in OPEN_STATES:
        return (price, button("ignore", texts["CP-121"], request.id))
    return (*invoice, price, other)


@dataclass(frozen=True)
class PurchasesMail:
    """Moves a request along as its mail leaves, fails, bounces or is answered."""

    roles: Roles

    def _admins(self) -> tuple[str, ...]:
        return notices.admins(self.roles.owner_profile, self.roles.admin_profiles)

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """ "Enviada", CP-011 to who pressed, and ``quote_sent`` to the admins (R-Q56).

        A follow-up changes nothing: it is audited and confirmed with CP-064 (E-D375).
        """
        if (about := await _about(task, conn, send.record)) is None:
            return
        request = about.request
        by = By(send.sent_by, task.now())
        if (kind := _kind(send.record)) != mail_records.REQUEST_MAIL:
            detail = {"request": request.id, "mail": kind}
            await audit_change(conn, by, "follow_up", request.number, detail)
            if kind not in _SAID_AT_TAP:
                await task.notify(conn, send.sent_by, "CP-064", record=about.heading)
            return
        await mail_records.set_sent(conn, request.id)
        await audit_change(conn, by, "send", request.number, {"request": request.id})
        if request.state != "draft":
            return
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
        if (about := await _about(task, conn, send.record)) is None:
            return
        buttons: tuple[Button, ...] = (button("card", task.texts["CP-156"], about.request.id),)
        text_id, kind = "CP-192", _kind(send.record)
        if kind == mail_records.REQUEST_MAIL:
            await mail_records.unstamp(conn, about.request.id)
            buttons = (button("send", task.texts["CP-115"], about.request.id), *buttons)
        elif kind == thread_mail.ORDER:
            text_id = "CP-536"
            buttons = (button("reorder", task.texts["CP-115"], about.request.id), *buttons)
        await task.notify(
            conn,
            send.sent_by,
            text_id,
            record=about.heading,
            supplier=about.name,
            buttons=buttons,
        )

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """A message in the thread, told to the creator and the admins (R-Q57, E-D374, E-D379).

        What our own people write, from Gmail or from their address, is only recorded (R-Q11).
        Another address is named and nothing of it is kept. The supplier's reply is kept; its
        attachments are not downloaded: a file's type is its name's. A name keeps its place in
        the mail, which is how a button points at its file (E-D379).
        """
        if (about := await _about(task, conn, record)) is None:
            return
        request = about.request
        # The creator is in copy, so a colleague's "reply all" lands here too: not the supplier.
        if mail.sent or mail.sender in await store.people_emails(conn):
            await mail_records.add_event(conn, request.id, "gmail_sent", mail.id)
            return
        if not _is_suppliers(mail.sender, about.supplier):
            shown = 0 < len(mail.sender) <= _ADDRESS_CHARS
            writer = mail.sender if shown else task.texts["CP-525"]
            await self._tell_reply(task, conn, about, [("CP-193", {"writer": writer}, ())])
            return
        names = [_base_name(name) for name in mail.attachment_names[:_NAMES_KEPT]]
        snippet = mail.snippet[:_SNIPPET_CHARS]
        event_id = await mail_records.add_reply(
            conn, request.id, mail.id, snippet, names, verified=mail.verified
        )
        files = [(i, name) for i, name in enumerate(names) if name.lower().endswith((".pdf", ".xml"))]
        said: list[_Said] = []
        for place, name in files[:_FILES_SHOWN]:
            held = f"{request.id}_{event_id}_{place}" if mail.verified else None
            said.append(("CP-019", {"file": name}, _file_buttons(task, request, name, held)))
        if not said:
            said = [("CP-020", {"snippet": snippet}, _text_buttons(task, request, event_id))]
        await self._tell_reply(task, conn, about, said)

    async def _tell_reply(
        self, task: TaskContext, conn: AsyncConnection[Any], about: _About, said: list[_Said]
    ) -> None:
        """The ``reply`` notice: each text of ``said``, with its buttons, to the creator and admins."""

        async def tell(profile_id: str) -> None:
            for text_id, values, buttons in said:
                await task.notify(
                    conn,
                    profile_id,
                    text_id,
                    record=about.heading,
                    supplier=about.name,
                    buttons=buttons,
                    **values,
                )

        recipients = (about.request.created_by, *self._admins())
        await notices.send_notice(task.settings, "reply", recipients, tell)

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Back to "Borrador" and CP-085 to who sent and who created (R-Q76, E-D371).

        A follow-up that bounces only says so (CP-194): the request stays as it is.

        Only the first report of a send counts: a later one must not take back a request that was
        sent again.
        """
        if (about := await _about(task, conn, send.record)) is None:
            return
        request = about.request
        ours = await store.people_emails(conn)
        failed = [address for address in send.failed_to if address not in ours]
        copy_only = bool(send.failed_to) and not failed
        if copy_only or await mail_records.has_bounced(conn, send.send_id):
            return
        buttons: tuple[Button, ...] = (button("card", task.texts["CP-156"], request.id),)
        text_id = "CP-194"
        if _kind(send.record) == mail_records.REQUEST_MAIL:
            if not await mail_records.set_bounced(conn, request.id):
                return
            text_id = "CP-085"
            buttons = (
                button("addr", task.texts["CP-155"], request.id),
                *buttons,
                button("later", task.texts["CP-131"], request.id),
            )
        await mail_records.add_event(conn, request.id, "bounce", send.send_id)
        known = "" if about.supplier is None else about.supplier.quote_email or ""
        to = failed[0] if failed else known
        for profile_id in dict.fromkeys((send.sent_by, request.created_by)):
            await task.notify(
                conn,
                profile_id,
                text_id,
                record=about.heading,
                to=to,
                reason=task.texts["CP-520"],
                buttons=buttons,
            )
