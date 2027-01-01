"""What expenses may ask of the mail list, behind its own port (R-G80)."""

from __future__ import annotations

from invoicebot.modules.expenses.api import MailRef
from invoicebot.modules.inbox import records
from invoicebot.modules.inbox.records import Conn

_LINK_SQL = """
    UPDATE inbox_mail SET state = 'linked', expense_id = %s, expense_number = %s, decided_at = now()
    WHERE id = %s AND state = 'pending'
"""


class _Door:
    async def pending(self, conn: Conn, entry_id: int) -> MailRef | None:
        """Return the mail while it is on the list."""
        entry = await records.get_open(conn, entry_id)
        return None if entry is None else MailRef(entry.message_id, entry.verified)

    async def link(self, conn: Conn, entry_id: int, expense_id: int, number: str) -> None:
        """Take the mail off the list as linked to the expense; a mail decided meanwhile is left as it is."""
        await conn.execute(_LINK_SQL, (expense_id, number, entry_id))


DOOR = _Door()
