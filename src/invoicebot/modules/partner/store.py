"""SQL for partner companies, addresses, operations, mail and the scope guard (R-PD1, R-PD2, R-PD11, R-PD12).

Every function takes the caller's connection and never commits; the caller owns the transaction.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]
EmailChecker = Callable[[Conn, str], Awaitable[bool]]

#: Refusal reason: the address is already on a partner company.
ON_COMPANY = "on_company"
#: Refusal reason: the injected checker says a customer card or forwarder list already holds it.
TAKEN = "taken"


@dataclass(frozen=True)
class Company:
    """A partner company with how many people and addresses it has."""

    id: int
    name: str
    active: bool
    people: int
    emails: int


@dataclass(frozen=True)
class Operation:
    """One partner operation of a company."""

    id: int
    number: str
    customer_id: int
    closed: bool
    company_id: int
    thread_id: str | None
    folder_id: str | None


@dataclass(frozen=True)
class Mail:
    """One partner mail row waiting to be filed and answered."""

    message_id: str
    thread_id: str | None
    company_id: int
    operation_id: int | None
    draft_id: str | None = None


@dataclass(frozen=True)
class MailRow:
    """A partner mail row with its state and the operation it was filed to, if any."""

    message_id: str
    thread_id: str | None
    company_id: int
    operation_id: int | None
    state: str
    done_at: datetime | None
    draft_id: str | None = None


@dataclass(frozen=True)
class PastQuote:
    """One quotation of a company's operations, with its current version's state and total."""

    id: int
    number: str
    customer_id: int
    currency: str
    total: Decimal
    state: str
    returned_note: str | None


def _normalize(address: str) -> str:
    return address.strip().lower()


async def create_company(conn: Conn, name: str) -> int:
    """Create an active partner company and return its id."""
    cur = await conn.execute("INSERT INTO partner_companies (name) VALUES (%s) RETURNING id", (name,))
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the inserted partner company vanished inside the transaction")
    return int(row[0])


_COMPANY_SELECT = """
    SELECT c.id, c.name, c.active,
           (SELECT count(*) FROM k_people p WHERE p.partner_company_id = c.id),
           (SELECT count(*) FROM partner_emails e WHERE e.company_id = c.id)
    FROM partner_companies c
"""


def _company(row: tuple[Any, ...]) -> Company:
    return Company(int(row[0]), str(row[1]), bool(row[2]), int(row[3]), int(row[4]))


async def list_companies(conn: Conn) -> list[Company]:
    """All partner companies, active first then by name, with their people and address counts (R-PD14)."""
    cur = await conn.execute(f"{_COMPANY_SELECT} ORDER BY c.active DESC, c.name, c.id")
    return [_company(row) for row in await cur.fetchall()]


async def get_company(conn: Conn, company_id: int) -> Company | None:
    """The company, active or not, with its people and address counts; ``None`` when absent (R-PD14)."""
    cur = await conn.execute(f"{_COMPANY_SELECT} WHERE c.id = %s", (company_id,))
    row = await cur.fetchone()
    return None if row is None else _company(row)


async def company_emails(conn: Conn, company_id: int) -> list[str]:
    """The company's addresses, sorted (R-PD14)."""
    cur = await conn.execute(
        "SELECT address FROM partner_emails WHERE company_id = %s ORDER BY address", (company_id,)
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def rename_company(conn: Conn, company_id: int, name: str) -> None:
    """Change a partner company's name."""
    await conn.execute("UPDATE partner_companies SET name = %s WHERE id = %s", (name, company_id))


async def deactivate_company(conn: Conn, company_id: int) -> None:
    """Deactivate a company, which ends its collaborators' access at once (R-PD12)."""
    await conn.execute("UPDATE partner_companies SET active = false WHERE id = %s", (company_id,))


async def add_email(conn: Conn, company_id: int, address: str, taken_elsewhere: EmailChecker) -> str | None:
    """Register a company address; ``None`` on success or the refusal reason (R-PD1).

    The address is stripped and lower-cased. ``taken_elsewhere`` is asked only when no partner
    company holds the address, and receives the normalized address.
    """
    normalized = _normalize(address)
    cur = await conn.execute("SELECT 1 FROM partner_emails WHERE lower(address) = %s LIMIT 1", (normalized,))
    if await cur.fetchone() is not None:
        return ON_COMPANY
    if await taken_elsewhere(conn, normalized):
        return TAKEN
    await conn.execute(
        "INSERT INTO partner_emails (company_id, address) VALUES (%s, %s)", (company_id, normalized)
    )
    return None


async def remove_email(conn: Conn, company_id: int, address: str) -> None:
    """Remove an address from a company; an address not on it is ignored."""
    await conn.execute(
        "DELETE FROM partner_emails WHERE company_id = %s AND lower(address) = %s",
        (company_id, _normalize(address)),
    )


async def set_person_company(conn: Conn, profile_id: str, company_id: int | None) -> None:
    """Give a person a partner company, or take it away with ``None``."""
    await conn.execute(
        "UPDATE k_people SET partner_company_id = %s WHERE profile_id = %s", (company_id, profile_id)
    )


async def company_of(conn: Conn, profile_id: str) -> int | None:
    """The id of the person's active company; ``None`` when absent, inactive or the company is (R-PD12)."""
    cur = await conn.execute(
        """
        SELECT c.id
        FROM k_people p
        JOIN partner_companies c ON c.id = p.partner_company_id
        WHERE p.profile_id = %s AND p.active AND c.active
        """,
        (profile_id,),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def create_operation(conn: Conn, company_id: int, customer_id: int) -> tuple[int, str]:
    """Create an operation numbered by the database and return ``(id, number)`` (R-PD2)."""
    cur = await conn.execute(
        "INSERT INTO partner_operations (company_id, customer_id) VALUES (%s, %s) RETURNING id, number",
        (company_id, customer_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the inserted partner operation vanished inside the transaction")
    return int(row[0]), str(row[1])


_OPERATION_SELECT = """
    SELECT id, number, customer_id, closed, company_id, thread_id, folder_id
    FROM partner_operations
"""

OPERATION_NUMBER = re.compile(r"OP-[0-9]{4}-[0-9]{3}")


def _operation(row: tuple[Any, ...]) -> Operation:
    return Operation(
        int(row[0]),
        str(row[1]),
        int(row[2]),
        bool(row[3]),
        int(row[4]),
        None if row[5] is None else str(row[5]),
        None if row[6] is None else str(row[6]),
    )


async def operations_of(conn: Conn, company_id: int, limit: int, offset: int) -> list[Operation]:
    """The company's operations, newest first, paged."""
    cur = await conn.execute(
        f"{_OPERATION_SELECT} WHERE company_id = %s ORDER BY id DESC LIMIT %s OFFSET %s",
        (company_id, limit, offset),
    )
    return [_operation(row) for row in await cur.fetchall()]


async def get_operation(conn: Conn, operation_id: int) -> Operation | None:
    """The operation with its thread and folder, or None when absent (R-PD10)."""
    cur = await conn.execute(f"{_OPERATION_SELECT} WHERE id = %s", (operation_id,))
    row = await cur.fetchone()
    return None if row is None else _operation(row)


async def set_thread(conn: Conn, operation_id: int, thread_id: str | None) -> None:
    """Store the operation's mail thread, or clear it with ``None`` (R-PD10)."""
    await conn.execute(
        "UPDATE partner_operations SET thread_id = %s WHERE id = %s", (thread_id, operation_id)
    )


async def set_folder(conn: Conn, operation_id: int, folder_id: str) -> None:
    """Store the operation's Drive folder id (R-PD11)."""
    await conn.execute(
        "UPDATE partner_operations SET folder_id = %s WHERE id = %s", (folder_id, operation_id)
    )


async def operation_by_number(conn: Conn, number: str) -> Operation | None:
    """The open operation with exactly that ``OP-YYYY-NNN`` number, else None (R-PD11)."""
    if OPERATION_NUMBER.fullmatch(number) is None:
        return None
    cur = await conn.execute(f"{_OPERATION_SELECT} WHERE number = %s AND NOT closed", (number,))
    row = await cur.fetchone()
    return None if row is None else _operation(row)


async def operation_by_thread(conn: Conn, thread_id: str) -> Operation | None:
    """The operation registered to that mail thread, else None (R-PD11)."""
    cur = await conn.execute(
        f"{_OPERATION_SELECT} WHERE thread_id = %s ORDER BY id DESC LIMIT 1", (thread_id,)
    )
    row = await cur.fetchone()
    return None if row is None else _operation(row)


async def operations_open(conn: Conn, company_id: int, limit: int, offset: int) -> list[Operation]:
    """The company's open operations, newest first, paged (R-PD11)."""
    cur = await conn.execute(
        f"{_OPERATION_SELECT} WHERE company_id = %s AND NOT closed ORDER BY id DESC LIMIT %s OFFSET %s",
        (company_id, limit, offset),
    )
    return [_operation(row) for row in await cur.fetchall()]


async def company_by_address(conn: Conn, address: str) -> Company | None:
    """The active company whose addresses hold ``address`` case-folded, else None (R-PD11)."""
    cur = await conn.execute(
        f"{_COMPANY_SELECT} JOIN partner_emails e ON e.company_id = c.id "
        "WHERE c.active AND lower(e.address) = %s LIMIT 1",
        (_normalize(address),),
    )
    row = await cur.fetchone()
    return None if row is None else _company(row)


async def operation_in_company(conn: Conn, operation_id: int, company_id: int) -> bool:
    """Whether the operation exists and belongs to the company (R-PD2)."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM partner_operations WHERE id = %s AND company_id = %s)",
        (operation_id, company_id),
    )
    row = await cur.fetchone()
    return bool(row is not None and row[0])


async def operation_customer(conn: Conn, operation_id: int, company_id: int) -> int | None:
    """The customer of an operation of the company, or None when it is absent or another company's (R-PD2)."""
    cur = await conn.execute(
        "SELECT customer_id FROM partner_operations WHERE id = %s AND company_id = %s",
        (operation_id, company_id),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


_QUOTE_SELECT = """
    SELECT q.id, q.number, q.customer_id, q.currency, v.total, v.state, v.returned_note
    FROM sales_quotes q
    JOIN partner_operations o ON o.id = q.operation_id
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
"""


def _past_quote(row: tuple[Any, ...]) -> PastQuote:
    return PastQuote(
        int(row[0]),
        str(row[1]),
        int(row[2]),
        str(row[3]),
        row[4],
        str(row[5]),
        None if row[6] is None else str(row[6]),
    )


async def past_quotes(conn: Conn, company_id: int, limit: int, offset: int) -> list[PastQuote]:
    """The quotations of any operation of the company, newest first, paged (R-PD5)."""
    cur = await conn.execute(
        f"{_QUOTE_SELECT} WHERE o.company_id = %s ORDER BY q.id DESC LIMIT %s OFFSET %s",
        (company_id, limit, offset),
    )
    return [_past_quote(row) for row in await cur.fetchall()]


async def company_quote(conn: Conn, quote_id: int, company_id: int) -> PastQuote | None:
    """The company's quotation with its current version's state and note, or None when foreign (R-PD2)."""
    cur = await conn.execute(
        f"{_QUOTE_SELECT} WHERE q.id = %s AND o.company_id = %s",
        (quote_id, company_id),
    )
    row = await cur.fetchone()
    return None if row is None else _past_quote(row)


async def quote_of_version(conn: Conn, version_id: int) -> int | None:
    """The quotation whose current version is ``version_id``, or None when stale or unknown (R-PD4)."""
    cur = await conn.execute(
        """
        SELECT q.id
        FROM sales_versions v
        JOIN sales_quotes q ON q.id = v.quote_id AND q.current_version = v.version
        WHERE v.id = %s
        """,
        (version_id,),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def quote_in_company(conn: Conn, quote_id: int, company_id: int) -> bool:
    """Whether the quotation hangs off an operation of the company (R-PD2)."""
    cur = await conn.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM sales_quotes q
            JOIN partner_operations o ON o.id = q.operation_id
            WHERE q.id = %s AND o.company_id = %s
        )
        """,
        (quote_id, company_id),
    )
    row = await cur.fetchone()
    return bool(row is not None and row[0])


async def mail_row(conn: Conn, message_id: str) -> MailRow | None:
    """The partner mail row with its state, or None when the message is unknown (R-PD11)."""
    cur = await conn.execute(
        """
        SELECT message_id, thread_id, company_id, operation_id, state, done_at, draft_id
        FROM partner_mail
        WHERE message_id = %s
        """,
        (message_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return MailRow(
        str(row[0]),
        None if row[1] is None else str(row[1]),
        int(row[2]),
        None if row[3] is None else int(row[3]),
        str(row[4]),
        row[5],
        None if row[6] is None else str(row[6]),
    )


async def hold_mail(conn: Conn, message_id: str, thread_id: str | None, company_id: int) -> None:
    """Store a held mail; a second call leaves the existing row untouched (R-PD11)."""
    await conn.execute(
        """
        INSERT INTO partner_mail (message_id, thread_id, company_id, state)
        VALUES (%s, %s, %s, 'held')
        ON CONFLICT (message_id) DO NOTHING
        """,
        (message_id, thread_id, company_id),
    )


async def file_mail(
    conn: Conn, message_id: str, thread_id: str | None, company_id: int, operation_id: int
) -> None:
    """File a mail to an operation, moving a held mail once and leaving ignored or done mail (R-PD11)."""
    await conn.execute(
        """
        INSERT INTO partner_mail (message_id, thread_id, company_id, operation_id, state)
        VALUES (%s, %s, %s, %s, 'filed')
        ON CONFLICT (message_id) DO UPDATE
        SET state = 'filed',
            operation_id = EXCLUDED.operation_id,
            thread_id = COALESCE(EXCLUDED.thread_id, partner_mail.thread_id)
        WHERE partner_mail.state = 'held' AND partner_mail.done_at IS NULL
        """,
        (message_id, thread_id, company_id, operation_id),
    )


async def ignore_mail(conn: Conn, message_id: str) -> None:
    """Mark a mail ignored without clearing ``done_at``; a second call changes nothing (R-PD11)."""
    await conn.execute(
        "UPDATE partner_mail SET state = 'ignored' WHERE message_id = %s AND state <> 'ignored'",
        (message_id,),
    )


async def mail_to_do(conn: Conn) -> list[Mail]:
    """The filed mail not yet done, oldest first (R-PD11)."""
    cur = await conn.execute(
        """
        SELECT message_id, thread_id, company_id, operation_id, draft_id
        FROM partner_mail
        WHERE state = 'filed' AND done_at IS NULL
        ORDER BY created_at, message_id
        """
    )
    return [
        Mail(
            str(row[0]),
            None if row[1] is None else str(row[1]),
            int(row[2]),
            None if row[3] is None else int(row[3]),
            None if row[4] is None else str(row[4]),
        )
        for row in await cur.fetchall()
    ]


async def set_mail_draft(conn: Conn, message_id: str, draft_id: str) -> None:
    """Store the Gmail draft of a partner mail so a retry replaces it (R-PD11)."""
    await conn.execute("UPDATE partner_mail SET draft_id = %s WHERE message_id = %s", (draft_id, message_id))


async def mark_done(conn: Conn, message_id: str) -> bool:
    """Stamp ``done_at`` once on a filed mail; return whether this call stamped it (R-PD11)."""
    cur = await conn.execute(
        "UPDATE partner_mail SET done_at = now() "
        "WHERE message_id = %s AND state = 'filed' AND done_at IS NULL",
        (message_id,),
    )
    return cur.rowcount > 0
