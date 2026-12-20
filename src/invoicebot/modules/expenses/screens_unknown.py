"""Answer an unknown bank line: what it is, and whether it moves money between own accounts (R-G45)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext, TaskContext
from invoicebot.kernel.screens import HOME
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book, reconcile, screens_difference, unknown
from invoicebot.modules.expenses.after import Job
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


@screen("lin")
async def _line(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Take the choice of an unknown line's button (R-G45, E-D738)."""
    found = unknown.parse_choice(arg)
    if found is None:
        return
    choice, key = found
    open_line = await _open_line(ctx, seams, key)
    if open_line is None:
        return
    if ctx.focus is not None and ctx.focus.step in (_LOAN_STEP, _OTHER_STEP):
        await ctx.set_focus(HOME, {})  # another button drops the name being asked
    if choice == "x":
        await _ask_own(ctx, key)
    elif choice == "loan":
        await ctx.set_focus(_LOAN_STEP, {_LINE: reconcile.line_key(*key)})
        await ctx.reply(_LOAN_QUESTION)
    elif choice == "oth":
        await ctx.set_focus(_OTHER_STEP, {_LINE: reconcile.line_key(*key)})
        await ctx.reply(_NAME_QUESTION)
    elif choice == "ask":
        await _ask_plain(ctx, seams, open_line)
    elif choice == "again":
        await _again(ctx, seams, open_line)
    elif choice in _ANSWERS:
        await _store(ctx, seams, _Reply(key, _ANSWERS[choice], ctx.person))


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
        await ctx.reply(_STALE)
        return
    if await _open_line(ctx, seams, key) is None:
        return
    name = _clean_name(text)
    if not name:
        await ctx.reply(_LOAN_QUESTION if answer == "loan" else _NAME_QUESTION)
        return
    await ctx.set_focus(HOME, {})
    await _store(ctx, seams, _Reply(key, answer, ctx.person, name))


async def _open_line(ctx: ModuleContext, seams: Seams, key: bank_api.LineKey) -> bank_api.OpenLine | None:
    """Check the area, account and open line; reply why not and return None when refused (R-G45)."""
    if bank_api.AREA not in ctx.areas:
        await ctx.reply("K-002", area=AREA_TITLES[bank_api.AREA])
        return None
    open_line = await bank_api.open_line(ctx.conn, key)
    if open_line is None or screens_difference.find_account(seams.settings, key[0]) is None:
        await ctx.reply(_STALE)
        return None
    return open_line


async def _ask_own(ctx: ModuleContext, key: bank_api.LineKey) -> None:
    buttons = (
        Button(id=unknown.button_id("xo", key), title=ctx.texts[PIECES["own_yes"]]),
        Button(id=unknown.button_id("xn", key), title=ctx.texts[PIECES["own_no"]]),
    )
    await ctx.reply(_OWN_QUESTION, buttons=buttons)


async def _ask_plain(ctx: ModuleContext, seams: Seams, open_line: bank_api.OpenLine) -> None:
    account = screens_difference.find_account(seams.settings, open_line.code)
    if account is None:
        await ctx.reply(_STALE)
        return
    record, lines, buttons = unknown.question(ctx.texts, account, open_line, None)
    await ctx.reply(_BODY, record=record, lines=lines, buttons=buttons)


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
        if open_line is None or account is None:
            await task.notify(conn, reply.person, _STALE)
            return
        await _record(task, conn, account, open_line, reply)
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
        said = _RECORDED
    if not stored:
        raise RuntimeError("the unknown line was answered meanwhile")
    if concept is None:
        await task.notify(conn, reply.person, said)
    else:
        await task.notify(conn, reply.person, said, concept=concept)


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
