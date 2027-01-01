"""What expenses asks of the company-mail list, without importing it (R-K2, R-G80).

Inbox implements :class:`MailDoor`; the composition code hands it to expenses, as it does ``containers``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from psycopg import AsyncConnection

type Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class MailRef:
    """A mail that is still on the list."""

    message_id: str
    #: The mailbox vouches for the sender (R-I7).
    verified: bool


class MailDoor(Protocol):
    """The listed mails, read and linked by their id on the list."""

    async def pending(self, conn: Conn, entry_id: int, *, lock: bool = False) -> MailRef | None:
        """Return the mail while it is on the list, else None; ``lock`` holds its row until the commit."""
        ...

    async def link(self, conn: Conn, entry_id: int, expense_id: int, number: str, *, by: str) -> None:
        """Take the mail off the list and record that this expense came from it (R-I11).

        Raises:
            LookupError: the mail is not pending: nothing is linked.
        """
        ...
