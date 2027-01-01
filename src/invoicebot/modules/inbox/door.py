"""What expenses may ask of the mail list, behind its own port (R-G80)."""

from __future__ import annotations

from invoicebot.modules.expenses.api import MailRef
from invoicebot.modules.inbox import records
from invoicebot.modules.inbox.records import Conn


class _Door:
    async def pending(self, conn: Conn, entry_id: int, *, lock: bool = False) -> MailRef | None:
        """Return the mail while it is on the list; with ``lock``, only a pending one, its row held."""
        entry = await (records.lock_pending if lock else records.get_open)(conn, entry_id)
        return None if entry is None else MailRef(entry.message_id, entry.verified, entry.sender.lower())

    async def link(self, conn: Conn, entry_id: int, expense_id: int, number: str, *, by: str) -> None:
        """Take the mail off the list as linked to the expense, by the abroad-receipt button."""
        if not await records.link_pending(conn, entry_id, expense_id, number, by, via=records.VIA_ABROAD):
            raise LookupError("the mail is no longer pending")

    async def address_done(self, conn: Conn, entry_id: int) -> None:
        """Mark that the mail's address was dealt with."""
        await records.address_done(conn, entry_id)


DOOR = _Door()
