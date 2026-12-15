"""The mail that is the module's: the forwarder's, and its operation's threads (R-E31).

Everything in a mail is untrusted. Nothing is linked by guess: a mail takes an operation by itself only
when a verified sender names that operation's booking, and otherwise a person is asked.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.shown import address as shown_address
from invoicebot.kernel.shown import line as unlinked
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import ids, mail_out, mail_text, records, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import button, mark
from invoicebot.modules.exports.screens_load import load_day
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.modules.sales import api as sales_api

logger = logging.getLogger(__name__)

#: A booking number written after the word: letters, digits and hyphens, with four digits or more.
_NAMED = re.compile(
    r"\bbooking\b(?:[\s:#.°º]|(?:confirmation|confirmed|number|nro|no|n|for|ref(?:erence)?|reservation|details?)(?![A-Za-z0-9]))*([A-Z0-9][A-Z0-9-]{4,24}[A-Z0-9])(?![A-Z0-9])",
    re.IGNORECASE,
)
_NAMED_DIGITS = 4
#: A shorter booking number is found in too much text to link by itself.
_LINKABLE_CHARS = 5
#: A WhatsApp list holds ten rows, and one is "Ninguna".
_ROWS_MAX = 9
#: The unanswered questions about one unverified sender: anyone can write a forwarder's address.
_UNVERIFIED_MAX = 3
_SUBJECT_MAX = 60
_FACT_MAX = 120
#: The offers one unverified forwarder mail may raise (question 40); the day's limit is a setting.
_UNVERIFIED_OFFERS_PER_MAIL = 2
#: A loading day and hour as a button carries them.
DAY_ARG = "%Y%m%d"
HOUR_ARG = "%H%M"
DATE_MARK_PREFIX = "m"

#: A text to send about a mail: its id, buttons and values.
type Offer = tuple[str, tuple[Button, ...], dict[str, object]]


def news(mail: ReadMail) -> str:
    """What the message itself says: its plain text, else its HTML's, without the older ones."""
    return mail_text.latest(mail.body or mail.html_text)


def unit_facts(mail: ReadMail) -> dict[str, unit.Value]:
    """The unit facts of the message: of :func:`news`, else of its HTML, whose table rows have colons."""
    return mail_text.unit_facts(news(mail)) or mail_text.unit_facts(mail_text.latest(mail.html_text))


def _written(mail: ReadMail) -> str:
    # Without the older messages quoted below: they name earlier bookings.
    return "\n".join((mail.subject, news(mail), *mail.attachment_names))


def _mentions(text: str, booking: str) -> bool:
    """Whether ``booking`` is written as a whole token, not inside a longer one."""
    chars = [c for c in booking if c.isalnum()]
    if len(chars) < _LINKABLE_CHARS:
        return False
    # A space, "/" or hyphen between two characters is optional on both sides: "MAEU 123-456" is "MAEU123456".
    written = "[ /-]?".join(re.escape(c) for c in chars)
    whole = rf"(?<![A-Za-z0-9]){written}(?![A-Za-z0-9])"
    return re.search(whole, text, re.IGNORECASE) is not None


def _booking_in(text: str) -> str | None:
    found = (m.group(1) for m in _NAMED.finditer(text))
    return next((b.upper() for b in found if sum(c.isdigit() for c in b) >= _NAMED_DIGITS), None)


def _has_files(mail: ReadMail) -> bool:
    # One too big to read may have files; the reading after the commit says so (R-E34).
    return bool(mail.attachment_names) or mail.oversized


async def link(
    conn: AsyncConnection[Any], by: By, operation: records.Operation, mail: records.MailRow
) -> None:
    """Give the asked mail's thread to the operation, and the booking shown if it had none."""
    await register_thread(conn, mail.thread_id, ids.NAME, str(operation.id))
    if mail.booking is not None and operation.booking is None:
        await records.update_operation(conn, by, operation, {"booking": mail.booking})
    await records.answer_mail(conn, by, mail.thread_id, operation.id)


def _at(hour: time | None) -> str:
    return f", {hour:%H:%M} h" if hour else ""


async def _loading_offer(
    task: TaskContext, operation: records.Operation, mail: ReadMail, text: str
) -> Offer | None:
    """EM-072 or EM-073 for a day the operation does not have; None when it says nothing new."""
    if (found := mail_text.loading(text)) is None:
        return None
    today = mail.received.astimezone(ZoneInfo(task.timezone)).date()
    if (day := load_day(f"{found.day}/{found.month}", today)) is None:
        return None
    old, kept = operation.load_date, operation.load_time
    if day == old and found.hour in (None, kept):
        return None
    arg = f"{operation.id}_{day:{DAY_ARG}}" + (f"_{found.hour:{HOUR_ARG}}" if found.hour else "")
    arg += f"_{DATE_MARK_PREFIX}{date_mark(old, kept)}"
    words = task.texts
    buttons: tuple[Button, ...]
    if old is None or (day == old and kept is None):
        buttons = (
            button("mdate", words["EM-101"], arg),
            button("edit", words["EM-151"], f"{operation.id}_date"),
        )
        return "EM-072", buttons, {"date": shown_date(task.settings, day), "hour": _at(found.hour)}
    buttons = (
        button("mdate", words["EM-149"], arg),
        button("open", words["EM-150"], operation.id),
    )
    was = f"{shown_date(task.settings, old)}{_at(kept)}"
    now = f"{shown_date(task.settings, day)}{_at(found.hour or kept)}"
    return "EM-073", buttons, {"old": was, "new": now}


def date_mark(day: date | None, hour: time | None) -> str:
    """Of the load date as noted, so an offer's "Confirmar" or "Actualizar" resets nothing set after it."""
    return mark(f"{day}_{hour}")


def unit_mark(noted: records.Unit | None) -> str:
    """Of the unit as noted, so a mail's "Correcto" confirms nothing noted after its offer."""
    return mark(repr([getattr(noted, name, None) for name in unit.names() if name not in unit.EXTRAS]))


def _fact(name: str, value: unit.Value) -> str:
    """One fact for chat; a text fact is also cleaned of marks and dots (``unit.read`` refused links)."""
    if isinstance(value, str):
        value = unlinked(value, _FACT_MAX)
    return unit.line(name, value)


async def _unit_offer(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    mail: ReadMail,
) -> Offer | None:
    """EM-019 with what the mail says of the unit, unless it is all noted already."""
    read = unit_facts(mail)
    noted = await records.get_unit(conn, operation.id)
    if all(name in unit.EXTRAS or getattr(noted, name, None) == value for name, value in read.items()):
        return None
    shown = "\n".join(_fact(name, read[name]) for name in unit.names() if name in read)
    buttons = (
        button("munit", task.texts["EM-123"], f"{operation.id}_{mail.id}_{unit_mark(noted)}"),
        button("unit", task.texts["EM-124"], operation.id),
    )
    return "EM-019", buttons, {"unit": shown}


async def _within_limits(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    mail: ReadMail,
    found: list[Offer],
    daily_cap: int,
) -> list[Offer]:
    """What an unverified mail may offer: a few, and the day's few (question 40); a verified one all."""
    if mail.verified:
        return found
    left = max(daily_cap - await records.offers_today(conn, task.timezone), 0)
    kept = found[: min(_UNVERIFIED_OFFERS_PER_MAIL, left)]
    await records.count_offers(conn, mail.id, len(kept))
    if len(kept) < len(found):
        logger.warning("exports mail %s: %d of %d offers kept, unverified", mail.id, len(kept), len(found))
    if kept and len(kept) == left:
        for person in sorted(await task.holders(conn, ids.AREA)):
            await task.notify(conn, person, "EM-614", record=operation.number, count=daily_cap)
    return kept


async def offer(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    mail: ReadMail,
    daily_cap: int,
) -> None:
    """Tell what the forwarder's mail says; nothing changes until a tap (R-E34)."""
    text = news(mail)
    offers = [
        await _loading_offer(task, operation, mail, text),
        await _unit_offer(task, conn, operation, mail),
    ]
    if mail_text.inspection(text):
        seals = (
            button("seal", task.texts["EM-114"], operation.id),
            button("open", task.texts["EM-156"], operation.id),
        )
        offers.append(("EM-074", seals, {}))
    found = await _within_limits(
        task, conn, operation, mail, [offer for offer in offers if offer is not None], daily_cap
    )
    if not found:
        return
    for person in sorted(await task.holders(conn, ids.AREA)):
        if not mail.verified:
            await task.notify(conn, person, "EM-081", record=operation.number)
        for text_id, buttons, values in found:
            await task.notify(conn, person, text_id, record=operation.number, buttons=buttons, **values)


@dataclass(frozen=True)
class ExportsMail:
    """What exports does about mail: takes the forwarder's and asks whose it is."""

    settings: LiveSection[ExportsSettings]

    async def claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Take a forwarder's mail; an address on a customer card is the customer's (R-E31)."""
        if mail.sender not in self.settings.current.forwarders:
            return False
        if await catalog_api.customers_by_email(conn, frozenset({"admin"}), mail.sender):
            return False
        text = _written(mail)
        operations = await records.open_operations(conn)
        named = [o for o in operations if o.booking and _mentions(text, o.booking)]
        if await records.thread_waits(conn, mail.thread_id):
            # Held for the answer, so what it says and carries is not lost.
            await records.add_mail(conn, records.MailRow(mail.id, mail.thread_id, "ask"))
        elif len(named) == 1 and mail.verified:
            await register_thread(conn, mail.thread_id, ids.NAME, str(named[0].id))
            await self._take(task, conn, named[0], mail)
        elif not await records.thread_asked(conn, mail.thread_id):
            waiting = [*named, *(o for o in operations if o.booking is None)]
            await _ask(task, conn, mail, waiting[:_ROWS_MAX])
        return True

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """A message in an open operation's thread: the forwarder's or the customer's (R-E34, R-E35)."""
        if record.split(":")[1:2] == [mail_out.NOTICE]:
            return  # the supplier's thread: never the booking one, whoever writes in it (R-E33)
        operation = await records.get_operation(conn, mail_out.operation_of(record))
        if operation is None or operation.state != "open":
            return
        if mail.sender in self.settings.current.forwarders:
            await self._take(task, conn, operation, mail)
        elif _has_files(mail) and await _is_customers(conn, operation, mail.sender):
            row = records.MailRow(mail.id, mail.thread_id, "receipt", operation.id)
            await records.add_mail(conn, row)

    async def _take(
        self, task: TaskContext, conn: AsyncConnection[Any], operation: records.Operation, mail: ReadMail
    ) -> None:
        """Offer what the forwarder's text says now; its files are read after the commit."""
        kind: Literal["files", "linked"] = "files" if _has_files(mail) else "linked"
        await records.add_mail(conn, records.MailRow(mail.id, mail.thread_id, kind, operation.id))
        await offer(task, conn, operation, mail, self.settings.current.unverified_offers_per_day)

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """A reply left (R-E32)."""
        await mail_out.sent(task, conn, send)

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """A reply did not leave (R-E32)."""
        await mail_out.not_delivered(task, conn, send)

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """A reply came back (R-E32)."""
        await mail_out.bounced(task, conn, send, self.settings.current.forwarders)


async def _is_customers(conn: AsyncConnection[Any], operation: records.Operation, sender: str) -> bool:
    found = await catalog_api.customers_by_email(conn, frozenset({"admin"}), sender)
    return any(address.customer.id == operation.customer_id for address in found)


async def _ask(
    task: TaskContext,
    conn: AsyncConnection[Any],
    mail: ReadMail,
    waiting: Sequence[records.Operation],
) -> None:
    """EM-070 with the operations, or EM-071 to the admin with the quotations that have none.

    An unverified sender past the limit is not asked about nor recorded, so a later mail of the
    thread may be (E-D485).
    """
    booking = _booking_in(_written(mail))
    shown = booking or unlinked(mail.subject, _SUBJECT_MAX)
    values: dict[str, Any] = {"booking": shown}
    rows: list[Button]
    if waiting:
        text_id, area = "EM-070", ids.AREA
        values["sender"] = shown_address(mail.sender)
        rows = [button("mlink", o.number, f"{mail.id}_{o.id}") for o in waiting]
    else:
        text_id, area = "EM-071", "admin"
        sales = [s for s in await sales_api.accepted_sales(conn) if s.agreed_version is None]
        rows = [button("mnew", s.number, f"{mail.id}_{s.id}") for s in sales[:_ROWS_MAX]]
    if not rows:
        return
    doubted = None if mail.verified else mail.sender
    open_ones = 0 if doubted is None else await records.unverified_asks(conn, doubted)
    if open_ones >= _UNVERIFIED_MAX:
        logger.warning("exports mail %s: not asked about, too many unverified questions", mail.id)
        return
    asked = records.MailRow(mail.id, mail.thread_id, "ask", booking=booking, unverified_from=doubted)
    await records.add_mail(conn, asked)
    last = doubted is not None and open_ones + 1 == _UNVERIFIED_MAX
    buttons = (*rows, button("mnone", task.texts["EM-148"], mail.id))
    for person in sorted(await task.holders(conn, area)):
        if not mail.verified:
            await task.notify(conn, person, "EM-081")
        await task.notify(conn, person, text_id, buttons=buttons, **values)
        if last:
            await task.notify(
                conn, person, "EM-089", count=_UNVERIFIED_MAX, sender=shown_address(mail.sender)
            )
