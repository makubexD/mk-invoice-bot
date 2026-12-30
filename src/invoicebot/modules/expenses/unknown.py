"""Ask about one unknown bank line at a time and remember the answers (R-G45, E-D736 to E-D741)."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import line_holds
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import capture_store, matching, names, reconcile, refunds
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

_BODY = "GA-037"
_RECORD = "GA-579"
_QUESTION = "GA-580"
_REMEMBERED = "GA-581"
_PROPOSED = "GA-719"
_PREFIX = "gas_lin_"
_CHOICES = ("x", "xo", "xn", "loan", "exp", "sale", "oth", "later", "skip", "again", "ask", "none")
_CHOICE_ARG = re.compile(rf"({'|'.join(_CHOICES)}):{reconcile.KEY_ARG.pattern}")
_PICK_ARG = re.compile(rf"pick:{reconcile.KEY_ARG.pattern}:([0-9]+)")
_UNDO_ARG = re.compile(rf"undo:{reconcile.KEY_ARG.pattern}:([0-9]+)")
#: At most this many book rows get a pick button; the rest wait for another pass (E-D824).
_MAX_OFFER = 8
_LETTERS = re.compile(r"[^\W\d_]+")
#: A leading token of letters then at least six digits: a payee code such as a phone line's (E-D883).
_PAYEE_CODE = re.compile(r"[^\W\d_]+(\d{6,})")
_QUESTION_BUTTONS = (
    ("x", "exchange"),
    ("loan", "loan"),
    ("exp", "is_expense"),
    ("sale", "is_sale"),
    ("oth", "other_line"),
    ("later", "later"),
    ("skip", "skip"),
)
_REMEMBERED_TITLES = {
    "exchange": "exchange",
    "exchange_own": "exchange",
    "loan": "loan",
    "other": "other_line",
}


async def run(env: ExpensesEnv, task: TaskContext) -> None:
    """Free gone-row links, link open unknown lines to later rows, ask the next (R-G45, E-D740, E-D865)."""
    accounts = {account.code: account for account in env.settings.accounts}
    async with task.transaction() as conn:
        await _release_gone_links(conn, list(accounts))
        lines = await close_gone_differences(task, conn, accounts)
        taken = await bank_api.linked_rows(conn)
        periods = dict.fromkeys((line.code, line.year, line.month) for line in lines)
        for code, year, month in periods:
            group = [
                line
                for line in lines
                if _linkable(line) and (line.code, line.year, line.month) == (code, year, month)
            ]
            if group:
                await _link(conn, accounts[code], year, month, group, taken)
    await ask_next(env, task)


async def _link(
    conn: Conn,
    account: Account,
    year: int,
    month: int,
    lines: Sequence[bank_api.OpenLine],
    taken: set[int],
) -> None:
    """Link ``lines`` of one statement to the unlinked plain, non-ITF rows (R-G45, E-D740)."""
    candidates, _ = await reconcile.rows_of(conn, account, year, month, taken)
    rows = [row for row in candidates if row.plain and not row.itf]
    matched = matching.match([_matching_line(line) for line in lines], rows)
    for line in lines:
        row_id = matched.get(line.line.nn)
        if row_id is not None and await bank_api.link_line(conn, _key(line), row_id):
            taken.add(row_id)


async def ask_next(env: ExpensesEnv, task: TaskContext) -> None:
    """Ask the next unknown line of the expenses accounts, if no question is open (R-G45, E-D736, E-D737).

    A line a captured receipt holds is left to that receipt's own question (R-G58). A line on a
    receipt's standing list of payments is not picked either, though an open question on one still
    counts as the open question (R-G64), and so does one a receipt took while its question stood (E-D877).
    """
    accounts = {account.code: account for account in env.settings.accounts}
    async with task.transaction() as conn:
        lines = await close_gone_differences(task, conn, accounts)
        skipped = [_key(line) for line in lines if _unanswered(line) and _kind_of(line) != "other"]
        if skipped:
            await bank_api.skip_lines(conn, skipped)
        if has_open_question(lines, accounts) or await _proposal_open(conn, lines):
            return
        candidates = await unheld(
            conn, [line for line in lines if _unanswered(line) and _kind_of(line) == "other"]
        )
        listed = await capture_store.listed_lines(conn)
        found = next(
            (line for line in candidates if not line.asked and reconcile.line_key(*_key(line)) not in listed),
            None,
        )
        if found is None:
            return
        people = await reconcile.question_holders(task, conn)
        if await refunds.propose(task, conn, _account(env, found.code), found, people):
            return
        await send_question(env, task, conn, found, people)


async def _proposal_open(conn: Conn, lines: Sequence[bank_api.OpenLine]) -> bool:
    """Say whether a proposal about an unanswered line is open: it takes the one-question slot (E-D876)."""
    held = await line_holds.held(conn)
    return any(_key(line) in held and _unanswered(line) for line in lines)


def has_open_question(lines: Sequence[bank_api.OpenLine], codes: Collection[str]) -> bool:
    """Say whether a line of ``codes`` has an unknown-line question sent and not answered (R-G45, E-D736).

    It counts even when a captured receipt took the line meanwhile (E-D877).
    """
    return any(
        line.asked and _unanswered(line) and _kind_of(line) == "other" and line.code in codes
        for line in lines
    )


async def unheld(conn: Conn, lines: Sequence[bank_api.OpenLine]) -> list[bank_api.OpenLine]:
    """Return ``lines`` without those a receipt holds as its payment or a proposal holds (R-G58, E-D876)."""
    held = await capture_store.taken_lines(conn)
    return [line for line in lines if _key(line) not in held]


async def close_gone_differences(
    task: TaskContext, conn: Conn, accounts: Mapping[str, Account]
) -> list[bank_api.OpenLine]:
    """Return the open lines of ``accounts``, after closing differences that can no longer be asked.

    A difference whose book row left the book is stored ``gone``, so its line is asked as an unknown
    line (R-G45, E-D737).
    """
    lines = [line for line in await bank_api.open_lines(conn) if line.code in accounts]
    for line in lines:
        if line.difference_row is None or line.answer is not None:
            continue
        if await reconcile.difference_question(task, conn, accounts[line.code], line) is None:
            await bank_api.answer_difference(conn, line.code, line.year, line.month, line.line.nn, "gone")
    return [line for line in await bank_api.open_lines(conn) if line.code in accounts]


async def _release_gone_links(conn: Conn, codes: Sequence[str]) -> None:
    """Free the plain lines whose linked book row is stored ``gone`` (E-D865).

    Only ``run`` calls it: the relink of the same transaction block follows there. An ITF or fee line
    keeps its link, as nothing here relinks it.
    """
    cur = await conn.execute(
        "SELECT id FROM expenses_book_rows WHERE state = 'gone' AND id = ANY(%s)",
        (list(await bank_api.linked_rows(conn)),),
    )
    gone = [row_id for (row_id,) in await cur.fetchall()]
    if not gone:
        return
    freeable = await bank_api.freeable_lines(conn, gone, codes)
    await bank_api.release_links(conn, [key for key, line in freeable if _kind_of_line(line) == "other"])


async def send_question(
    env: ExpensesEnv,
    task: TaskContext,
    conn: Conn,
    open_line: bank_api.OpenLine,
    people: Sequence[str],
    *,
    mark: bool = True,
) -> None:
    """Send the unknown-line question of ``open_line`` to ``people`` (R-G45, E-D741).

    Stamps the line asked when ``mark`` is true.
    """
    if not people:
        return
    account = _account(env, open_line.code)
    line = open_line.line
    name = await payee_name(conn, line.direction, line.description)
    prior = ("other", name) if name else await remembered(conn, line.direction, line.description)
    proposed = name is not None
    record, lines, buttons = question(task.texts, account, open_line, prior, proposed=proposed)
    for person in people:
        await task.notify(conn, person, _BODY, record=record, lines=lines, buttons=buttons)
    if mark:
        await bank_api.mark_asked(conn, _key(open_line))


def pending_question(
    lines: Sequence[bank_api.OpenLine], codes: Collection[str]
) -> tuple[bank_api.OpenLine, bool] | None:
    """Return the line a pending list asks and whether to mark it asked (R-G45, E-D742).

    Prefers the line already asked and unanswered, then the first never-asked unanswered line,
    then the first line answered later, expense or sale.
    """
    eligible = [line for line in lines if line.code in codes and _kind_of(line) == "other"]
    for line in eligible:
        if _unanswered(line) and line.asked:
            return line, False
    for line in eligible:
        if _unanswered(line):
            return line, True
    for line in eligible:
        if line.answer in ("later", "expense", "sale"):
            return line, False
    return None


def month_counts(lines: Sequence[bank_api.OpenLine], codes: Collection[str]) -> dict[tuple[int, int], int]:
    """Return the unanswered unknown lines per ``(year, month)``, in first-appearance order (R-G45)."""
    counts: dict[tuple[int, int], int] = {}
    for line in _unknown_lines(lines, codes):
        month = (line.year, line.month)
        counts[month] = counts.get(month, 0) + 1
    return counts


def first_of_month(
    lines: Sequence[bank_api.OpenLine], codes: Collection[str], year: int, month: int
) -> bank_api.OpenLine | None:
    """Return the first unanswered unknown line of ``(year, month)``, or None (R-G45)."""
    return next(
        (line for line in _unknown_lines(lines, codes) if (line.year, line.month) == (year, month)),
        None,
    )


def next_in_month(
    lines: Sequence[bank_api.OpenLine], codes: Collection[str], key: bank_api.LineKey
) -> bank_api.OpenLine | None:
    """Return the next unanswered unknown line of ``key``'s month, wrapping to the first (R-G45)."""
    month_lines = [
        line for line in _unknown_lines(lines, codes) if (line.year, line.month) == (key[1], key[2])
    ]
    after = False
    for line in month_lines:
        if after:
            return line
        if _key(line) == key:
            after = True
    for line in month_lines:
        if _key(line) != key:
            return line
    return None


def question(
    texts: Mapping[str, str],
    account: Account,
    open_line: bank_api.OpenLine,
    prior: tuple[str, str | None] | None,
    *,
    proposed: bool = False,
) -> tuple[str, str, tuple[Button, ...]]:
    """Return the GA-579 record, lines and buttons of ``open_line``'s question (R-G45, E-D741, E-D883).

    ``prior`` is the remembered answer and counterpart, or None for the plain question with seven buttons.
    ``proposed`` says the counterpart is a name typed for the same payee code: it is offered as a yes or no.
    """
    line = open_line.line
    key = _key(open_line)
    direction = texts[PIECES["money_in" if line.direction == "in" else "money_out"]]
    record = texts[_RECORD].format(
        account=account.name,
        currency=account.currency,
        date=names.date_text(line.day),
        direction=direction,
        amount=names.money(line.amount, account.currency),
    )
    if prior is None:
        lines = texts[_QUESTION].format(description=line.description)
        buttons = _question_buttons(texts, key)
    elif proposed:
        lines = texts[_PROPOSED].format(
            description=line.description,
            answer=prior[1],
            amount=names.money(line.amount, account.currency),
        )
        buttons = _proposed_buttons(texts, key)
    else:
        answer, counterpart = prior
        lines = texts[_REMEMBERED].format(
            description=line.description,
            answer=_remembered_said(texts, answer, counterpart),
        )
        buttons = _remembered_buttons(texts, key, answer)
    return record, lines, buttons


def memory_key(direction: str, description: str) -> tuple[str, str]:
    """Return the remembered-counterpart key: direction and the description's letters (E-D741)."""
    return direction, " ".join(_LETTERS.findall(description.casefold()))


def payee_code(description: str) -> str | None:
    """Return the line's first token when it is a payee code, else None (E-D883).

    A code is letters then at least six digits, not all zeros, as ``TELE000123456789``. A token with a
    dot, or with no digits (``TRAN.CTAS.TERC.BM``), is not one.
    """
    token = description.split(maxsplit=1)[0] if description.strip() else ""
    found = _PAYEE_CODE.fullmatch(token)
    if found is None or not found[1].strip("0"):
        return None
    return token.casefold()


async def payee_name(conn: Conn, direction: str, description: str) -> str | None:
    """Return the name typed at the latest answered line with the same payee code, or None (E-D883).

    The latest answer decides: a newer loan or exchange with the same code stops the proposal.
    """
    code = payee_code(description)
    if code is None:
        return None
    for other_direction, other_description, answer, counterpart in await bank_api.answered_lines(conn):
        if other_direction == direction and payee_code(other_description) == code:
            return counterpart if answer == "other" and counterpart else None
    return None


async def remembered(conn: Conn, direction: str, description: str) -> tuple[str, str | None] | None:
    """Return the latest remembered answer and counterpart for a line, or None (E-D741, E-D883)."""
    name = await payee_name(conn, direction, description)
    if name is not None:
        return "other", name
    key = memory_key(direction, description)
    if not key[1]:
        return None
    for other_direction, other_description, answer, counterpart in await bank_api.answered_lines(conn):
        if memory_key(other_direction, other_description) == key:
            return answer, counterpart
    return None


async def offered(
    conn: Conn, account: Account, open_line: bank_api.OpenLine, days: int
) -> list[tuple[matching.Row, BookRow]]:
    """E-D824: return the unlinked plain rows within ``days`` that a sale line may pick.

    Each pair is the candidate row and its stored book row, nearest first.
    """
    taken = await bank_api.linked_rows(conn)
    candidates, rows = await reconcile.rows_of(conn, account, open_line.year, open_line.month, taken, days)
    return [(row, rows[row.id]) for row in matching.offer(_matching_line(open_line), candidates, days)]


def offer_buttons(
    texts: Mapping[str, str],
    key: reconcile.DifferenceKey,
    rows: Sequence[tuple[matching.Row, BookRow]],
) -> tuple[Button, ...]:
    """E-D824: the pick buttons of the offered rows, at most eight, then Ninguna."""
    buttons = [
        Button(id=pick_id(key, row.id), title=cut(f"{names.date_text(row.day)} {book.concept}"))
        for row, book in rows[:_MAX_OFFER]
    ]
    buttons.append(Button(id=button_id("none", key), title=texts[PIECES["offer_none"]]))
    return tuple(buttons)


def button_id(choice: str, key: reconcile.DifferenceKey) -> str:
    """Return the button id of ``choice`` for the bank line ``key`` (R-G45)."""
    return f"{_PREFIX}{choice}:{reconcile.line_key(*key)}"


def parse_choice(arg: str) -> tuple[str, reconcile.DifferenceKey] | None:
    """Read the ``choice:CODE:YYYY-MM:NN`` of an unknown-line button, or None (R-G45)."""
    found = _CHOICE_ARG.fullmatch(arg)
    if found is None:
        return None
    return found[1], (found[2], int(found[3]), int(found[4]), int(found[5]))


def pick_id(key: reconcile.DifferenceKey, row_id: int) -> str:
    """Return the ``gas_lin_pick:CODE:YYYY-MM:NN:ROWID`` of one offered book row (E-D824)."""
    return f"{button_id('pick', key)}:{row_id}"


def undo_id(key: reconcile.DifferenceKey, row_id: int) -> str:
    """Return the ``gas_lin_undo:CODE:YYYY-MM:NN:ROWID`` of one linked book row (E-D824)."""
    return f"{button_id('undo', key)}:{row_id}"


def parse_pick(arg: str) -> tuple[reconcile.DifferenceKey, int] | None:
    """Read the ``pick:CODE:YYYY-MM:NN:ROWID`` of a pick button, or None (E-D824)."""
    found = _PICK_ARG.fullmatch(arg)
    if found is None:
        return None
    return (found[1], int(found[2]), int(found[3]), int(found[4])), int(found[5])


def parse_undo(arg: str) -> tuple[reconcile.DifferenceKey, int] | None:
    """Read the ``undo:CODE:YYYY-MM:NN:ROWID`` of an undo button, or None (E-D824)."""
    found = _UNDO_ARG.fullmatch(arg)
    if found is None:
        return None
    return (found[1], int(found[2]), int(found[3]), int(found[4])), int(found[5])


def is_open_unknown(line: bank_api.OpenLine) -> bool:
    """Tell whether an open line is still an unanswered unknown line (R-G45, E-D797)."""
    return _unanswered(line) and _kind_of(line) == "other"


def _unknown_lines(lines: Sequence[bank_api.OpenLine], codes: Collection[str]) -> list[bank_api.OpenLine]:
    return [line for line in lines if line.code in codes and is_open_unknown(line)]


def _unanswered(line: bank_api.OpenLine) -> bool:
    """Tell whether an open line still awaits an unknown-line answer (E-D737)."""
    return line.answer == "gone" or (line.answer is None and line.difference_row is None)


def _linkable(line: bank_api.OpenLine) -> bool:
    """Tell whether an open line may still be linked to a book row added later (E-D740)."""
    return _kind_of(line) == "other" and (_unanswered(line) or line.answer in ("later", "expense", "sale"))


def _matching_line(line: bank_api.OpenLine) -> matching.Line:
    stored = line.line
    return matching.Line(stored.nn, stored.day, stored.description, stored.direction, stored.amount)


def _kind_of(line: bank_api.OpenLine) -> matching.Kind:
    return _kind_of_line(line.line)


def _kind_of_line(stored: bank_api.StatementLine) -> matching.Kind:
    return matching.kind_of(
        matching.Line(stored.nn, stored.day, stored.description, stored.direction, stored.amount)
    )


def _key(line: bank_api.OpenLine) -> bank_api.LineKey:
    return line.code, line.year, line.month, line.line.nn


def _account(env: ExpensesEnv, code: str) -> Account:
    for account in env.settings.accounts:
        if account.code == code:
            return account
    raise ValueError(f"account {code!r} is not in the expenses settings")


def _question_buttons(texts: Mapping[str, str], key: reconcile.DifferenceKey) -> tuple[Button, ...]:
    return tuple(
        Button(id=button_id(choice, key), title=texts[PIECES[piece]]) for choice, piece in _QUESTION_BUTTONS
    )


def _remembered_buttons(
    texts: Mapping[str, str], key: reconcile.DifferenceKey, answer: str
) -> tuple[Button, ...]:
    title = cut(texts[PIECES[_REMEMBERED_TITLES[answer]]])
    return (
        Button(id=button_id("again", key), title=title),
        Button(id=button_id("ask", key), title=texts[PIECES["something_else"]]),
        Button(id=button_id("later", key), title=texts[PIECES["later"]]),
    )


def _proposed_buttons(texts: Mapping[str, str], key: reconcile.DifferenceKey) -> tuple[Button, ...]:
    return (
        Button(id=button_id("again", key), title=texts[PIECES["own_yes"]]),
        Button(id=button_id("ask", key), title=texts[PIECES["not_that"]]),
        Button(id=button_id("later", key), title=texts[PIECES["later"]]),
    )


def _remembered_said(texts: Mapping[str, str], answer: str, counterpart: str | None) -> str:
    if answer == "other":
        return counterpart or ""
    piece = "own_exchange_said" if answer == "exchange_own" else answer
    said = texts[PIECES[piece]].lower()
    if answer == "loan" and counterpart:
        return f"{said} -- {counterpart}"
    return said
