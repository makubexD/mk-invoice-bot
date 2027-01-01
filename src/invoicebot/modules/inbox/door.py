"""What expenses may ask of the mail list, behind its own port (R-G80)."""

from __future__ import annotations

from datetime import datetime

from invoicebot.modules.expenses.api import MailRef
from invoicebot.modules.inbox import records
from invoicebot.modules.inbox.records import Conn


class _Door:
    async def pending(self, conn: Conn, entry_id: int, *, lock: bool = False) -> MailRef | None:
        """Return the mail while it is on the list; with ``lock``, only a pending one, its row held."""
        entry = await (records.lock_pending if lock else records.get_open)(conn, entry_id)
        if entry is None:
            return None
        recipients = await records.recipients_of(conn, entry_id)
        return MailRef(entry.message_id, entry.verified, entry.sender.lower(), entry.received_at, recipients)

    async def link(self, conn: Conn, entry_id: int, expense_id: int, number: str, *, by: str) -> None:
        """Take the mail off the list as linked to the expense, by the abroad-receipt button."""
        if not await records.link_pending(conn, entry_id, expense_id, number, by, via=records.VIA_ABROAD):
            raise LookupError("the mail is no longer pending")

    async def address_done(self, conn: Conn, entry_id: int) -> None:
        """Mark that the mail's address was dealt with."""
        await records.address_done(conn, entry_id)

    async def auto_done(self, conn: Conn, entry_id: int, state: str) -> None:
        """Mark what the automatic registration did with the mail."""
        await records.auto_done(conn, entry_id, state)

    async def auto_told(self, conn: Conn, entry_id: int, now: datetime) -> bool:
        """Whether the admin may be told about this mail's doubt now (one per address a day)."""
        return await records.auto_told(conn, entry_id, now)

    async def registered_mail(self, conn: Conn, expense_id: int) -> tuple[int, str] | None:
        """The mail the automatic registration made this expense from."""
        return await records.registered_mail(conn, expense_id)

    async def refuse(self, conn: Conn, entry_id: int, expense_id: int) -> bool:
        """Mark the mail as refused: its expense was annulled."""
        return await records.refuse(conn, entry_id, expense_id)

    async def reopen(self, conn: Conn, entry_id: int, expense_id: int) -> bool:
        """Put the mail back on the list, unlinked."""
        return await records.reopen(conn, entry_id, expense_id)


DOOR = _Door()
