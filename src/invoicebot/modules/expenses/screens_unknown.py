"""Answer an unknown bank line: what it is, and whether it moves money between own accounts (R-G45)."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext, TaskContext
from invoicebot.kernel.screens import HOME
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import (
    book,
    capture_store,
    matching,
    names,
    reconcile,
    refunds,
    screens_difference,
    screens_refund_line,
    unknown,
)
from invoicebot.modules.expenses.after import Job
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.screens import Seams, screen, step
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

_STALE = "GA-571"
_OWN_QUESTION = "GA-589"
_LOAN_QUESTION = "GA-592"
_NAME_QUESTION = "GA-593"
_RECORDED = "GA-594"
_BODY = "GA-037"
_OFFER = "GA-605"
_LINKED = "GA-607"
_NONE = "GA-609"
_UNLINKED = "GA-610"
_PENDING_HEADER = "GA-598"
_PENDING_ROW = "GA-599"
_PENDING_MORE = "GA-575"
_PICK_MONTH = "GA-602"
_NO_MORE = "GA-603"
_MAX_LISTED = 10
_MAX_MONTHS = 6
_MONTHS_IN_YEAR = 12
_MONTH_ARG = re.compile(r"([0-9]{4})-([0-9]{2})")
_LOAN_STEP: Final = "linloan"
_OTHER_STEP: Final = "linother"
_LINE = "line"
_NAME_MAX = 60
_ANSWERS: Mapping[str, bank_api.Answer] = {
    "xo": "exchange_own",
    "xn": "exchange",
    "exp": "expense",
    "sale": "sale",
    "later": "later",
}
_SAID: Mapping[str, str] = {
    "expense": "GA-595",
    "sale": "GA-596",
    "later": "GA-597",
}
_REMEMBERED: Mapping[str, bank_api.Answer] = {
    "exchange": "exchange",
    "exchange_own": "exchange_own",
    "loan": "loan",
    "other": "other",
}


@dataclass(frozen=True)
class _Reply:
    """The answer to store for one unknown bank line and who gave it (R-G45)."""

    key: bank_api.LineKey
    answer: bank_api.Answer
    person: str
    counterpart: str | None = None
    #: Runs in the answer's transaction with the id of the book row it wrote (E-D876).
    on_row: RowHook | None = None


#: What a caller of ``answer_by_name`` does in the same transaction as the book row.
type RowHook = Callable[[AsyncConnection[Any], int], Awaitable[None]]


def answer_by_name(
    ctx: ModuleContext, seams: Seams, key: bank_api.LineKey, name: str, on_row: RowHook
) -> None:
    """Answer the line ``key`` as a movement called ``name`` once this turn commits (R-TX16, E-D876).

    The book row, the line's answer, ``on_row`` and the next question follow the usual answer path.
    """
    env = seams.env(ctx.timezone)
    ctx.after_commit(_answer_job(env, _Reply(key, "other", ctx.person, name, on_row)))


def ask_again(ctx: ModuleContext, seams: Seams, key: bank_api.LineKey) -> None:
    """Send the plain question of the line ``key`` once this turn commits (R-TX16, E-D876)."""
    ctx.after_commit(_question_job(seams.env(ctx.timezone), key, ctx.person))


@screen("pend")
async def _pending(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """List the pending bank lines, resend the open questions or ask one month (R-G45, E-D797, E-D742)."""
    if bank_api.AREA not in ctx.areas:
        await ctx.reply("K-002", area=AREA_TITLES[bank_api.AREA])
        return
    month = _month_arg(arg)
    if arg and month is None:
        return
    lines = await bank_api.open_lines(ctx.conn)
    accounts = {account.code: account for account in seams.settings.accounts}
    if month is not None:
        await _ask_month(ctx, seams, lines, accounts, month)
        return
    listed = [line for line in lines if line.code in accounts]
    if not listed:
        await ctx.reply(_STALE)
        return
    record = ctx.texts[_PENDING_HEADER].format(n=len(lines))
    await ctx.reply(_BODY, record=record, lines=_pending_text(ctx.texts, accounts, listed))
    counts = unknown.month_counts(await unknown.unheld(ctx.conn, listed), accounts)
    if counts:
        await ctx.reply(_PICK_MONTH, buttons=_month_buttons(counts))
    env = seams.env(ctx.timezone)
    ctx.after_commit(_pending_job(env, ctx.person))


def _month_arg(arg: str) -> tuple[int, int] | None:
    """Read a ``YYYY-MM`` screen argument with a real month, or None (R-G45)."""
    found = _MONTH_ARG.fullmatch(arg)
    if found is None:
        return None
    month = int(found[2])
    if not 1 <= month <= _MONTHS_IN_YEAR:
        return None
    return int(found[1]), month


def _month_buttons(counts: Mapping[tuple[int, int], int]) -> tuple[Button, ...]:
    # shortcut: only the six oldest months get a button; later months wait for the earlier ones to be answered
    return tuple(
        Button(
            id=f"gas_pend_{year}-{month:02d}",
            title=cut(f"{bank_api.month_name(month).capitalize()} ({count})"),
        )
        for (year, month), count in list(counts.items())[:_MAX_MONTHS]
    )


async def _ask_month(
    ctx: ModuleContext,
    seams: Seams,
    lines: Sequence[bank_api.OpenLine],
    accounts: Mapping[str, Account],
    month: tuple[int, int],
) -> None:
    """Ask the first unanswered unknown line of ``month`` without stamping it (R-G45, E-D797).

    A line a captured receipt holds is not asked (R-G58).
    """
    found = unknown.first_of_month(await unknown.unheld(ctx.conn, lines), accounts, *month)
    if found is None:
        await ctx.reply(_STALE)
        return
    env = seams.env(ctx.timezone)
    ctx.after_commit(_question_job(env, _key(found), ctx.person))


def _question_job(env: ExpensesEnv, key: bank_api.LineKey, person: str) -> Job:
    """Return the after-commit job that asks ``key``'s maybe-stale line without stamping it (R-G45)."""

    async def job(task: TaskContext) -> None:
        async with env.lock:
            await _send_line_question(task, env, key, person)

    return job


async def _send_line_question(
    task: TaskContext, env: ExpensesEnv, key: bank_api.LineKey, person: str
) -> None:
    async with task.transaction() as conn:
        open_line = await bank_api.open_line(conn, key)
        if open_line is None or not unknown.is_open_unknown(open_line):
            await task.notify(conn, person, _STALE)
            return
        await unknown.send_question(env, task, conn, open_line, [person], mark=False)


def _pending_text(
    texts: Mapping[str, str],
    accounts: Mapping[str, Account],
    lines: Sequence[bank_api.OpenLine],
) -> str:
    parts = [
        texts[_PENDING_ROW].format(
            account=accounts[line.code].name,
            date=names.date_text(line.line.day),
            direction=texts[PIECES["money_in" if line.line.direction == "in" else "money_out"]],
            amount=names.money(line.line.amount, accounts[line.code].currency),
            description=line.line.description,
        )
        for line in lines[:_MAX_LISTED]
    ]
    more = len(lines) - _MAX_LISTED
    if more > 0:
        parts.append(texts[_PENDING_MORE].format(n=more))
    return "\n".join(parts)


def _pending_job(env: ExpensesEnv, person: str) -> Job:
    async def job(task: TaskContext) -> None:
        async with env.lock:
            await _send_pending(task, env, person)

    return job


async def _send_pending(task: TaskContext, env: ExpensesEnv, person: str) -> None:
    accounts = {account.code: account for account in env.settings.accounts}
    async with task.transaction() as conn:
        lines = await unknown.close_gone_differences(task, conn, accounts)
        for line in (open_one for open_one in lines if open_one.answer is None):
            question = await reconcile.difference_question(task, conn, accounts[line.code], line)
            if question is not None:
                record, body, buttons = question
                await task.notify(conn, person, _BODY, record=record, lines=body, buttons=buttons)
        found = unknown.pending_question(await unknown.unheld(conn, lines), accounts)
        if found is not None and found[1] and unknown.has_open_question(lines, accounts):
            return  # a receipt took the line whose question stands: no second question (E-D877)
        if found is not None:
            open_line, mark = found
            await unknown.send_question(env, task, conn, open_line, [person], mark=mark)


@screen("lin")
async def _line(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Take the choice of an unknown line's button (R-G45, E-D738, E-D824, E-D886)."""
    proposed = refunds.parse_answer(arg)
    if proposed is not None:
        await _drop_name(ctx)
        if await screens_refund_line.answer(ctx, seams, *proposed):
            ask_again(ctx, seams, proposed[1])
        return
    picked = unknown.parse_pick(arg)
    if picked is not None:
        key, row_id = picked
        await _drop_name(ctx)
        open_line = await _open_line(ctx, seams, key)
        if open_line is None:
            return
        await _pick(ctx, seams, key, row_id, open_line)
        return
    undone = unknown.parse_undo(arg)
    if undone is not None:
        key, row_id = undone
        await _drop_name(ctx)
        await _undo(ctx, seams, key, row_id)
        return
    found = unknown.parse_choice(arg)
    if found is None:
        return
    choice, key = found
    await _drop_name(ctx)
    open_line = await _open_line(ctx, seams, key)
    if open_line is None:
        return
    await _choose(ctx, seams, choice, key, open_line)


async def _drop_name(ctx: ModuleContext) -> None:
    """Close the name step, so a button of another line is not taken as a name (R-G45)."""
    if ctx.focus is not None and ctx.focus.step in (_LOAN_STEP, _OTHER_STEP):
        await ctx.set_focus(HOME, {})


async def _choose(
    ctx: ModuleContext,
    seams: Seams,
    choice: str,
    key: bank_api.LineKey,
    open_line: bank_api.OpenLine,
) -> None:
    """Carry out the button choice of ``key``'s unknown line (R-G45, E-D738)."""
    if choice == "x":
        await _ask_own(ctx, key)
    elif choice == "loan":
        await ctx.set_focus(_LOAN_STEP, {_LINE: reconcile.line_key(*key)})
        await _ask_typed(ctx, _LOAN_QUESTION, key)
    elif choice == "oth":
        await ctx.set_focus(_OTHER_STEP, {_LINE: reconcile.line_key(*key)})
        await _ask_typed(ctx, _NAME_QUESTION, key)
    elif choice == "ask":
        await _ask_plain(ctx, seams, open_line)
    elif choice == "again":
        await _again(ctx, seams, open_line)
    elif choice == "skip":
        await _skip(ctx, seams, key)
    elif choice == "none":
        await ctx.reply(_NONE)
    elif choice in _ANSWERS:
        await _store(ctx, seams, _Reply(key, _ANSWERS[choice], ctx.person))


async def _pick(
    ctx: ModuleContext,
    seams: Seams,
    key: bank_api.LineKey,
    row_id: int,
    open_line: bank_api.OpenLine,
) -> None:
    """Link the sale line to the picked row when it is still a free candidate (R-G45, E-D824)."""
    if open_line.answer != "sale":
        await ctx.reply(_STALE)
        return
    account = screens_difference.find_account(seams.settings, key[0])
    if account is None:
        await ctx.reply(_STALE)
        return
    offered = await unknown.offered(ctx.conn, account, open_line, seams.settings.sale_offer_days)
    found = next(((row, book) for row, book in offered if row.id == row_id), None)
    if found is None:
        await ctx.reply(_STALE)
        return
    row, book = found
    if not await bank_api.link_line(ctx.conn, key, row_id):
        await ctx.reply(_STALE)
        return
    buttons: tuple[Button, ...] = ()
    if not matching.within_auto_window(open_line.line.day, row.day):
        buttons = (Button(id=unknown.undo_id(key, row_id), title=ctx.texts[PIECES["offer_undo"]]),)
    await ctx.reply(
        _LINKED,
        concept=book.concept,
        date=names.date_text(row.day),
        buttons=buttons,
    )


async def _undo(ctx: ModuleContext, seams: Seams, key: bank_api.LineKey, row_id: int) -> None:
    """Remove the link of a sale line to ``row_id`` and reply (R-G45, E-D824)."""
    if bank_api.AREA not in ctx.areas:
        await ctx.reply("K-002", area=AREA_TITLES[bank_api.AREA])
        return
    if screens_difference.find_account(seams.settings, key[0]) is None:
        await ctx.reply(_STALE)
        return
    if not await bank_api.unlink_line(ctx.conn, key, row_id):
        await ctx.reply(_STALE)
        return
    await ctx.reply(_UNLINKED)


@step(_LOAN_STEP)
async def _loan_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the partner's name and write the loan row (R-G45, E-D739)."""
    await _typed_name(ctx, seams, text, "loan")


@step(_OTHER_STEP)
async def _other_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the typed concept and write it as the row (R-G45, E-D739)."""
    await _typed_name(ctx, seams, text, "other")


async def _typed_name(ctx: ModuleContext, seams: Seams, text: str, answer: Literal["loan", "other"]) -> None:
    key = _focus_key(ctx)
    if key is None:
        await ctx.set_focus(HOME, {})
        await ctx.reply(_STALE)
        return
    if await _open_line(ctx, seams, key) is None:
        await ctx.set_focus(HOME, {})
        return
    name = _clean_name(text)
    if not name:
        await _ask_typed(ctx, _LOAN_QUESTION if answer == "loan" else _NAME_QUESTION, key)
        return
    await ctx.set_focus(HOME, {})
    await _store(ctx, seams, _Reply(key, answer, ctx.person, name))


async def _open_line(ctx: ModuleContext, seams: Seams, key: bank_api.LineKey) -> bank_api.OpenLine | None:
    """Check the area, account and open line; reply why not and return None when refused (R-G45)."""
    if bank_api.AREA not in ctx.areas:
        await ctx.reply("K-002", area=AREA_TITLES[bank_api.AREA])
        return None
    open_line = await bank_api.open_line(ctx.conn, key)
    held = key in await capture_store.taken_lines(
        ctx.conn
    )  # a receipt or a proposal took it: the question is old (E-D877)
    if open_line is None or held or screens_difference.find_account(seams.settings, key[0]) is None:
        await ctx.reply(_STALE)
        return None
    return open_line


async def _ask_own(ctx: ModuleContext, key: bank_api.LineKey) -> None:
    buttons = (
        Button(id=unknown.button_id("xo", key), title=ctx.texts[PIECES["own_yes"]]),
        Button(id=unknown.button_id("xn", key), title=ctx.texts[PIECES["own_no"]]),
        Button(id=unknown.button_id("later", key), title=ctx.texts[PIECES["later"]]),
    )
    await ctx.reply(_OWN_QUESTION, buttons=buttons)


async def _ask_typed(ctx: ModuleContext, question: str, key: bank_api.LineKey) -> None:
    back = Button(id=unknown.button_id("ask", key), title=ctx.texts[PIECES["back"]])
    await ctx.reply(question, buttons=(back,))


async def _ask_plain(ctx: ModuleContext, seams: Seams, open_line: bank_api.OpenLine) -> None:
    account = screens_difference.find_account(seams.settings, open_line.code)
    if account is None:
        await ctx.reply(_STALE)
        return
    record, lines, buttons = unknown.question(ctx.texts, account, open_line, None)
    await ctx.reply(_BODY, record=record, lines=lines, buttons=buttons)


async def _skip(ctx: ModuleContext, seams: Seams, key: bank_api.LineKey) -> None:
    """Ask the next unanswered unknown line of ``key``'s month without storing anything (R-G45, E-D797).

    A line a captured receipt holds is not asked (R-G58).
    """
    accounts = {account.code: account for account in seams.settings.accounts}
    lines = await unknown.unheld(ctx.conn, await bank_api.open_lines(ctx.conn))
    found = unknown.next_in_month(lines, accounts, key)
    if found is None:
        await ctx.reply(_NO_MORE)
        return
    env = seams.env(ctx.timezone)
    ctx.after_commit(_question_job(env, _key(found), ctx.person))


async def _again(ctx: ModuleContext, seams: Seams, open_line: bank_api.OpenLine) -> None:
    prior = await unknown.remembered(ctx.conn, open_line.line.direction, open_line.line.description)
    if prior is None:
        await ctx.reply(_STALE)
        return
    answer, counterpart = prior
    found = _REMEMBERED.get(answer)
    if found is None:
        await ctx.reply(_STALE)
        return
    key = _key(open_line)
    await _store(ctx, seams, _Reply(key, found, ctx.person, counterpart))


async def _store(ctx: ModuleContext, seams: Seams, reply: _Reply) -> None:
    env = seams.env(ctx.timezone)
    ctx.after_commit(_answer_job(env, reply))


def _answer_job(env: ExpensesEnv, reply: _Reply) -> Job:
    """Return the after-commit job that stores ``reply`` and asks the next line (R-G45)."""

    async def job(task: TaskContext) -> None:
        async with env.lock:
            await _answer(task, env, reply)

    return job


async def _answer(task: TaskContext, env: ExpensesEnv, reply: _Reply) -> None:
    async with task.transaction() as conn:
        open_line = await bank_api.open_line(conn, reply.key)
        account = None if open_line is None else screens_difference.find_account(env.settings, reply.key[0])
        held = reply.key in await capture_store.held_lines(conn)
        if open_line is None or account is None or held:
            await task.notify(conn, reply.person, _STALE)
            return
        await _record(task, conn, account, open_line, reply, env.settings.sale_offer_days)
    await unknown.ask_next(env, task)
    try:
        await book.append_pending(task.transaction, env.sheets, env.settings.book, task.now())
    except (StorageUnavailable, StorageRefused) as err:
        logger.warning(
            "expenses: the sheet is unavailable; the answered line waits for the sync (%s)",
            type(err).__name__,
        )


async def _record(
    task: TaskContext,
    conn: AsyncConnection[Any],
    account: Account,
    open_line: bank_api.OpenLine,
    reply: _Reply,
    days: int,
) -> None:
    line = open_line.line
    concept = _concept(task.texts, reply.answer, reply.counterpart)
    if concept is None:
        stored = await bank_api.answer_line(conn, reply.key, reply.answer)
        said = _SAID[reply.answer]
    else:
        code, year, month, nn = reply.key
        row_id = await book.record_movement(
            conn,
            book.NewMovement(
                account,
                reconcile.line_key(code, year, month, nn),
                line.day,
                line.direction,
                line.amount,
                concept,
                reply.answer == "exchange_own",
            ),
            actor=reply.person,
            now=task.now(),
        )
        stored = await bank_api.answer_line(
            conn, reply.key, reply.answer, counterpart=reply.counterpart, row_id=row_id
        )
        if reply.on_row is not None:
            await reply.on_row(conn, row_id)
        said = _RECORDED
    if not stored:
        raise RuntimeError("the unknown line was answered meanwhile")
    if concept is None:
        await task.notify(conn, reply.person, said)
        if reply.answer == "sale":
            await _offer(task, conn, account, open_line, reply.person, days)
    else:
        await task.notify(conn, reply.person, said, concept=concept)


async def _offer(
    task: TaskContext,
    conn: AsyncConnection[Any],
    account: Account,
    open_line: bank_api.OpenLine,
    person: str,
    days: int,
) -> None:
    """E-D824: after a sale answer, offer the matching book rows within ``days``, if any."""
    rows = await unknown.offered(conn, account, open_line, days)
    if not rows:
        return
    await task.notify(conn, person, _OFFER, buttons=unknown.offer_buttons(task.texts, _key(open_line), rows))


def _concept(texts: Mapping[str, str], answer: str, counterpart: str | None) -> str | None:
    """Return the book concept of a row-writing answer, or None when it writes no row (E-D739)."""
    if answer in ("exchange", "exchange_own"):
        return texts[PIECES["exchange"]]
    if answer == "loan":
        base = texts[PIECES["loan"]]
        return f"{base} -- {counterpart}" if counterpart else base
    if answer == "other":
        return counterpart or ""
    return None


def _focus_key(ctx: ModuleContext) -> bank_api.LineKey | None:
    state = {} if ctx.focus is None else ctx.focus.state
    raw = state.get(_LINE)
    return reconcile.parse_difference(raw) if isinstance(raw, str) else None


def _key(open_line: bank_api.OpenLine) -> bank_api.LineKey:
    return open_line.code, open_line.year, open_line.month, open_line.line.nn


def _clean_name(text: str) -> str:
    """Strip, collapse inner whitespace and cut a typed counterpart to 60 characters (R-G45, E-D738)."""
    return " ".join(text.split())[:_NAME_MAX]
