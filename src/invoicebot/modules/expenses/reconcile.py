"""Match each read statement's lines to the book, ask the differences and send the summary (R-G43, R-G44)."""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book, book_owner, matching, names, rights
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.screens import later_button
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]

#: How many days before and after the statement's month a book row may be dated to match.
_DAYS = 3
_HEADER = "GA-561"
_ITF_ONE = "GA-562"
_ITF_MANY = "GA-563"
_FEES = "GA-564"
_LEFT = "GA-565"
_QUESTION_HEADER = "GA-566"
_ITF_DIFFERENCE = "GA-567"
_OTHER_DIFFERENCE = "GA-568"
_LISTED_HEADING = "GA-573"
_LISTED_ROW = "GA-574"
_LISTED_MORE = "GA-575"
#: The generic body holder of the summary and difference questions.
_BODY = "GA-037"
_MAX_LISTED = 10
#: The ``CODE:YYYY-MM:NN`` of a line inside a button id (R-G44, R-G45).
KEY_ARG = re.compile(r"([A-Z0-9-]{1,12}):([0-9]{4})-([0-9]{2}):([0-9]{1,4})")
_ITF_CONCEPTS = frozenset(concept.casefold() for concept in book.ITF_CONCEPTS)

#: What a difference button carries: account code, year, month and line number (R-G44).
type DifferenceKey = tuple[str, int, int, int]


class _NotSaved(Exception):
    """The statement was already matched or gone; the transaction is rolled back."""


@dataclass(frozen=True)
class _Listed:
    """One unmatched book row listed at the end of a statement's summary."""

    day: date
    direction: matching.Direction
    amount: Decimal
    concept: str


@dataclass(frozen=True)
class _Question:
    """One difference question: the bank line and the book row it is paired with."""

    nn: int
    day: date
    description: str
    direction: matching.Direction
    bank: Decimal
    concept: str
    book: Decimal
    itf: bool


@dataclass(frozen=True)
class _Summary:
    """What the summary message of one statement says."""

    account: Account
    year: int
    month: int
    lines: int
    matched: int
    fees: tuple[matching.Line, ...]
    confirmed: int
    left: int
    listed: tuple[_Listed, ...]


async def run(env: ExpensesEnv, task: TaskContext) -> None:
    """Match every read, unmatched statement of an expenses account (R-G43).

    Before the statements, retry the ITF confirmation of each matched line whose row still reads calculated.

    Raises:
        StorageRefused: one statement or retry was refused, after the others were still matched.
    """
    accounts = {account.code: account for account in env.settings.accounts}
    refused = await _retry_confirmations(env, task, accounts)
    async with task.transaction() as conn:
        statements = await bank_api.unmatched_statements(conn)
    for code, year, month in statements:
        account = accounts.get(code)
        if account is None:
            continue
        try:
            await _reconcile(env, task, account, year, month)
        except StorageRefused as err:
            if refused is None:
                refused = err
    if refused is not None:
        raise refused


async def _retry_confirmations(
    env: ExpensesEnv, task: TaskContext, accounts: dict[str, Account]
) -> StorageRefused | None:
    """Retry the ITF confirmation of each matched line whose row still reads calculated (R-G43).

    A row whose tab is no longer in its spreadsheet is skipped: its stored place is stale. A refusal
    reading the tabs is collected like a refused confirmation, so the run goes on.
    """
    async with task.transaction() as conn:
        links = await bank_api.linked_lines(conn)
        rows = await _book_rows(conn, {book_row_id for _, book_row_id, _ in links})
        confirmed = await _confirmed_before(conn, rows)
    refused: StorageRefused | None = None
    tabs: dict[str, frozenset[str]] = {}
    for code, row_id, amount in links:
        account = accounts.get(code)
        row = rows.get(row_id)
        if account is None or row is None or row.id in confirmed:
            continue
        if not _needs_itf_retry(row, account.currency, amount):
            continue
        try:
            if not await _tab_exists(env, row, tabs):
                logger.warning("book row %s: tab missing; ITF retry skipped", row.id)
                continue
            await _confirm_itf(env, task, account.currency, [row.id], {row.id: row})
        except StorageRefused as err:
            if refused is None:
                refused = err
    return refused


async def _tab_exists(env: ExpensesEnv, row: BookRow, tabs: dict[str, frozenset[str]]) -> bool:
    """Tell whether ``row``'s tab is still in its spreadsheet, reading each spreadsheet once per run."""
    target = book.book_of(row, env.settings.book)
    names = tabs.get(target.spreadsheet_id)
    if names is None:
        names = frozenset(name.casefold() for name in await env.sheets.tabs(target.spreadsheet_id))
        tabs[target.spreadsheet_id] = names
    return target.tab.casefold() in names


async def _book_rows(conn: Conn, row_ids: set[int]) -> dict[int, BookRow]:
    if not row_ids:
        return {}
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = ANY(%s)", (list(row_ids),))
        return {row.id: row for row in await cur.fetchall()}


async def _confirmed_before(conn: Conn, rows: dict[int, BookRow]) -> set[int]:
    """Return the row ids whose ``itf_corrected`` audit already says ``ITF`` (R-G43)."""
    subjects = [f"book:{row_id}" for row_id in rows]
    if not subjects:
        return set()
    cur = await conn.execute(
        "SELECT DISTINCT subject FROM k_audit "
        "WHERE module = 'expenses' AND action = %s "
        "AND detail->>'new_concept' = %s AND subject = ANY(%s)",
        (book.ITF_CORRECTED, book.ITF_CONFIRMED, subjects),
    )
    return {int(subject.removeprefix("book:")) for (subject,) in await cur.fetchall()}


def _needs_itf_retry(row: BookRow, currency: str, amount: Decimal) -> bool:
    _, out = _columns(row, currency)
    return (
        row.kind == "itf" and row.state == "present" and row.concept != book.ITF_CONFIRMED and out == amount
    )


async def _reconcile(env: ExpensesEnv, task: TaskContext, account: Account, year: int, month: int) -> None:
    async with task.transaction() as conn:
        stored = await bank_api.statement_lines(conn, account.code, year, month)
        linked = await bank_api.linked_rows(conn)
        candidates, rows = await rows_of(conn, account, year, month, linked)
        registered = await _registered_rows(conn, rows)
        closed = await bank_api.closed_months(conn) | await bank_api.matched_months(conn)
    lines = [
        matching.Line(line.nn, line.day, line.description, line.direction, line.amount) for line in stored
    ]
    settled = _settled_on_bank_day(account, lines, candidates, registered, closed)
    matched = matching.match(
        [line for line in lines if line.nn not in settled],
        [row for row in candidates if row.id not in settled.values()],
    )
    matched.update(settled)
    asks = matching.differences(lines, candidates, matched)
    confirmed = await _confirm_itf(env, task, account.currency, matched.values(), rows)
    unmatched = [line for line in lines if line.nn not in matched]
    fees = tuple(line for line in unmatched if matching.kind_of(line) == "fee")
    left = sum(1 for line in unmatched if line.nn in asks or matching.kind_of(line) == "other")
    taken = set(matched.values()) | set(asks.values())
    listed = _listed(rows.values(), year, month, taken, account.currency)
    summary = _Summary(
        account,
        year,
        month,
        len(lines),
        len(matched),
        fees,
        confirmed,
        left,
        listed,
    )
    questions = _questions(account, lines, rows, asks)
    if await _save(task, summary, matched, asks, questions):
        await _move_days(env, task, lines, rows, settled)


async def _registered_rows(conn: Conn, rows: dict[int, BookRow]) -> set[int]:
    """Return the ids among ``rows`` of a standing expense a receipt from abroad registered by itself."""
    if not rows:
        return set()
    cur = await conn.execute(
        "SELECT b.id FROM expenses_book_rows b JOIN expenses_expenses e ON e.id = b.expense_id "
        "WHERE b.id = ANY(%s) AND b.kind = 'expense' AND e.created_by = %s AND e.state <> 'cancelled'",
        (list(rows), AUTO_ACTOR),
    )
    return {int(found[0]) for found in await cur.fetchall()}


def _settled_on_bank_day(
    account: Account,
    lines: list[matching.Line],
    candidates: list[matching.Row],
    registered: set[int],
    closed: set[tuple[str, int, int]],
) -> dict[int, int]:
    """R-G81: the links an automatic receipt's row and its line make with no question, each in one open month.

    A row whose day is in another month than its line, or in a month closed or matched for the account, is
    left to the ordinary pass, which does not move it.
    """
    by_nn = {line.nn: line.day for line in lines}
    days = {row.id: row.day for row in candidates}
    found = matching.bank_day_links(lines, candidates, registered)
    return {
        nn: row_id
        for nn, row_id in found.items()
        if (by_nn[nn].year, by_nn[nn].month) == (days[row_id].year, days[row_id].month)
        and (account.code, by_nn[nn].year, by_nn[nn].month) not in closed
    }


async def _move_days(
    env: ExpensesEnv,
    task: TaskContext,
    lines: list[matching.Line],
    rows: dict[int, BookRow],
    settled: dict[int, int],
) -> None:
    """Make each settled row hold its line's day (R-G81); a row the sheet cannot be reached for keeps its day.

    The link is already saved, so a failure here only leaves the day as the receipt had it; it is logged.
    """
    by_nn = {line.nn: line for line in lines}
    for nn, row_id in settled.items():
        day = by_nn[nn].day
        if rows[row_id].row_date == day:
            continue
        try:
            outcome = await book_owner.correct_day(
                task.transaction,
                env.sheets,
                env.settings.book,
                book_owner.DayCorrection(row_id, day),
                actor="bot",
                now=task.now(),
            )
        except (StorageUnavailable, StorageRefused) as err:
            logger.warning("book row %s: its day was not moved (%s)", row_id, type(err).__name__)
            return
        if outcome != "corrected":
            logger.warning("book row %s: its day was not moved (%s)", row_id, outcome)


async def rows_of(
    conn: Conn, account: Account, year: int, month: int, linked: set[int], days: int = _DAYS
) -> tuple[list[matching.Row], dict[int, BookRow]]:
    """Return the book rows that may match ``account``'s statement, and their candidates (R-G43).

    ``days`` widens the window around the month; the sale offer passes its own (E-D824).
    """
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows "
            "WHERE lower(sheet_code) = lower(%s) AND state <> 'gone' AND row_date BETWEEN %s AND %s "
            "ORDER BY id",
            (account.sheet_code, first - timedelta(days=days), last + timedelta(days=days)),
        )
        found = await cur.fetchall()
    candidates: list[matching.Row] = []
    rows: dict[int, BookRow] = {}
    for row in found:
        if row.id in linked or row.row_date is None:
            continue
        money_in, money_out = _columns(row, account.currency)
        if money_in is None and money_out is None:
            continue
        rows[row.id] = row
        is_itf = row.kind == "itf"
        plain = _is_plain(row)
        if money_in is not None:
            candidates.append(matching.Row(row.id, row.row_date, "in", money_in, is_itf, plain))
        if money_out is not None:
            candidates.append(matching.Row(row.id, row.row_date, "out", money_out, is_itf, plain))
    return candidates, rows


def _is_plain(row: BookRow) -> bool:
    """Tell whether a row may differ with an ordinary line (E-D732)."""
    if row.kind == "fee" or row.concept.casefold() in _ITF_CONCEPTS:
        return False
    return not _reads_as_fee(row.concept)


def _reads_as_fee(concept: str) -> bool:
    """Tell whether ``concept`` reads as a bank fee by the matching pass's wording (E-D732)."""
    probe = matching.Line(0, date.min, concept, "out", Decimal("0.00"))
    return matching.kind_of(probe) == "fee"


def _columns(row: BookRow, currency: str) -> tuple[Decimal | None, Decimal | None]:
    if currency == "PEN":
        return row.in_pen, row.out_pen
    return row.in_usd, row.out_usd


async def _confirm_itf(
    env: ExpensesEnv,
    task: TaskContext,
    currency: str,
    row_ids: Iterable[int],
    rows: dict[int, BookRow],
) -> int:
    confirmed = 0
    for row_id in dict.fromkeys(row_ids):
        row = rows[row_id]
        if row.kind != "itf":
            continue
        if row.concept == book.ITF_CONFIRMED:
            confirmed += 1
            continue
        outcome = await book.correct_itf(
            task.transaction,
            env.sheets,
            env.settings.book,
            row.id,
            side_amount(row, currency, "out"),
            concept=book.ITF_CONFIRMED,
            now=task.now(),
        )
        if outcome == "corrected":
            confirmed += 1
        else:
            logger.warning("book row %s: ITF correction %s", row.id, outcome)
    return confirmed


def has_side_amount(row: BookRow, currency: str, direction: matching.Direction) -> bool:
    """Tell whether the row holds an amount in ``currency`` for ``direction`` (R-G44)."""
    money_in, money_out = _columns(row, currency)
    return (money_in if direction == "in" else money_out) is not None


def side_amount(row: BookRow, currency: str, direction: matching.Direction) -> Decimal:
    """Return the row's amount in ``currency`` for ``direction`` (R-G44)."""
    money_in, money_out = _columns(row, currency)
    amount = money_in if direction == "in" else money_out
    if amount is None:
        raise ValueError(f"book row {row.id} has no {direction} amount in {currency}")
    return amount


def _listed(
    rows: Iterable[BookRow], year: int, month: int, taken: set[int], currency: str
) -> tuple[_Listed, ...]:
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    found: list[_Listed] = []
    for row in rows:
        if row.row_date is None or not first <= row.row_date <= last or row.id in taken:
            continue
        item = _listed_one(row, currency)
        if item is not None:
            found.append(item)
    return tuple(found)


def _listed_one(row: BookRow, currency: str) -> _Listed | None:
    if row.row_date is None:
        return None
    money_in, money_out = _columns(row, currency)
    if money_out is not None:
        return _Listed(row.row_date, "out", money_out, row.concept)
    if money_in is not None:
        return _Listed(row.row_date, "in", money_in, row.concept)
    return None


def _questions(
    account: Account,
    lines: Iterable[matching.Line],
    rows: dict[int, BookRow],
    asks: dict[int, int],
) -> tuple[_Question, ...]:
    by_nn = {line.nn: line for line in lines}
    found: list[_Question] = []
    for nn, row_id in sorted(asks.items()):
        found.append(_question_of(account, by_nn[nn], rows[row_id]))
    return tuple(found)


def _question_of(
    account: Account,
    line: matching.Line | bank_api.StatementLine,
    row: BookRow,
) -> _Question:
    return _Question(
        line.nn,
        line.day,
        line.description,
        line.direction,
        line.amount,
        row.concept,
        side_amount(row, account.currency, line.direction),
        row.kind == "itf",
    )


async def difference_question(
    task: TaskContext,
    conn: Conn,
    account: Account,
    open_line: bank_api.OpenLine,
) -> tuple[str, str, tuple[Button, ...]] | None:
    """Rebuild the record, body and buttons of ``open_line``'s open difference, or None (R-G44, R-G45).

    None when the line holds no open difference, or its book row is gone or cannot hold the amount
    in the account's currency.
    """
    row_id = open_line.difference_row
    if row_id is None:
        return None
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = %s", (row_id,))
        row = await cur.fetchone()
    if (
        row is None
        or row.state == "gone"
        or not has_side_amount(row, account.currency, open_line.line.direction)
    ):
        return None
    question = _question_of(account, open_line.line, row)
    record, body = _question_text(task, account, question)
    buttons = _question_buttons(task, open_line.code, open_line.year, open_line.month, question.nn)
    return record, body, buttons


async def _save(
    task: TaskContext,
    summary: _Summary,
    matched: dict[int, int],
    asks: dict[int, int],
    questions: tuple[_Question, ...],
) -> bool:
    """Save the matches and send the messages; False when the statement was already matched or gone."""
    account = summary.account
    try:
        async with task.transaction() as conn:
            links = await _links(conn, task, summary, matched)
            if not await bank_api.save_matches(conn, account.code, summary.year, summary.month, links, asks):
                raise _NotSaved
            await _send_summary(task, conn, summary)
            await _send_questions(task, conn, summary, questions)
    except _NotSaved:
        return False
    return True


async def _links(conn: Conn, task: TaskContext, summary: _Summary, matched: dict[int, int]) -> dict[int, int]:
    account = summary.account
    links = dict(matched)
    now = task.now()
    for line in summary.fees:
        key = line_key(account.code, summary.year, summary.month, line.nn)
        links[line.nn] = await book.record_fee(conn, account, key, line.day, line.amount, now)
    return links


async def _send_summary(task: TaskContext, conn: Conn, summary: _Summary) -> None:
    record = _header(task, summary)
    gastos = frozenset(await task.holders(conn, rights.AREA))
    for person in await task.holders(conn, bank_api.AREA):
        body = _body(task, summary, listed=person in gastos)
        await task.notify(conn, person, _BODY, record=record, lines=body)


async def _send_questions(
    task: TaskContext, conn: Conn, summary: _Summary, questions: tuple[_Question, ...]
) -> None:
    if not questions:
        return
    people = await question_holders(task, conn)
    account = summary.account
    if not people:
        logger.warning(
            "account %s: %d difference question(s) with nobody holding admin and gastos",
            account.code,
            len(questions),
        )
        return
    for question in questions:
        record, lines = _question_text(task, account, question)
        buttons = _question_buttons(task, account.code, summary.year, summary.month, question.nn)
        for person in people:
            await task.notify(conn, person, _BODY, record=record, lines=lines, buttons=buttons)


async def question_holders(task: TaskContext, conn: Conn) -> list[str]:
    """Return the people holding both admin and gastos, sorted (R-G44)."""
    admins = frozenset(await task.holders(conn, bank_api.AREA))
    gastos = frozenset(await task.holders(conn, rights.AREA))
    return sorted(admins & gastos)


def _question_text(task: TaskContext, account: Account, question: _Question) -> tuple[str, str]:
    texts = task.texts
    record = texts[_QUESTION_HEADER].format(
        account=account.name,
        currency=account.currency,
        date=names.date_text(question.day),
    )
    book_amount = names.money(question.book, account.currency)
    bank_amount = names.money(question.bank, account.currency)
    if question.itf:
        lines = texts[_ITF_DIFFERENCE].format(book=book_amount, bank=bank_amount)
    else:
        lines = texts[_OTHER_DIFFERENCE].format(
            concept=question.concept,
            book=book_amount,
            description=question.description,
            bank=bank_amount,
        )
    return record, lines


def _question_buttons(task: TaskContext, code: str, year: int, month: int, nn: int) -> tuple[Button, ...]:
    keep_id, fix_id = difference_ids(code, year, month, nn)
    return (
        Button(id=keep_id, title=task.texts[PIECES["keep_book"]]),
        Button(id=fix_id, title=task.texts[PIECES["fix_book"]]),
        later_button(task.texts),
    )


def difference_ids(code: str, year: int, month: int, nn: int) -> tuple[str, str]:
    """Return the keep and fix button ids of one difference question (R-G44)."""
    arg = line_key(code, year, month, nn)
    return f"gas_dfk_{arg}", f"gas_dfx_{arg}"


def parse_difference(arg: str) -> DifferenceKey | None:
    """Read the ``CODE:YYYY-MM:NN`` of a difference button, or None when malformed (R-G44)."""
    found = KEY_ARG.fullmatch(arg)
    if found is None:
        return None
    return found[1], int(found[2]), int(found[3]), int(found[4])


def line_key(code: str, year: int, month: int, nn: int) -> str:
    """Return the ``CODE:YYYY-MM:NN`` of one bank line (R-G44, R-G45)."""
    return f"{code}:{year}-{month:02d}:{nn}"


def _header(task: TaskContext, summary: _Summary) -> str:
    return task.texts[_HEADER].format(
        account=summary.account.name,
        currency=summary.account.currency,
        month=bank_api.month_name(summary.month),
        year=summary.year,
        lines=summary.lines,
        matched=summary.matched,
    )


def _body(task: TaskContext, summary: _Summary, *, listed: bool) -> str:
    texts = task.texts
    parts: list[str] = []
    if summary.confirmed:
        parts.append(texts[_ITF_ONE if summary.confirmed == 1 else _ITF_MANY].format(days=summary.confirmed))
    if summary.fees:
        total = sum((line.amount for line in summary.fees), Decimal("0.00"))
        parts.append(
            texts[_FEES].format(count=len(summary.fees), total=names.money(total, summary.account.currency))
        )
    if summary.left:
        parts.append(texts[_LEFT].format(left=summary.left))
    if listed and summary.listed:
        parts.append(texts[_LISTED_HEADING])
        parts.extend(_listed_text(task, summary.account, item) for item in summary.listed[:_MAX_LISTED])
        more = len(summary.listed) - _MAX_LISTED
        if more > 0:
            parts.append(texts[_LISTED_MORE].format(n=more))
    return "\n".join(parts)


def _listed_text(task: TaskContext, account: Account, item: _Listed) -> str:
    texts = task.texts
    direction = texts[PIECES["money_in" if item.direction == "in" else "money_out"]]
    return texts[_LISTED_ROW].format(
        date=names.date_text(item.day),
        direction=direction,
        amount=names.money(item.amount, account.currency),
        concept=item.concept,
    )
