"""Read one listed mail and register its receipt from abroad by itself, or ask (R-G81, R-I25, E-D894).

The inbox's task finds the mails worth reading and calls this once for each, in its own run: a failure here
(the mailbox, Drive, the reader) leaves that mail pending and the next ones still run. The pure rules are
:func:`mail_auto.decide`; this module only reads what they need, and writes everything in one transaction.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, Protocol
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.files import MediaFile, agrees
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    after,
    changes,
    drive,
    mail_auto,
    mail_auto_notice,
    mail_receipt,
    reading,
    rights,
)
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.door import short_name
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR, Ask, Auto, Book, Holder, Last, MailFacts
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment
from invoicebot.modules.expenses.screens import Seams
from invoicebot.modules.expenses.settings import Account

logger = logging.getLogger(__name__)
type Conn = AsyncConnection[Any]

#: What :func:`register` says happened to the mail.
OFF: Final = "off"
GONE: Final = "gone"
ASKED: Final = "asked"
REGISTERED: Final = "registered"

_MODULE: Final = "expenses"
#: What one mail may cost the reader: its first PDFs, none of them larger than this.
MAX_PDFS: Final = 5
MAX_PDF_BYTES: Final = 10 * 1024 * 1024
#: The longest the mailbox may take to give a mail's files, and the reader to read one of them.
_MAILBOX_SECONDS: Final = 120
_READER_SECONDS: Final = 120
#: A standing expense of the same amount within this many days, still without its invoice, is a doubt.
_SAME_DAYS: Final = 5
_MAIL_STATE_ASKED: Final = "asked"
_MAIL_STATE_REGISTERED: Final = "registered"


class CreateAndFile(Protocol):
    """Open an expense with its one payment and file a receipt as its invoice (the api gives this)."""

    async def __call__(  # noqa: PLR0913  # one act
        self,
        conn: Conn,
        env: ExpensesEnv,
        *,
        party_id: int,
        short_name: str,
        category_id: int,
        payment: NewPayment,
        receipt_no: str,
        data: bytes,
        now: datetime,
    ) -> Expense:
        """Write the expense and its receipt; the caller's savepoint takes them back on any error."""
        ...


@dataclass(frozen=True)
class Ops:
    """What this module takes from the expenses api, so that it need not import the api (which imports it)."""

    create_and_file: CreateAndFile
    #: Raised by ``create_and_file`` when the seller's number is on another expense.
    already_filed: type[Exception]


@dataclass(frozen=True)
class Result:
    """What :func:`register` did: ``outcome`` is a constant above; ``expense`` is set when registered."""

    outcome: str
    expense: Expense | None = None
    auto: Auto | None = None


@dataclass(frozen=True)
class Paper:
    """The paper chosen from a mail: what the rules found and the text the seller's name is looked for in."""

    choice: mail_receipt.Choice
    text: str = ""
    #: More than one paid receipt, more PDFs than are read, or one left out: the rules ask (R-G81).
    untidy: bool = False


async def _read_all(seams: Seams, files: tuple[MediaFile, ...], today: date) -> Paper:
    """Read the mail's first PDFs and choose its paid receipt; a non-PDF or a too large file is left out."""
    done: list[tuple[MediaFile, reading.ProofReading]] = []
    texts: dict[int, str] = {}
    if seams.reader is None:
        return Paper(mail_receipt.choose(done))
    pdfs = [file for file in files if file.mime == drive.mime_of("pdf") and agrees(file.data, "pdf")]
    readable = [file for file in pdfs if len(file.data) <= MAX_PDF_BYTES]
    untidy = len(pdfs) > MAX_PDFS or len(readable) < len(pdfs)
    for file in readable[:MAX_PDFS]:
        async with asyncio.timeout(_READER_SECONDS):
            text = (await seams.reader.read(file)).text
        texts[id(file)] = text
        done.append((file, reading.read_proof(text, today)))
    choice = mail_receipt.choose(done)
    paid = [found for _, found in done if found.receipt_no is not None and found.paid]
    return Paper(
        choice,
        "" if choice.file is None else texts[id(choice.file)],
        untidy or len({found.receipt_no for found in paid}) > 1,
    )


async def _holders(conn: Conn, address: str) -> tuple[Holder, ...]:
    """The visible vendors that list the mail's sender, as the decision needs them."""
    if not address:
        return ()
    found = await catalog.vendors_holding_address(conn, rights.OWNER_AREAS, address)
    return tuple(
        Holder(
            each.party_id,
            (each.short_name, *(() if not each.legal_name else (each.legal_name,))),
            each.has_ruc,
            each.listed_at,
        )
        for each in found
    )


def _names_of(holders: tuple[Holder, ...]) -> str | None:
    """The vendors' short names for a message, or None when no vendor lists the address."""
    return ", ".join(each.names[0] for each in holders) or None


async def _last(conn: Conn, seams: Seams, party_id: int) -> Last | None:
    """What the seller's earlier expenses give: the last confirmed receipt, the last account and category.

    The confirmed amount is that of the latest standing expense a PERSON made, never an automatic one, so a
    run of small steps cannot drift away from it (R-G81). The account and the category are those of the
    latest standing expense of any kind, and are None when they cannot be used any more.
    """
    cur = await conn.execute(
        "SELECT invoice_total, invoice_currency FROM expenses_expenses"
        " WHERE party_id = %s AND state <> 'cancelled' AND created_by <> %s"
        " AND invoice_total IS NOT NULL AND invoice_currency IS NOT NULL"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (party_id, AUTO_ACTOR),
    )
    confirmed = await cur.fetchone()
    cur = await conn.execute(
        "SELECT e.category_id, (SELECT p.account_code FROM expenses_payments p"
        " WHERE p.expense_id = e.id AND p.direction = 'out' ORDER BY p.id LIMIT 1)"
        " FROM expenses_expenses e WHERE e.party_id = %s AND e.state <> 'cancelled'"
        " ORDER BY e.created_at DESC, e.id DESC LIMIT 1",
        (party_id,),
    )
    latest = await cur.fetchone()
    if confirmed is None or latest is None:
        return None
    currency = str(confirmed[1])
    account = _account(seams, latest[1], currency)
    categories = {each.id for each in await catalog.categories(conn, rights.OWNER_AREAS, "expenses")}
    return Last(
        currency,
        Decimal(confirmed[0]),
        None if account is None else account.code,
        int(latest[0]) if int(latest[0]) in categories else None,
    )


def _account(seams: Seams, code: object, currency: str) -> Account | None:
    """The configured, active account with this code in this currency, or None."""
    return next(
        (a for a in seams.settings.accounts if a.code == code and a.active and a.currency == currency), None
    )


async def _in_book(conn: Conn, number: str) -> bool:
    """Whether a row of the book, typed by hand or not, holds this number in its concept (R-G81).

    Only letters and digits are compared, so ``GNMRPTKA 0001`` and ``GNMRPTKA-0001`` are one number. A hand
    typed row names no seller, so the search is over the whole book: it can only ask too much, never too
    little.
    """
    wanted = changes.normal_number(number)
    if not wanted:
        return False
    cur = await conn.execute(
        "SELECT 1 FROM expenses_book_rows WHERE state <> 'gone'"
        " AND strpos(upper(regexp_replace(concept, '[^A-Za-z0-9]', '', 'g')), %s) > 0 LIMIT 1",
        (wanted,),
    )
    return await cur.fetchone() is not None


async def _refused_number(conn: Conn, party_id: int, number: str) -> bool:
    """Whether the seller's number was on an automatic expense the admin annulled or corrected (R-G81)."""
    cur = await conn.execute(
        "SELECT 1 FROM expenses_expenses e WHERE e.party_id = %s AND e.state = 'cancelled'"
        " AND e.created_by = %s"
        " AND upper(regexp_replace(e.invoice_doc, '[^A-Za-z0-9]', '', 'g')) = %s LIMIT 1",
        (party_id, AUTO_ACTOR, changes.normal_number(number)),
    )
    return await cur.fetchone() is not None


async def _open_same(conn: Conn, party_id: int, found: reading.ProofReading) -> bool:
    """Whether the seller has a standing expense of this amount, a few days apart, with no invoice yet."""
    if found.amount is None or found.currency is None or found.paid_on is None:
        return False
    cur = await conn.execute(
        "SELECT 1 FROM expenses_expenses e JOIN expenses_payments p ON p.expense_id = e.id"
        " WHERE e.party_id = %s AND e.state <> 'cancelled' AND e.invoice_state = 'missing'"
        " AND p.direction = 'out' AND p.amount = %s AND p.currency = %s"
        " AND abs(p.paid_on - %s) <= %s LIMIT 1",
        (party_id, found.amount, found.currency, found.paid_on, _SAME_DAYS),
    )
    return await cur.fetchone() is not None


async def _asked(
    task: TaskContext, conn: Conn, seams: Seams, entry_id: int, ask: Ask, vendor: str | None
) -> None:
    """Leave the mail pending with its button, once: record it, and tell the admin unless it is not theirs.

    One address tells the admin once a day: the later mails it asks about keep their button and say nothing.
    """
    assert seams.mail_door is not None  # noqa: S101  # nosec B101  # register() returns OFF without one
    await seams.mail_door.auto_done(conn, entry_id, _MAIL_STATE_ASKED)
    entry = store.AuditEntry(
        AUTO_ACTOR, _MODULE, "abroad_auto_asked", f"mail:{entry_id}", {"reason": ask.reason}
    )
    await store.audit(conn, task.now(), entry)
    if not ask.silent and vendor is not None and await seams.mail_door.auto_told(conn, entry_id, task.now()):
        await mail_auto_notice.ask(task, conn, entry_id, ask, vendor)


async def register(task: TaskContext, seams: Seams, entry_id: int, ops: Ops) -> Result:
    """Decide one listed mail and register its receipt when every rule holds; else ask (R-G81).

    The mail's files are read once, outside any transaction; the expense, the receipt's filing, the link and
    the mail's state are then written in one, so a failure leaves the mail as it was.

    Raises:
        StorageUnavailable: the mailbox or Drive failed; nothing was written, the caller counts a try.
    """
    expenses_task = task.as_module(_MODULE)
    door = seams.mail_door
    if expenses_task is None or door is None or seams.company_mail is None or seams.reader is None:
        return Result(OFF)
    async with task.transaction() as conn:
        ref = await door.pending(conn, entry_id)
        holders = () if ref is None else await _holders(conn, ref.sender)
    if ref is None:
        return Result(GONE)
    early = mail_auto.check_sender(MailFacts(ref.verified, ref.received_at, holders))
    if isinstance(early, Ask):
        async with task.transaction() as conn:
            await _asked(expenses_task, conn, seams, entry_id, early, _names_of(holders))
        return Result(ASKED)
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    async with seams.slots.hold():
        async with asyncio.timeout(_MAILBOX_SECONDS):
            files = await seams.company_mail.attachments(ref.message_id)
        paper = await _read_all(seams, files, today)
    return await _decide_and_save(expenses_task, seams, entry_id, paper, ops)


async def _decide_and_save(task: TaskContext, seams: Seams, entry_id: int, paper: Paper, ops: Ops) -> Result:
    """Decide again inside the transaction that saves, so what was decided is what is written."""
    assert seams.mail_door is not None  # noqa: S101  # nosec B101  # register() returns OFF without one
    door = seams.mail_door
    async with task.transaction() as conn:
        ref = await door.pending(conn, entry_id, lock=True)
        if ref is None:
            return Result(GONE)
        holders = await _holders(conn, ref.sender)
        facts = MailFacts(ref.verified, ref.received_at, holders)
        picked = paper.choice
        found = picked.found
        number = None if found is None else found.receipt_no
        held = mail_auto.check_sender(facts)
        name = _names_of(holders)
        last = await _last(conn, seams, held.party_id) if isinstance(held, Holder) else None
        found_any = picked.found
        book = Book()
        if isinstance(held, Holder) and number is not None and found_any is not None:
            book = Book(
                number_taken=await changes.number_taken(conn, held.party_id, number),
                in_book=await _in_book(conn, number),
                refused_number=await _refused_number(conn, held.party_id, number),
                open_same=await _open_same(conn, held.party_id, found_any),
                closed_months=frozenset(
                    await bank_api.closed_months(conn) | await bank_api.matched_months(conn)
                ),
            )
        verdict = mail_auto.decide(
            facts,
            picked,
            paper.text,
            last,
            book=book,
            limit_percent=seams.settings.auto_receipt_limit_percent,
            untidy=paper.untidy,
        )
        if isinstance(verdict, Ask):
            await _asked(task, conn, seams, entry_id, verdict, name)
            return Result(ASKED)
        expense = await _save(task, conn, seams, entry_id, verdict, picked, ops)
        if isinstance(expense, Ask):
            await _asked(task, conn, seams, entry_id, expense, name)
            return Result(ASKED)
    await _after(task, seams, expense)
    account = _account(seams, verdict.account_code, verdict.currency)
    await mail_auto_notice.registered(
        task, expense, verdict, account_name="" if account is None else account.name
    )
    return Result(REGISTERED, expense, verdict)


async def _save(  # noqa: PLR0913  # one act, each value is needed by its own step
    task: TaskContext,
    conn: Conn,
    seams: Seams,
    entry_id: int,
    auto: Auto,
    picked: mail_receipt.Choice,
    ops: Ops,
) -> Expense | Ask:
    """Open the expense, file the receipt and link the mail in one savepoint; an ``Ask`` when it cannot."""
    assert seams.mail_door is not None  # noqa: S101  # nosec B101  # register() returns OFF without one
    assert picked.file is not None  # noqa: S101  # nosec B101  # decide() asked otherwise
    door = seams.mail_door
    env = seams.env(task.timezone)
    now = task.now()
    account = _account(seams, auto.account_code, auto.currency)
    if account is None:
        return Ask(mail_auto.STALE_LAST)
    payment = NewPayment(auto.amount, auto.currency, auto.paid_on, account, proof_ext=None)
    # The slot first, so at most two wait for the lock with a connection in hand; the savepoint takes the
    # whole of it back when Drive, the link or the filing fails (as R-G78's own save does).
    try:
        async with seams.slots.hold(), env.lock, conn.transaction():
            # The number is held only after env.lock, the order every filing keeps (no deadlock), and what
            # the decision read is read again under it: a saver of the same number that committed first wins.
            again = await _still_new(conn, auto)
            if again is not None:
                return again
            expense = await ops.create_and_file(
                conn,
                env,
                party_id=auto.party_id,
                short_name=short_name(auto.name),
                category_id=auto.category_id,
                payment=payment,
                receipt_no=auto.receipt_no,
                data=picked.file.data,
                now=now,
            )
            await door.link(conn, entry_id, expense.id, expense.number, by=AUTO_ACTOR)
            await door.address_done(conn, entry_id)  # an automatic registration never lists an address
            await door.auto_done(conn, entry_id, _MAIL_STATE_REGISTERED)
            detail = {"mail": entry_id, "amount": str(auto.amount), "currency": auto.currency}
            await audit_change(conn, now, AUTO_ACTOR, "abroad_auto_registered", expense.number, detail)
    except ops.already_filed:
        return Ask(mail_auto.NUMBER_TAKEN)
    return expense


async def _still_new(conn: Conn, auto: Auto) -> Ask | None:
    """Hold the seller's number, then ask again whether a book or an annulled expense holds it (R-G81)."""
    await changes.lock_number(conn, auto.party_id, auto.receipt_no)
    if await changes.number_taken(conn, auto.party_id, auto.receipt_no):
        return Ask(mail_auto.NUMBER_TAKEN)
    if await _refused_number(conn, auto.party_id, auto.receipt_no):
        return Ask(mail_auto.REFUSED_NUMBER)
    if await _in_book(conn, auto.receipt_no):
        return Ask(mail_auto.NUMBER_IN_BOOK)
    return None


async def _after(task: TaskContext, seams: Seams, expense: Expense) -> None:
    """Bring the book up to date once the registration is committed; the usual sync retries a failure."""
    env = seams.env(task.timezone)
    try:
        await after.after_message(env, expense.id, person=AUTO_ACTOR, rewrite=False)(task)
    except Exception as err:  # the registration is saved; the sync retries the sheet (R-G9)
        logger.warning("automatic receipt %s: the book sync failed (%s)", expense.number, type(err).__name__)
