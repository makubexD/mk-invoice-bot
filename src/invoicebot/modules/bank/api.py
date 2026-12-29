"""The bank module's only public surface: other modules import this and nothing else of ``bank`` (R-G2).

E4a part 3's monthly check (R-G19) calls ``month_lines`` and appends each line's ``text`` to GA-023's
``{bank_lines}``; a line with ``ok=False`` is one of the check's items. ``build`` registers the module and
``open_statements`` is the Admin menu's way into it (R-G29).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import zip_files
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    ACCOUNTS,
    FILES,
    SCHEDULES,
    AccountKind,
    DayKind,
    FolderKind,
    LiveSection,
    Setting,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.notices import admins
from invoicebot.kernel.registry import (
    AREA_TITLES,
    FileOffer,
    FileSteps,
    Focus,
    Module,
    ModuleContext,
    ModuleOff,
    PeriodicTask,
    TaskContext,
)
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import backfill, ids, intake, store
from invoicebot.modules.bank.checks import BankLine, BookTotals, month_check
from invoicebot.modules.bank.handler import BankHandler
from invoicebot.modules.bank.mail import BankMail, file_mails
from invoicebot.modules.bank.names import fold, month_name, parse_file_name, statement_file_name
from invoicebot.modules.bank.new_account import bank_name_fits, example_file_name, new_account
from invoicebot.modules.bank.reminder import reminder_tasks
from invoicebot.modules.bank.settings import DEFAULT_FILE_NAME, BankAccount, BankSettings
from invoicebot.modules.bank.texts_es import (
    BANK,
    OFFER_QUESTION,
    OFFER_RELEASED,
    OFFER_YES,
    STATEMENTS,
)
from invoicebot.modules.bank.way import WAY_BACK

OPEN_ANSWERS: Final = store.OPEN_ANSWERS

__all__ = [
    "ACCOUNT_KEYS",
    "AREA",
    "NAME",
    "OPEN_ANSWERS",
    "OPEN_BUTTON_ID",
    "AccountFacts",
    "Answer",
    "BankLine",
    "BookTotals",
    "LineKey",
    "OpenLine",
    "StatementDifference",
    "StatementLine",
    "account_value_fits",
    "accounts_fit",
    "answer_difference",
    "answer_line",
    "answered_lines",
    "bank_name_fits",
    "build",
    "closed_months",
    "example_file_name",
    "fold",
    "freeable_lines",
    "host_accounts",
    "link_line",
    "linked_lines",
    "linked_rows",
    "mark_asked",
    "matched_months",
    "month_lines",
    "month_name",
    "new_account",
    "open_difference",
    "open_line",
    "open_lines",
    "open_statements",
    "release_links",
    "save_matches",
    "skip_lines",
    "statement_lines",
    "statement_rule",
    "statements_unread",
    "unlink_line",
    "unmatched_statements",
]

NAME = ids.NAME
AREA = ids.AREA
OPEN_BUTTON_ID = ids.OPEN
#: The prefix of the accounts' settings; a module that reads the accounts follows it (E-D253).
ACCOUNT_KEYS = "bank.accounts."
#: Room for words around the placeholders; the default pattern alone is 37 characters.
_FILE_NAME_MAX_CHARS = 60


class AccountFacts(BaseModel):
    """What another module reads of a company account; its statement keys stay the bank's."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    code: str
    name: str
    currency: Literal["PEN", "USD"]
    sheet_code: str
    active: bool = True


def host_accounts(erp: ErpConfig) -> Sequence[Any]:  # the host file's YAML
    """The accounts as ``erp.yaml`` gives them; a reader follows :data:`ACCOUNT_KEYS` for changes."""
    accounts: Sequence[Any] = erp.modules.get("bank", {}).get("accounts", [])
    return accounts


def account_value_fits(field: str, value: str) -> bool:
    """Whether one account's model takes ``value`` for ``field``, the other fields aside."""
    try:
        BankAccount.model_validate({field: value})
    except ValidationError as err:
        return all(error["loc"][:1] != (field,) for error in err.errors())
    return True


def accounts_fit(accounts: Sequence[Mapping[str, Any]]) -> bool:  # YAML
    """Whether these accounts are valid together, as the bank's model checks them (R-G30)."""
    try:
        # Any folder: only the accounts are asked about here.
        BankSettings.model_validate({"statements_folder_id": "root", "accounts": list(accounts)})
    except ValidationError:
        return False
    return True


def open_statements(areas: frozenset[str]) -> Button | None:
    """The "Estados de cuenta" button for a holder of ``admin``, else None (R-G29)."""
    return Button(id=OPEN_BUTTON_ID, title=STATEMENTS) if ids.AREA in areas else None


def _no_record(focus: Focus) -> str | None:  # noqa: ARG001  # FileSteps.record
    """A statement joins no record: the PDF itself says which account and month it is."""
    return None


def _account_settings(settings: BankSettings) -> tuple[Setting, ...]:
    """One setting per account of the host file: what of it /admin changes (R-A27)."""
    return tuple(
        Setting(f"{ACCOUNT_KEYS}{a.code}", ACCOUNTS, "BA-015", AccountKind(), "BA-016", code=a.code)
        for a in settings.accounts
    )


def _mail_task(
    mailbox: CompanyMail,
    poll_minutes: int,
    settings: LiveSection[BankSettings],
    seams: intake.Seams,
    reading: asyncio.Lock,
    max_bytes: int,
) -> PeriodicTask:
    """Return the task that files the statement mails waiting in the company mailbox (R-G51)."""
    return PeriodicTask(
        "bank_mail",
        timedelta(minutes=poll_minutes),
        partial(
            file_mails,
            mailbox=mailbox,
            live=settings,
            seams=seams,
            reading=reading,
            max_bytes=max_bytes,
        ),
    )


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the bank module: no command, one file step, the daily reminder, and with Gastos on
    the lines backfill and with mail wired the statement mails (R-G29, R-G32, R-G42, R-G51).

    Raises:
        ValueError: a seam the module needs is not wired, or ``modules.bank`` is missing or bad.
    """
    BankSettings.from_erp(erp)  # a bad section is named before what the server lacks
    if deps is None or deps.folders is None or deps.pdf_unlocker is None or deps.media is None:
        raise ModuleOff("bank needs Drive folders, the PDF unlocker and the media seam")
    items = (
        Setting("bank.statements_folder_id", FILES, "BA-012", FolderKind(deps.folders.look)),
        Setting("bank.file_name", FILES, "BA-040", TextKind(max_chars=_FILE_NAME_MAX_CHARS), "BA-041"),
        Setting("bank.mail_sender", FILES, "BA-039", TextKind(), "BA-042", owner_only=True),
        Setting("bank.reminder_day", SCHEDULES, "BA-013", DayKind()),
        Setting("bank.reminder_at", SCHEDULES, "BA-014", TimeKind()),
        Setting("bank.reminder_at_2", SCHEDULES, "BA-019", TimeKind()),
        *_account_settings(BankSettings.from_erp(erp)),
    )
    settings = LiveSection(erp.modules["bank"], BankSettings.model_validate, items)
    lines_on = "expenses" in erp.enabled
    seams = intake.Seams(
        deps.folders,
        deps.pdf_unlocker,
        deps.media,
        lines_on=lines_on,
        admins=admins(roles.owner_profile, roles.admin_profiles),
        unzip=(None if deps.media_limits is None else partial(zip_files.unpack, limits=deps.media_limits)),
    )
    reading = asyncio.Lock()
    mail_wired = erp.mail is not None and deps.company_mail is not None
    handler = BankHandler(settings, seams, reading, mail_wired)

    async def recognise(task: TaskContext, msg: InboundMessage) -> Mapping[str, object] | None:
        return await intake.recognise(task, msg, settings.current, seams, reading)

    async def take(ctx: ModuleContext, msg: InboundMessage) -> None:
        await intake.take_statement(ctx, msg, settings.current, seams, reading, held=True)

    offer = FileOffer(
        recognise=recognise,
        take=take,
        question=OFFER_QUESTION,
        yes=OFFER_YES,
        released=OFFER_RELEASED,
        record=ids.RECORD,
    )
    periodic = [backfill.backfill_task(settings, seams, reading)] if lines_on else []
    mail: BankMail | None = None
    if erp.mail is not None and deps.company_mail is not None:
        mail = BankMail(settings)
        periodic.append(
            _mail_task(
                deps.company_mail,
                erp.mail.poll_minutes,
                settings,
                seams,
                reading,
                deps.mail_pdf_bytes,
            )
        )
    return Module(
        name=NAME,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(),
        button_prefix=ids.PREFIX,
        handle=handler,
        catalog=BANK,
        way_back=WAY_BACK,
        daily=reminder_tasks(settings, deps.folders, mail_wired),
        periodic=tuple(periodic),
        files=FileSteps(
            frozenset({ids.WAITING}),
            _no_record,
            ids.WAITING,
            zips=deps.media_limits is not None,
        ),
        settings=settings,
        mail=mail,
        offer=offer,
    )


def statement_rule(
    accounts: Sequence[BankAccount], pattern: str = DEFAULT_FILE_NAME
) -> Callable[[str], tuple[int, str] | None]:
    """Return the rule that names a statement from its file name for the dry-run report (R-9.16).

    A name matching no account, or no account shape, gives ``None``.
    """

    def rule(file_name: str) -> tuple[int, str] | None:
        parsed = parse_file_name(file_name, accounts, pattern)
        if parsed is None:
            return None
        code, year, month = parsed
        account = next((account for account in accounts if account.code == code), None)
        if account is None:
            return None
        return year, statement_file_name(account, year, month, pattern)

    return rule


async def closed_months(conn: store.Conn) -> set[tuple[str, int, int]]:
    """Return the months closed without a statement, as ``(account_code, year, month)`` (R-G46, R-G47)."""
    return await store.closed_months(conn)


StatementLine = store.StatementLine
StatementDifference = store.StatementDifference
OpenLine = store.OpenLine
LineKey = store.LineKey
Answer = store.Answer


async def unmatched_statements(conn: store.Conn) -> list[tuple[str, int, int]]:
    """Return the read, unmatched statements as ``(account_code, year, month)``."""
    return await store.unmatched_statements(conn)


async def statement_lines(conn: store.Conn, code: str, year: int, month: int) -> list[StatementLine]:
    """Return the stored lines of one statement, ordered by ``nn``."""
    return await store.statement_lines(conn, code, year, month)


async def linked_rows(conn: store.Conn) -> set[int]:
    """Return the book row ids that any bank line holds, linked or asked (R-G43, R-G44)."""
    return await store.linked_rows(conn)


async def linked_lines(conn: store.Conn) -> list[tuple[str, int, Decimal]]:
    """Return the matched, unanswered bank lines as ``(account_code, book_row_id, amount)``."""
    return await store.linked_lines(conn)


async def open_difference(
    conn: store.Conn, code: str, year: int, month: int, nn: int
) -> StatementDifference | None:
    """Return the unanswered difference question of one line, or None (R-G44)."""
    return await store.open_difference(conn, code, year, month, nn)


async def answer_difference(
    conn: store.Conn, code: str, year: int, month: int, nn: int, answer: Literal["keep", "fix", "gone"]
) -> bool:
    """Store the answer to an open difference question; never commits (R-G44)."""
    return await store.answer_difference(conn, code, year, month, nn, answer)


async def open_lines(conn: store.Conn) -> list[OpenLine]:
    """Return the open lines of matched statements, oldest statement first (R-G45)."""
    return await store.open_lines(conn)


async def open_line(conn: store.Conn, key: LineKey) -> OpenLine | None:
    """Return the answerable line of ``key``, or None (R-G45)."""
    return await store.open_line(conn, key)


async def skip_lines(conn: store.Conn, keys: Iterable[LineKey]) -> None:
    """Mark unanswered lines as skip; never commits (R-G45)."""
    await store.skip_lines(conn, keys)


async def mark_asked(conn: store.Conn, key: LineKey) -> None:
    """Stamp when the line's unknown-line question was sent; never commits (R-G45)."""
    await store.mark_asked(conn, key)


async def answer_line(
    conn: store.Conn,
    key: LineKey,
    answer: Answer,
    counterpart: str | None = None,
    row_id: int | None = None,
) -> bool:
    """Store an unknown-line answer, its counterpart and linked row; never commits (R-G45)."""
    return await store.answer_line(conn, key, answer, counterpart, row_id)


async def link_line(conn: store.Conn, key: LineKey, row_id: int) -> bool:
    """Link an open line to a book row found later; never commits (R-G45)."""
    return await store.link_line(conn, key, row_id)


async def freeable_lines(
    conn: store.Conn, row_ids: Sequence[int], codes: Sequence[str]
) -> list[tuple[LineKey, StatementLine]]:
    """The lines of accounts ``codes`` linked to gone ``row_ids`` that may be freed (E-D865)."""
    return await store.freeable_lines(conn, row_ids, codes)


async def release_links(conn: store.Conn, keys: Iterable[LineKey]) -> None:
    """Free the lines of ``keys``, keeping their answers (E-D865); never commits."""
    await store.release_links(conn, keys)


async def unlink_line(conn: store.Conn, key: LineKey, row_id: int) -> bool:
    """Remove the link of a sale line to a book row; never commits (E-D824)."""
    return await store.unlink_line(conn, key, row_id)


async def answered_lines(conn: store.Conn) -> list[tuple[str, str, str, str | None]]:
    """Return the remembered answers, latest first (R-G45)."""
    return await store.answered_lines(conn)


async def matched_months(conn: store.Conn) -> set[tuple[str, int, int]]:
    """Return the matched statements, as ``(account_code, year, month)``."""
    return await store.matched_months(conn)


async def save_matches(
    conn: store.Conn,
    code: str,
    year: int,
    month: int,
    links: Mapping[int, int],
    asks: Mapping[int, int] | None = None,
) -> bool:
    """Link each ``nn`` to its book row id, store ``asks`` and stamp ``matched_at``; never commits."""
    return await store.save_matches(conn, code, year, month, links, asks=asks)


async def _live_bank(conn: store.Conn, erp: ErpConfig) -> LiveSection[BankSettings]:
    """The bank settings as they are now: the host file's accounts with the stored changes on top."""
    host = BankSettings.from_erp(erp)
    live = LiveSection(erp.modules["bank"], BankSettings.model_validate, _account_settings(host))
    live.load(await stored_settings(conn))
    return live


async def statements_unread(conn: store.Conn, erp: ErpConfig, year: int, month: int) -> bool:
    """Whether a statement of the month still has its lines neither read nor failed (R-G42, E-D751).

    False unless ``bank`` is in ``erp.enabled``. Only accounts in the live settings count: the backfill
    skips the others, so an unread row of an account no longer in the settings is no wait.
    """
    if "bank" not in erp.enabled:
        return False
    live = await _live_bank(conn, erp)
    return any(
        row.year == year and row.month == month and live.current.account(row.account_code) is not None
        for row in await store.unread_statements(conn)
    )


async def month_lines(
    conn: store.Conn,
    erp: ErpConfig,
    year: int,
    month: int,
    book: Mapping[tuple[str, str], BookTotals],
) -> tuple[BankLine, ...]:
    """Compare each bank account's filed statement for the month with the book (R-G34, D1).

    ``book`` is keyed ``(sheet_code, currency)``: the caller sums its book rows of that sheet code dated in
    the month (``in_pen``/``out_pen`` for PEN, ``in_usd``/``out_usd`` for USD); a missing key is zero in and
    out. Without ``modules.bank`` there are no lines.
    """
    if "bank" not in erp.modules:
        return ()
    live = await _live_bank(conn, erp)
    return month_check(live.current, await store.statements_of_month(conn, year, month), book, year, month)
