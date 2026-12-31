"""File the supplier invoice an expense lacks when there is no doubt, else ask which one it is (R-G20).

The searches run outside a transaction. Filing re-checks everything it rests on while the expense row is
locked, because a person may have acted meanwhile.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import Button
from invoicebot.kernel import capture_lookup
from invoicebot.kernel.log import error_where
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import (
    after,
    api,
    book,
    candidates,
    capture_rest,
    capture_store,
    changes,
    expenses,
    mail_origin,
    names,
    rights,
    screens,
)
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.candidates import Candidate, Mailed
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.records import Expense, ExpensesEnv
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]

#: Document rows of one GA-020 page; "Más", "Volver", "Ninguno" and "Después" follow, 10 rows in all
#: (R-K16, R-K45, R-K46).
_PAGE = 6
#: Fewer when some came by mail: each of those adds its sender and subject to the message (E-D191).
_MAIL_PAGE = 3
_ACTOR = "bot"
_ASKED = "invoice_asked"
_OFFERED = "invoice_offered"
_DECLINED = "invoice_declined"

_WAITING_SQL = """
    SELECT e.id AS expense_id, e.number, e.created_by, e.created_at, e.party_id, p.ruc, p.short_name
    FROM expenses_expenses e JOIN catalog_parties p ON p.id = e.party_id
    WHERE e.state = 'open' AND e.invoice_state = 'missing' AND p.ruc IS NOT NULL
      AND (%(only)s::bigint IS NULL OR e.id = %(only)s)
    ORDER BY e.id
"""
_LOCK_SQL = (
    "SELECT party_id FROM expenses_expenses "
    "WHERE id = %s AND state = 'open' AND invoice_state = 'missing' FOR UPDATE"
)

type Check = Callable[[Conn, int, Candidate], Awaitable[bool]]


@dataclass(frozen=True)
class _Waiting:
    expense_id: int
    number: str
    created_by: str
    created_at: datetime
    party_id: int
    ruc: str
    short_name: str

    def since(self, env: ExpensesEnv) -> date:
        return searched_from(env, self.created_at)


def searched_from(env: ExpensesEnv, created_at: datetime) -> date:
    """Return the earliest date of an invoice of an expense opened at ``created_at`` (R-G20)."""
    return created_at.astimezone(env.tz).date() - timedelta(days=env.settings.invoice_days_before)


async def run(env: ExpensesEnv, task: TaskContext) -> bool:
    """Search for every open expense whose invoice is missing and whose vendor has a RUC.

    Returns False when the mailbox or Drive left something for the next run.
    """
    complete = True
    left = 0
    left_where = ""
    left_type = ""
    by_ruc: dict[str, list[_Waiting]] = {}
    for expense in await _waiting(task):
        by_ruc.setdefault(expense.ruc, []).append(expense)
    for ruc, group in by_ruc.items():
        async with env.search_lock:
            mail = await _from_mail(env, ruc, min(expense.since(env) for expense in group), task.now())
            complete = complete and mail is not None
            for expense in group:
                try:
                    await _search(env, task, expense, mail or [])
                except StorageUnavailable as err:
                    left += 1
                    left_where = left_where or error_where(err)
                    left_type = left_type or type(err).__name__
                    complete = False
    if left:
        logger.warning(
            "expenses invoices: %d invoice(s) left for the next run (%s at %s)",
            left,
            left_type,
            left_where,
        )
    return complete


async def _waiting(task: TaskContext, only: int | None = None) -> list[_Waiting]:
    async with task.transaction() as conn, conn.cursor(row_factory=class_row(_Waiting)) as cur:
        await cur.execute(_WAITING_SQL, {"only": only})
        return await cur.fetchall()


async def _from_mail(env: ExpensesEnv, ruc: str, since: date, now: datetime) -> list[Mailed] | None:
    """Return what the mailbox holds for ``ruc``, or None when it could not be read."""
    if env.mail is None:
        return []
    try:
        messages = await env.mail.find(ruc, since)
    except StorageUnavailable as err:
        logger.warning(
            "expenses invoices: the mailbox could not be read (%s at %s)",
            type(err).__name__,
            error_where(err),
        )
        return None
    return await candidates.mailed(
        messages, env.reader, ruc, candidates.company_on(env.company_ruc, now, env.tz)
    )


async def _search(env: ExpensesEnv, task: TaskContext, expense: _Waiting, mail: Sequence[Mailed]) -> None:
    found = await _not_asked(task, expense, await _found(env, task, expense, mail))
    if not found:
        return
    if len(found) == 1 and await file_candidate(env, task, expense.expense_id, found[0], only_if=certain):
        return
    await _ask(task, expense, found)


async def _found(
    env: ExpensesEnv, task: TaskContext, expense: _Waiting, mail: Sequence[Mailed]
) -> list[Candidate]:
    """Return the candidates of ``expense``: one per number, none already on an expense."""
    since = expense.since(env)
    async with task.transaction() as conn:
        delivered = await capture_lookup.delivered(conn, expense.ruc, since)
        merged = candidates.merge(
            candidates.captured(delivered), [m.candidate for m in mail if m.received >= since]
        )
        # A mailed number capture holds and has not delivered is on its way there (inbox R-I19): not offered.
        in_flight = await capture_lookup.held(conn, expense.ruc, [c.doc for c in merged if c.mailed])
        return [
            c
            for c in merged
            if not (c.mailed and (h := in_flight.get(c.doc)) is not None and not h.delivered)
            and not await changes.number_taken(conn, expense.party_id, c.doc)
        ]


async def _not_asked(task: TaskContext, expense: _Waiting, found: list[Candidate]) -> list[Candidate]:
    """Leave out what the capture flow asked about for ``expense`` or a person refused for it (R-G63).

    Only the daily search steps aside, captured and mailed copies alike: a GA-020 already sent keeps
    listing and filing the document.
    """
    if not found:
        return found
    async with task.transaction() as conn:
        asked = await capture_store.asked_docs(conn, expense.ruc, expense.expense_id)
    return [candidate for candidate in found if candidate.doc not in asked]


async def _again(
    env: ExpensesEnv, task: TaskContext, expense_id: int
) -> tuple[_Waiting | None, list[Candidate], bool]:
    """Search once more for one expense, if it still waits for its invoice (D5).

    The last value tells that the mailbox could not be read, so what is missing may still be there.
    """
    for expense in await _waiting(task, expense_id):
        mail = await _from_mail(env, expense.ruc, expense.since(env), task.now())
        return expense, await _found(env, task, expense, mail or []), mail is None
    return None, [], False


def _one_at_a_time(env: ExpensesEnv, job: after.Job) -> after.Job:
    async def waited(task: TaskContext) -> None:
        async with env.search_lock:
            await job(task)

    return waited


def pick(
    env: ExpensesEnv,
    expense_id: int,
    doc: str,
    *,
    person: str,
    typed: tuple[Decimal, str] | None = None,
    offer: Callable[[TaskContext, int], Awaitable[None]] | None = None,
) -> after.Job:
    """Return the job that files the number ``person`` chose, with the total they ``typed`` if it has none.

    ``offer`` asks about registering it in capture, once a mailed one is filed (R-W19).
    """

    async def file_it(task: TaskContext) -> None:
        expense, found, mail_down = await _again(env, task, expense_id)
        if expense is None:
            return
        candidate = next((c for c in found if c.doc == doc), None)
        if candidate is not None and await _changed(task, expense, candidate):
            # Show what the number holds now; that question's rows can then be picked.
            offset = found.index(candidate) // _page(found) * _page(found)
            async with task.transaction() as conn:
                await _send_question(task, conn, person, expense, found, offset)
            return
        if candidate is not None and candidate.total is None and typed is not None:
            candidate = replace(candidate, total=typed[0], currency=typed[1])
        if candidate is None or candidate.total is None:
            logger.info("expenses invoices: the chosen invoice is not there to file")
            if mail_down:
                await _say_not_filed(task, person, doc)
            return
        try:
            filed = await file_candidate(env, task, expense_id, candidate, person=person)
        except StorageUnavailable:
            logger.warning("expenses invoices: Drive is unavailable; the chosen invoice was not filed")
            await _say_not_filed(task, person, doc)
            return
        if filed and candidate.mailed and offer is not None:
            await offer(task, expense_id)

    return _one_at_a_time(env, file_it)


async def _fingerprint(candidate: Candidate) -> dict[str, str | None]:
    """Return what a person is shown of ``candidate`` and the file behind it."""
    try:
        digest = hashlib.sha256(await _data(candidate)).hexdigest()
    except OSError:
        digest = None
    total = None if candidate.total is None else str(candidate.total)
    return {"sha256": digest, "total": total, "currency": candidate.currency}


async def _changed(task: TaskContext, expense: _Waiting, candidate: Candidate) -> bool:
    """Whether the number no longer holds what the latest question offered under it (E-D093)."""
    async with task.transaction() as conn:
        cur = await conn.execute(
            "SELECT detail - 'doc' FROM k_audit WHERE module = 'expenses' AND action = %s "
            "AND subject = %s AND detail->>'doc' = %s ORDER BY id DESC LIMIT 1",
            (_OFFERED, f"expense:{expense.number}", candidate.doc),
        )
        offered = await cur.fetchone()
    return offered is not None and offered[0] != await _fingerprint(candidate)


async def _say_not_filed(task: TaskContext, person: str, doc: str) -> None:
    """Tell ``person`` their pick did not land: GA-020's buttons still work, and it is not asked twice."""
    async with task.transaction() as conn:
        await task.notify(conn, person, "GA-038", doc=doc)


def next_page(env: ExpensesEnv, expense_id: int, offset: int, *, person: str) -> after.Job:
    """Return the job that sends ``person`` the rows of GA-020 from ``offset``."""

    async def send(task: TaskContext) -> None:
        expense, found, _mail_down = await _again(env, task, expense_id)
        if expense is None or len(found) <= offset:
            return
        async with task.transaction() as conn:
            await _send_question(task, conn, person, expense, found, offset)

    return _one_at_a_time(env, send)


async def decline(conn: Conn, expense: Expense, *, person: str, now: datetime) -> None:
    """Record that none of the offered invoices is the expense's; their numbers are not offered again."""
    await conn.execute(_LOCK_SQL, (expense.id,))  # a filing under way finishes first
    cur = await conn.execute(
        "SELECT detail->>'doc' FROM k_audit WHERE module = 'expenses' AND action = %s AND subject = %s",
        (_OFFERED, f"expense:{expense.number}"),
    )
    docs = sorted({row[0] for row in await cur.fetchall()})  # the numbers a person was shown
    await audit_change(conn, now, person, _DECLINED, expense.number, {"docs": docs})


async def certain(conn: Conn, expense_id: int, candidate: Candidate) -> bool:
    """Whether nobody needs to look: not mailed, paid in full, no other expense waiting, not declined.

    The expense's confirmed tip is no part of its invoice (R-G59): paid in full is the total plus the tip.
    E-D093, E-D088: what a person said is not the expense's invoice is never filed without them.
    """
    if candidate.mailed or candidate.total is None or candidate.currency is None:
        return False
    declined = await conn.execute(
        "SELECT 1 FROM k_audit a JOIN expenses_expenses e ON a.subject = 'expense:' || e.number "
        "WHERE e.id = %s AND a.module = 'expenses' AND a.action = %s AND a.detail->'docs' ? %s",
        (expense_id, _DECLINED, candidate.doc),
    )
    if await declined.fetchone() is not None:
        return False
    expense = await expenses.get(conn, expense_id)
    tip = (expense.tip if expense is not None else None) or Decimal(0)
    if await changes.paid(conn, expense_id) != {candidate.currency: candidate.total + tip}:
        return False
    cur = await conn.execute(
        "SELECT count(*) FROM expenses_expenses WHERE state = 'open' AND invoice_state = 'missing' "
        "AND party_id = (SELECT party_id FROM expenses_expenses WHERE id = %s)",
        (expense_id,),
    )
    return await cur.fetchone() == (1,)


async def file_candidate(
    env: ExpensesEnv,
    task: TaskContext,
    expense_id: int,
    candidate: Candidate,
    *,
    only_if: Check | None = None,
    person: str | None = None,
) -> bool:
    """File ``candidate`` on the expense, rewrite its book rows and say so (GA-019).

    ``person`` is whoever chose it; without one the filing is the bot's own, in the owner's name. The PDF
    of a captured receipt is not uploaded again: the Drive file the reader uploaded is moved into the
    expense's folder, and the candidate's bytes are saved only when that file cannot be moved (E-D882).
    The photos and the XML the reader uploaded for that receipt move with it.

    Returns False, with nothing written, when the expense no longer waits for an invoice, the number is
    already filed, ``only_if`` refuses or the PDF is gone.

    Raises:
        StorageUnavailable: Drive could not save the PDF; nothing is recorded.
    """
    try:
        data = await _data(candidate)
    except OSError:
        logger.warning("expenses invoices: a captured PDF could not be read")
        return False
    async with env.lock:
        async with task.transaction() as conn:
            locked = await (await conn.execute(_LOCK_SQL, (expense_id,))).fetchone()
            if locked is None or await changes.number_taken(conn, locked[0], candidate.doc):
                return False
            if only_if is not None and not await only_if(conn, expense_id, candidate):
                return False
            filer = person or task.owner
            reader_pdf = None
            if candidate.capture_id is not None:
                reader_pdf = await capture_lookup.drive_pdf(conn, candidate.capture_id)
            await api.file_document(
                conn,
                rights.OWNER_AREAS,
                env,
                person=filer,
                expense_id=expense_id,
                kind="invoice",
                label=None,
                data=data,
                ext="pdf",
                mime="application/pdf",
                invoice=(candidate.kind, candidate.doc, candidate.total, candidate.currency),
                now=task.now(),
                move_from=reader_pdf,
            )
            if candidate.capture_id is not None:
                receipt = capture_rest.Receipt(candidate.capture_id, candidate.doc, filer)
                await capture_rest.file_rest(env, conn, receipt, expense_id, task.now())
        await _rewrite(env, task, expense_id, person)
    await _tell_filed(task, expense_id, candidate, person)
    return True


async def _data(candidate: Candidate) -> bytes:
    if isinstance(candidate.pdf, Path):
        return await asyncio.to_thread(candidate.pdf.read_bytes)
    return candidate.pdf


async def _rewrite(env: ExpensesEnv, task: TaskContext, expense_id: int, person: str | None) -> None:
    """Rewrite the rows now; identical ones are asked of ``person``, else of every holder (R-G16)."""
    try:
        result = await book.rewrite_expense(
            task.transaction, env.sheets, env.settings.book, expense_id, task.now()
        )
    except StorageUnavailable:
        logger.warning("expenses invoices: the book rewrite is left for the sync")
        return
    for row, found in result.ambiguous:
        async with task.transaction() as conn:
            people = [person] if person else sorted(await task.holders(conn, rights.AREA))
            unasked = [p for p in people if not await after.was_asked(conn, row.id, p)]
        for asked in unasked:
            await after.ask_which(task, row, found, asked)


async def _tell_filed(task: TaskContext, expense_id: int, candidate: Candidate, chooser: str | None) -> None:
    async with task.transaction() as conn:
        expense = await expenses.get(conn, expense_id)
        if expense is None or candidate.total is None or candidate.currency is None:
            return
        holders = await task.holders(conn, rights.AREA)
        short_name = await _short_name(conn, expense)
        creator = {expense.created_by} if expense.created_by in holders else set()
        for person in sorted(creator | {task.owner, chooser or task.owner}):
            await task.notify(
                conn,
                person,
                "GA-019",
                doc=candidate.doc,
                vendor=short_name,
                total=names.money(candidate.total, candidate.currency),
                number=expense.number,
                concept=book.concept_of(expense),
            )


async def _short_name(conn: Conn, expense: Expense) -> str:
    cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE id = %s", (expense.party_id,))
    row = await cur.fetchone()
    return "" if row is None else str(row[0])


def _page(found: Sequence[Candidate]) -> int:
    return _MAIL_PAGE if any(c.mailed for c in found) else _PAGE


def rows(
    expense_id: int, found: Sequence[Candidate], texts: Mapping[str, str], offset: int = 0
) -> tuple[Button, ...]:
    """Return one page of GA-020's list: documents, "Más" or "Volver", "Ninguno" and "Después" (R-K45)."""
    size = _page(found)
    page = [
        Button(
            # A row with no total leads to the question of its total first.
            id=f"{screens.PREFIX}{'invt' if c.total is None else 'inv'}_{expense_id}_{c.doc}",
            title=c.doc,
            description=None if c.total is None or c.currency is None else names.money(c.total, c.currency),
        )
        for c in found[offset : offset + size]
    ]
    page.extend(
        page_turns(
            offset,
            len(found) > offset + size,
            screens.button(f"invmore_{expense_id}_{offset + size}", texts[PIECES["more"]]),
            screens.button(f"invmore_{expense_id}_0", texts[PIECES["back"]]),
        )
    )
    page.append(screens.button(f"invnone_{expense_id}", texts[PIECES["none_of_these"]]))
    page.append(screens.later_button(texts))
    return tuple(page)


async def _ask(task: TaskContext, expense: _Waiting, found: Sequence[Candidate]) -> None:
    """Send GA-020, only when a number appears that no earlier question held (D5)."""
    async with task.transaction() as conn:
        if await (await conn.execute(_LOCK_SQL, (expense.expense_id,))).fetchone() is None:
            return
        docs = [candidate.doc for candidate in found]
        if (await asked_about(conn, expense.number)).issuperset(docs):
            return
        holders = await task.holders(conn, rights.AREA)
        await audit_change(conn, task.now(), _ACTOR, _ASKED, expense.number, {"docs": docs})
        person = expense.created_by if expense.created_by in holders else task.owner
        await _send_question(task, conn, person, expense, found)


async def asked_about(conn: Conn, number: str) -> frozenset[str]:
    """Return the invoice numbers GA-020 has already asked about for the expense ``number`` (D5)."""
    cur = await conn.execute(
        "SELECT detail->'docs' FROM k_audit WHERE module = 'expenses' AND action = %s AND subject = %s",
        (_ASKED, f"expense:{number}"),
    )
    return frozenset(doc for row in await cur.fetchall() for doc in row[0])


async def _send_question(
    task: TaskContext,
    conn: Conn,
    person: str,
    expense: _Waiting,
    found: Sequence[Candidate],
    offset: int = 0,
) -> None:
    page = found[offset : offset + _page(found)]
    for candidate in page:
        detail = {"doc": candidate.doc, **await _fingerprint(candidate)}
        await audit_change(conn, task.now(), _ACTOR, _OFFERED, expense.number, detail)
    paid = await changes.paid(conn, expense.expense_id)
    await task.notify(
        conn,
        person,
        "GA-020",
        buttons=rows(expense.expense_id, found, task.texts, offset),
        vendor=cut(expense.short_name),
        mail=mail_origin.block(page, task.texts),
        number=expense.number,
        paid=", ".join(names.money(paid[c], c) for c in sorted(paid)) or task.texts[PIECES["no_payments"]],
    )
