"""What expenses asks of the company-mail list, without importing it (R-K2, R-G80).

Inbox implements :class:`MailDoor`; the composition code hands it to expenses, as it does ``containers``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from psycopg import AsyncConnection

type Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class MailRef:
    """A mail that is still on the list."""

    message_id: str
    #: The mailbox vouches for the sender (R-I7).
    verified: bool
    #: The sender's address in lower case, or ``""`` when the mail names none (E-D894).
    sender: str = ""
    #: When the mail came in, for "only mail received after its address was listed" (E-D894); None if unknown.
    received_at: datetime | None = None
    #: The mail's To and Cc addresses in lower case; None when they were not kept (R-G81).
    recipients: tuple[str, ...] | None = None


class MailDoor(Protocol):
    """The listed mails, read and linked by their id on the list."""

    async def pending(self, conn: Conn, entry_id: int, *, lock: bool = False) -> MailRef | None:
        """Return the mail while it is on the list, else None; ``lock`` holds its row until the commit."""
        ...

    async def link(self, conn: Conn, entry_id: int, expense_id: int, number: str, *, by: str) -> None:
        """Take the mail off the list and record that this expense came from it (R-I11).

        The link is marked as made by the abroad-receipt button, so the pass can tell it from one by hand.

        Raises:
            LookupError: the mail is not pending: nothing is linked.
        """
        ...

    async def address_done(self, conn: Conn, entry_id: int) -> None:
        """Record that the address of a mail linked by :meth:`link` was listed or refused (E-D894)."""
        ...

    async def auto_done(self, conn: Conn, entry_id: int, state: str) -> None:
        """Record what the automatic registration did, ``asked`` or ``registered``; never decided twice."""
        ...

    async def auto_told(self, conn: Conn, entry_id: int, now: datetime) -> bool:
        """Note that the admin is told about this mail's doubt; False when its address told them today."""
        ...

    async def registered_mail(self, conn: Conn, expense_id: int) -> tuple[int, str] | None:
        """The id and sender address of the mail the automatic registration made this expense from; else None.

        The mail's row is held until the commit."""
        ...

    async def refuse(self, conn: Conn, entry_id: int, expense_id: int) -> bool:
        """Record that the admin annulled the expense the mail registered; it is never automatic again.

        The mail stays linked to the annulled expense. False when it is not the mail that expense came from.
        """
        ...

    async def reopen(self, conn: Conn, entry_id: int, expense_id: int) -> bool:
        """Put the mail back on the list, unlinked, for the admin to register by hand (R-G80).

        It is never automatic again. False when it is not the mail that expense came from.
        """
        ...
