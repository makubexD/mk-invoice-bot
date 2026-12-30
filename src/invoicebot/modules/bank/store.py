"""SQL for ``bank_statements`` (R-G33), ``bank_closed_months`` (R-G46) and statement mails (R-G50).

Every function takes the caller's connection and never commits; the caller owns the transaction.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.kernel.store import LOCK_SQL
from invoicebot.modules.bank import lines

Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class StatementRow:
    """One ``bank_statements`` row; a total is ``None`` when the statement's totals were unreadable."""

    id: int
    account_code: str
    year: int
    month: int
    file_id: str
    file_name: str
    total_in: Decimal | None
    total_out: Decimal | None
    closing_balance: Decimal | None
    filed_by: str
    filed_at: datetime


_COLUMNS = ", ".join(field.name for field in fields(StatementRow))


def _row(values: tuple[Any, ...]) -> StatementRow:
    return StatementRow(*values)


async def filed_months(conn: Conn, codes: list[str]) -> dict[str, set[tuple[int, int]]]:
    """The ``(year, month)`` pairs filed for each of ``codes``; a code with none maps to an empty set."""
    filed: dict[str, set[tuple[int, int]]] = {code: set() for code in codes}
    cur = await conn.execute(
        "SELECT account_code, year, month FROM bank_statements WHERE account_code = ANY(%s)", (codes,)
    )
    for code, year, month in await cur.fetchall():
        filed[code].add((year, month))
    return filed


async def close_months(conn: Conn, code: str, months: Iterable[tuple[int, int]], person: str) -> None:
    """Close each ``(year, month)`` for ``code`` without a statement; an already closed month stays as is."""
    for year, month in months:
        await conn.execute(
            """
            INSERT INTO bank_closed_months (account_code, year, month, closed_by)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (account_code, year, month) DO NOTHING
            """,
            (code, year, month, person),
        )


async def closed_months(conn: Conn) -> set[tuple[str, int, int]]:
    """The closed months with no ``bank_statements`` row, as ``(code, year, month)``."""
    cur = await conn.execute(
        """
        SELECT c.account_code, c.year, c.month
        FROM bank_closed_months c
        WHERE NOT EXISTS (
            SELECT 1 FROM bank_statements s
            WHERE s.account_code = c.account_code AND s.year = c.year AND s.month = c.month
        )
        """
    )
    return {(code, year, month) for code, year, month in await cur.fetchall()}


async def lock_month(conn: Conn, code: str, year: int, month: int) -> None:
    """Hold this account's month until the transaction ends, so two senders cannot both file it (R-G33)."""
    await conn.execute(LOCK_SQL, (f"bank:{code}:{year}-{month:02d}",))


async def get_statement(conn: Conn, code: str, year: int, month: int) -> StatementRow | None:
    """The statement filed for ``code`` in that month, or ``None``."""
    cur = await conn.execute(
        f"SELECT {_COLUMNS} FROM bank_statements WHERE account_code = %s AND year = %s AND month = %s",  # noqa: S608  # nosec B608  # fixed column list
        (code, year, month),
    )
    found = await cur.fetchone()
    return None if found is None else _row(found)


async def statements_of_month(conn: Conn, year: int, month: int) -> dict[str, StatementRow]:
    """Every statement filed for one month, by account code."""
    cur = await conn.execute(
        f"SELECT {_COLUMNS} FROM bank_statements WHERE year = %s AND month = %s",  # noqa: S608  # nosec B608  # fixed column list
        (year, month),
    )
    return {row.account_code: row for row in map(_row, await cur.fetchall())}


async def record_statement(  # noqa: PLR0913 - one argument per column of the row
    conn: Conn,
    *,
    account_code: str,
    year: int,
    month: int,
    file_id: str,
    file_name: str,
    total_in: Decimal | None,
    total_out: Decimal | None,
    closing_balance: Decimal | None,
    filed_by: str,
) -> StatementRow:
    """File a statement; when the month already has one, return that row and change nothing.

    ``filed_at`` is the database clock.
    """
    cur = await conn.execute(
        f"""
        INSERT INTO bank_statements
            (account_code, year, month, file_id, file_name,
             total_in, total_out, closing_balance, filed_by, filed_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (account_code, year, month) DO NOTHING
        RETURNING {_COLUMNS}
        """,  # noqa: S608  # nosec B608  # fixed column list
        (account_code, year, month, file_id, file_name, total_in, total_out, closing_balance, filed_by),
    )
    inserted = await cur.fetchone()
    if inserted is not None:
        return _row(inserted)
    existing = await get_statement(conn, account_code, year, month)
    if existing is None:
        raise RuntimeError("the conflicting statement row vanished inside the transaction")
    return existing


async def lines_read(conn: Conn, account_code: str, year: int, month: int) -> bool:
    """Whether the statement for that month has had its movement lines read (R-G42); no row is false."""
    cur = await conn.execute(
        "SELECT lines_read_at IS NOT NULL FROM bank_statements "
        "WHERE account_code = %s AND year = %s AND month = %s",
        (account_code, year, month),
    )
    row = await cur.fetchone()
    return False if row is None else bool(row[0])


@dataclass(frozen=True)
class UnreadStatement:
    """One filed statement whose movement lines were not read and not marked failed (R-G42)."""

    account_code: str
    year: int
    month: int
    file_id: str
    file_name: str


async def unread_statements(conn: Conn) -> list[UnreadStatement]:
    """The filed statements with neither read nor failed lines, ordered by account, year and month (R-G42)."""
    cur = await conn.execute(
        """
        SELECT account_code, year, month, file_id, file_name FROM bank_statements
        WHERE lines_read_at IS NULL AND lines_failed_at IS NULL
        ORDER BY account_code, year, month
        """
    )
    return [UnreadStatement(*values) for values in await cur.fetchall()]


async def mark_lines_failed(conn: Conn, code: str, year: int, month: int) -> bool:
    """Mark a statement whose saved copy cannot be read, unless its lines were read or it was marked (R-G42).

    Returns True when it marked the row. Never commits.
    """
    cur = await conn.execute(
        """
        UPDATE bank_statements
        SET lines_failed_at = now()
        WHERE account_code = %s AND year = %s AND month = %s
          AND lines_read_at IS NULL AND lines_failed_at IS NULL
        """,
        (code, year, month),
    )
    return cur.rowcount == 1


async def save_lines(conn: Conn, account_code: str, year: int, month: int, read: lines.Read) -> bool:
    """Store ``read``'s lines and totals on a statement whose lines were never read (R-G42).

    Returns False and inserts nothing when the statement is missing or already read. Never commits.
    """
    cur = await conn.execute(
        """
        UPDATE bank_statements
        SET lines_read_at = now(), total_in = %s, total_out = %s, closing_balance = %s
        WHERE account_code = %s AND year = %s AND month = %s AND lines_read_at IS NULL
        """,
        (read.total_in, read.total_out, read.closing, account_code, year, month),
    )
    if cur.rowcount == 0:
        return False
    async with conn.cursor() as line_cur:
        await line_cur.executemany(
            """
            INSERT INTO bank_lines
                (account_code, year, month, nn, day, description, direction, amount)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (account_code, year, month, nn, line.day, line.description, line.direction, line.amount)
                for nn, line in enumerate(read.lines, start=1)
            ],
        )
    return True


@dataclass(frozen=True)
class StatementLine:
    """One stored movement line, as read from the statement."""

    nn: int
    day: date
    description: str
    direction: lines.Direction
    amount: Decimal


async def unmatched_statements(conn: Conn) -> list[tuple[str, int, int]]:
    """Statements whose lines were read and never matched, as ``(account_code, year, month)``."""
    cur = await conn.execute(
        """
        SELECT account_code, year, month FROM bank_statements
        WHERE lines_read_at IS NOT NULL AND matched_at IS NULL
        ORDER BY year, month, account_code
        """
    )
    return [(code, year, month) for code, year, month in await cur.fetchall()]


async def statement_lines(conn: Conn, code: str, year: int, month: int) -> list[StatementLine]:
    """The stored lines of one statement, ordered by ``nn``."""
    cur = await conn.execute(
        """
        SELECT nn, day, description, direction, amount FROM bank_lines
        WHERE account_code = %s AND year = %s AND month = %s
        ORDER BY nn
        """,
        (code, year, month),
    )
    return [StatementLine(*values) for values in await cur.fetchall()]


async def linked_rows(conn: Conn) -> set[int]:
    """The book row ids that any bank line holds, linked or asked (R-G43, R-G44)."""
    cur = await conn.execute(
        """
        SELECT book_row_id FROM bank_lines WHERE book_row_id IS NOT NULL
        UNION
        SELECT asked_row_id FROM bank_lines WHERE asked_row_id IS NOT NULL
        """
    )
    return {row_id for (row_id,) in await cur.fetchall()}


async def linked_lines(conn: Conn) -> list[tuple[str, int, Decimal]]:
    """The matched, unanswered bank lines as ``(account_code, book_row_id, amount)``."""
    cur = await conn.execute(
        "SELECT account_code, book_row_id, amount FROM bank_lines "
        "WHERE book_row_id IS NOT NULL AND answer IS NULL "
        "ORDER BY account_code, year, month, nn"
    )
    return [(code, int(book_row_id), amount) for code, book_row_id, amount in await cur.fetchall()]


@dataclass(frozen=True)
class StatementDifference:
    """An open difference question: the asked line and the book row it was paired with (R-G44)."""

    line: StatementLine
    row_id: int


async def open_difference(
    conn: Conn, code: str, year: int, month: int, nn: int
) -> StatementDifference | None:
    """The unanswered difference question of one line, or ``None`` (R-G44)."""
    cur = await conn.execute(
        """
        SELECT nn, day, description, direction, amount, asked_row_id FROM bank_lines
        WHERE account_code = %s AND year = %s AND month = %s AND nn = %s
          AND answer IS NULL AND asked_row_id IS NOT NULL
        """,
        (code, year, month, nn),
    )
    found = await cur.fetchone()
    if found is None:
        return None
    return StatementDifference(StatementLine(*found[:5]), found[5])


async def answer_difference(
    conn: Conn, code: str, year: int, month: int, nn: int, answer: Literal["keep", "fix", "gone"]
) -> bool:
    """Store the answer to an open difference question and link its row, except when ``gone`` (R-G44).

    Returns False and changes nothing when the line has no open question. Never commits.
    """
    cur = await conn.execute(
        """
        UPDATE bank_lines
        SET answer = %s,
            book_row_id = CASE %s::text WHEN 'gone' THEN NULL ELSE asked_row_id END
        WHERE account_code = %s AND year = %s AND month = %s AND nn = %s
          AND answer IS NULL AND asked_row_id IS NOT NULL
        """,
        (answer, answer, code, year, month, nn),
    )
    return cur.rowcount == 1


#: What identifies one bank line across functions: account code, year, month and line number (R-G45).
type LineKey = tuple[str, int, int, int]
#: The answers a person can give an unknown line (R-G45).
type Answer = Literal["exchange", "exchange_own", "loan", "other", "expense", "sale", "later"]

# The month-done check also reads this set of open answers (R-9.16).
OPEN_ANSWERS = ("later", "expense", "sale", "gone")
_REMEMBERED = ("exchange", "exchange_own", "loan", "other")
_OPEN = "l.book_row_id IS NULL AND (l.answer IS NULL OR l.answer = ANY(%s))"
_ANSWERABLE = _OPEN + " AND (l.answer IS NOT NULL OR l.asked_row_id IS NULL)"
_OPEN_COLUMNS = (
    "l.account_code, l.year, l.month, l.nn, l.day, l.description, l.direction, l.amount, "
    "l.answer, l.asked_at IS NOT NULL, l.asked_row_id"
)
_MATCHED_FROM = (
    "FROM bank_lines AS l JOIN bank_statements AS s "
    "ON s.account_code = l.account_code AND s.year = l.year AND s.month = l.month"
)
_OPEN_SELECT = (
    "SELECT "
    + _OPEN_COLUMNS
    + " "
    + _MATCHED_FROM
    + " WHERE s.matched_at IS NOT NULL AND "
    + _OPEN
    + " ORDER BY l.year, l.month, l.account_code, l.nn"
)
_ONE_SELECT = (
    "SELECT "
    + _OPEN_COLUMNS
    + " "
    + _MATCHED_FROM
    + " WHERE s.matched_at IS NOT NULL AND "
    + _ANSWERABLE
    + " AND l.account_code = %s AND l.year = %s AND l.month = %s AND l.nn = %s"
)
#: The row is held by no other line, linked or asked; ``%s`` is the row id, twice (R-G45, E-D824).
_ROW_FREE = (
    " AND NOT EXISTS (SELECT 1 FROM bank_lines AS o WHERE (o.book_row_id = %s OR o.asked_row_id = %s) "
    "AND (o.account_code, o.year, o.month, o.nn) IS DISTINCT FROM (l.account_code, l.year, l.month, l.nn))"
)
_ANSWER_LINE_NO_ROW_SQL = (
    "UPDATE bank_lines AS l SET answer = %s, counterpart = %s, book_row_id = %s "  # noqa: S608  # nosec B608  # fixed text above
    "WHERE l.account_code = %s AND l.year = %s AND l.month = %s AND l.nn = %s AND " + _ANSWERABLE
)
_ANSWER_LINE_SQL = _ANSWER_LINE_NO_ROW_SQL + _ROW_FREE
_LINK_LINE_SQL = (
    "UPDATE bank_lines AS l SET book_row_id = %s "  # noqa: S608  # nosec B608  # fixed text above
    "WHERE l.account_code = %s AND l.year = %s AND l.month = %s AND l.nn = %s AND " + _ANSWERABLE + _ROW_FREE
)
_ROW_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(%s))"


async def _lock_row(conn: Conn, row_id: int) -> None:
    """Serialise writers that give one book row to a bank line until the transaction ends (R-G45).

    Under READ COMMITTED two updates of different lines cannot see each other's uncommitted link, so the
    free-row guard alone is not race-free: the second writer waits here, then its statement sees the first.
    A caller that locks several rows takes them in ascending order, so two such callers never deadlock.
    """
    await conn.execute(_ROW_LOCK_SQL, (f"bank-line-row:{row_id}",))


@dataclass(frozen=True)
class OpenLine:
    """One line awaiting an unknown-line answer, with its open difference question if any (R-G45)."""

    code: str
    year: int
    month: int
    line: StatementLine
    answer: str | None
    asked: bool
    difference_row: int | None


def _open_line(values: tuple[Any, ...]) -> OpenLine:
    code, year, month, nn, day, description, direction, amount, answer, asked, asked_row_id = values
    difference_row = asked_row_id if answer is None else None
    return OpenLine(
        code,
        year,
        month,
        StatementLine(nn, day, description, direction, amount),
        answer,
        asked,
        difference_row,
    )


async def open_lines(conn: Conn) -> list[OpenLine]:
    """The open lines of matched statements, oldest statement first (R-G45)."""
    cur = await conn.execute(_OPEN_SELECT, (list(OPEN_ANSWERS),))
    return [_open_line(values) for values in await cur.fetchall()]


async def open_line(conn: Conn, key: LineKey) -> OpenLine | None:
    """The line of ``key`` when it can be answered, or ``None`` (R-G45).

    An unanswered difference question is not open here.
    """
    code, year, month, nn = key
    cur = await conn.execute(_ONE_SELECT, (list(OPEN_ANSWERS), code, year, month, nn))
    found = await cur.fetchone()
    return None if found is None else _open_line(found)


async def skip_lines(conn: Conn, keys: Iterable[LineKey]) -> None:
    """Mark unanswered lines as ``skip``; a line already answered keeps its answer (R-G45)."""
    async with conn.cursor() as cur:
        await cur.executemany(
            """
            UPDATE bank_lines AS l SET answer = 'skip'
            WHERE l.account_code = %s AND l.year = %s AND l.month = %s AND l.nn = %s
              AND l.book_row_id IS NULL
              AND ((l.answer IS NULL AND l.asked_row_id IS NULL) OR l.answer = 'gone')
            """,
            list(keys),
        )


async def mark_asked(conn: Conn, key: LineKey) -> None:
    """Stamp when the line's unknown-line question was sent (R-G45)."""
    code, year, month, nn = key
    await conn.execute(
        "UPDATE bank_lines SET asked_at = now() "
        "WHERE account_code = %s AND year = %s AND month = %s AND nn = %s",
        (code, year, month, nn),
    )


async def answer_line(
    conn: Conn,
    key: LineKey,
    answer: Answer,
    counterpart: str | None = None,
    row_id: int | None = None,
) -> bool:
    """Store an unknown-line answer, its counterpart and linked row (R-G45).

    Returns False and changes nothing when the line is linked or its difference question is unanswered.
    Never commits.
    """
    code, year, month, nn = key
    if row_id is None:
        cur = await conn.execute(
            _ANSWER_LINE_NO_ROW_SQL,
            (answer, counterpart, row_id, code, year, month, nn, list(OPEN_ANSWERS)),
        )
        return cur.rowcount == 1
    await _lock_row(conn, row_id)
    cur = await conn.execute(
        _ANSWER_LINE_SQL,
        (answer, counterpart, row_id, code, year, month, nn, list(OPEN_ANSWERS), row_id, row_id),
    )
    return cur.rowcount == 1


async def link_line(conn: Conn, key: LineKey, row_id: int) -> bool:
    """Link an open line to a book row found later (R-G45); False changes nothing.

    Also False when another line already holds the row, linked or asked (E-D824). Never commits.
    """
    code, year, month, nn = key
    await _lock_row(conn, row_id)
    cur = await conn.execute(
        _LINK_LINE_SQL,
        (row_id, code, year, month, nn, list(OPEN_ANSWERS), row_id, row_id),
    )
    return cur.rowcount == 1


async def freeable_lines(
    conn: Conn, row_ids: Sequence[int], codes: Sequence[str]
) -> list[tuple[LineKey, StatementLine]]:
    """The lines of accounts ``codes`` linked to gone ``row_ids`` that may be freed (E-D865).

    Only a line with no answer or an open answer qualifies; any other answer keeps its link. The
    caller still picks which of them to free (an ITF or fee line stays linked).
    """
    cur = await conn.execute(
        "SELECT account_code, year, month, nn, day, description, direction, amount FROM bank_lines "
        "WHERE book_row_id = ANY(%s) AND account_code = ANY(%s) "
        "AND (answer IS NULL OR answer = ANY(%s))",
        (list(row_ids), list(codes), list(OPEN_ANSWERS)),
    )
    return [
        ((code, year, month, nn), StatementLine(nn, day, description, direction, amount))
        for code, year, month, nn, day, description, direction, amount in await cur.fetchall()
    ]


async def release_links(conn: Conn, keys: Iterable[LineKey]) -> None:
    """Free the lines of ``keys``: no row, no sent question; the answer stays (E-D865). Never commits."""
    async with conn.cursor() as cur:
        await cur.executemany(
            "UPDATE bank_lines SET book_row_id = NULL, asked_at = NULL "
            "WHERE account_code = %s AND year = %s AND month = %s AND nn = %s "
            "AND book_row_id IS NOT NULL AND (answer IS NULL OR answer = ANY(%s))",
            [(*key, list(OPEN_ANSWERS)) for key in keys],
        )


async def unlink_line(conn: Conn, key: LineKey, row_id: int) -> bool:
    """Remove the link of a sale line to ``row_id`` (E-D824); False changes nothing, never commits."""
    code, year, month, nn = key
    cur = await conn.execute(
        """
        UPDATE bank_lines SET book_row_id = NULL
        WHERE account_code = %s AND year = %s AND month = %s AND nn = %s
          AND book_row_id = %s AND answer = 'sale'
        """,
        (code, year, month, nn, row_id),
    )
    return cur.rowcount == 1


async def answered_lines(conn: Conn) -> list[tuple[str, str, str, str | None]]:
    """The remembered answers, latest statement and line first (R-G45)."""
    cur = await conn.execute(
        """
        SELECT direction, description, answer, counterpart FROM bank_lines
        WHERE answer = ANY(%s)
        ORDER BY year DESC, month DESC, account_code DESC, nn DESC
        """,
        (list(_REMEMBERED),),
    )
    return [
        (direction, description, answer, counterpart)
        for direction, description, answer, counterpart in await cur.fetchall()
    ]


async def matched_months(conn: Conn) -> set[tuple[str, int, int]]:
    """The statements already matched, as ``(account_code, year, month)``."""
    cur = await conn.execute(
        "SELECT account_code, year, month FROM bank_statements WHERE matched_at IS NOT NULL"
    )
    return {(code, year, month) for code, year, month in await cur.fetchall()}


async def save_matches(
    conn: Conn,
    code: str,
    year: int,
    month: int,
    links: Mapping[int, int],
    asks: Mapping[int, int] | None = None,
) -> bool:
    """Link each ``nn`` to its book row id, store ``asks`` and stamp ``matched_at``; never commits.

    ``asks`` maps each differing line's ``nn`` to the row id its question names. Returns False and changes
    nothing when the statement is missing, already matched, or a row it names is now held by a line of
    another statement (a pick got there first; the next run matches again).
    """
    wanted = sorted({*links.values(), *(asks or {}).values()})
    for row_id in wanted:
        await _lock_row(conn, row_id)
    if wanted:
        taken = await conn.execute(
            "SELECT 1 FROM bank_lines WHERE (book_row_id = ANY(%s) OR asked_row_id = ANY(%s)) "
            "AND NOT (account_code = %s AND year = %s AND month = %s) LIMIT 1",
            (wanted, wanted, code, year, month),
        )
        if await taken.fetchone() is not None:
            return False
    cur = await conn.execute(
        """
        UPDATE bank_statements
        SET matched_at = now()
        WHERE account_code = %s AND year = %s AND month = %s AND matched_at IS NULL
        """,
        (code, year, month),
    )
    if cur.rowcount == 0:
        return False
    async with conn.cursor() as line_cur:
        await line_cur.executemany(
            """
            UPDATE bank_lines SET book_row_id = %s
            WHERE account_code = %s AND year = %s AND month = %s AND nn = %s
            """,
            [(row_id, code, year, month, nn) for nn, row_id in links.items()],
        )
        if asks:
            await line_cur.executemany(
                """
                UPDATE bank_lines SET asked_row_id = %s
                WHERE account_code = %s AND year = %s AND month = %s AND nn = %s
                """,
                [(row_id, code, year, month, nn) for nn, row_id in asks.items()],
            )
    return True


@dataclass(frozen=True)
class MailFile:
    """One ``bank_mail_files`` row: a mail waiting to be filed, or finished."""

    message_id: str
    received_at: datetime
    attempts: int
    answered: int
    done_at: datetime | None


_MAIL_FILE_COLUMNS = ", ".join(field.name for field in fields(MailFile))


async def add_mail_file(conn: Conn, message_id: str, received_at: datetime) -> None:
    """Add a mail to the waiting list; the same message twice leaves one row (R-G50, R-G51)."""
    await conn.execute(
        """
        INSERT INTO bank_mail_files (message_id, received_at)
        VALUES (%s, %s)
        ON CONFLICT (message_id) DO NOTHING
        """,
        (message_id, received_at),
    )


async def pending_mail_files(conn: Conn) -> list[MailFile]:
    """The mails still waiting to be filed, oldest first (R-G51)."""
    cur = await conn.execute(
        f"SELECT {_MAIL_FILE_COLUMNS} FROM bank_mail_files "  # noqa: S608  # nosec B608  # fixed column list
        "WHERE done_at IS NULL ORDER BY received_at, message_id"
    )
    return [MailFile(*values) for values in await cur.fetchall()]


async def fail_mail_file(conn: Conn, message_id: str) -> int:
    """Count one failure on a waiting mail and return its attempts; zero when it is gone."""
    cur = await conn.execute(
        "UPDATE bank_mail_files SET attempts = attempts + 1 WHERE message_id = %s RETURNING attempts",
        (message_id,),
    )
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def answer_mail_file(conn: Conn, message_id: str, *, last: bool) -> None:
    """Record one answered PDF of a waiting mail; the last answer also finishes it (R-G51)."""
    await conn.execute(
        """
        UPDATE bank_mail_files
        SET answered = answered + 1,
            done_at = CASE WHEN %s AND done_at IS NULL THEN now() ELSE done_at END
        WHERE message_id = %s
        """,
        (last, message_id),
    )


async def finish_mail_file(conn: Conn, message_id: str) -> None:
    """Mark a mail's row finished; one already finished keeps its first ``done_at`` (R-G51)."""
    await conn.execute(
        "UPDATE bank_mail_files SET done_at = now() WHERE message_id = %s AND done_at IS NULL",
        (message_id,),
    )
