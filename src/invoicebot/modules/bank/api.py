"""The bank module's only public surface: other modules import this and nothing else of ``bank`` (R-G2).

E4a part 3's monthly check (R-G19) calls ``month_lines`` and appends each line's ``text`` to GA-023's
``{bank_lines}``; a line with ``ok=False`` is one of the check's items. ``build`` registers the module and
``open_statements`` is the Admin menu's way into it (R-G29).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from invoicebot.channels.base import Button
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
    TimeKind,
)
from invoicebot.kernel.notices import admins
from invoicebot.kernel.registry import AREA_TITLES, FileSteps, Focus, Module, ModuleOff
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import ids, intake, store
from invoicebot.modules.bank.checks import BankLine, BookTotals, month_check
from invoicebot.modules.bank.handler import BankHandler
from invoicebot.modules.bank.names import month_name
from invoicebot.modules.bank.reminder import reminder_tasks
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.texts_es import BANK, STATEMENTS

__all__ = [
    "ACCOUNT_KEYS",
    "AREA",
    "NAME",
    "OPEN_BUTTON_ID",
    "AccountFacts",
    "BankLine",
    "BookTotals",
    "StatementDifference",
    "StatementLine",
    "account_value_fits",
    "accounts_fit",
    "answer_difference",
    "build",
    "closed_months",
    "host_accounts",
    "linked_rows",
    "matched_months",
    "month_lines",
    "month_name",
    "open_difference",
    "open_statements",
    "save_matches",
    "statement_lines",
    "unmatched_statements",
]

NAME = ids.NAME
AREA = ids.AREA
OPEN_BUTTON_ID = ids.OPEN
#: The prefix of the accounts' settings; a module that reads the accounts follows it (E-D253).
ACCOUNT_KEYS = "bank.accounts."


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


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the bank module: no command, one file step and the daily reminder (R-G29, R-G32).

    Raises:
        ValueError: a seam the module needs is not wired, or ``modules.bank`` is missing or bad.
    """
    BankSettings.from_erp(erp)  # a bad section is named before what the server lacks
    if deps is None or deps.folders is None or deps.pdf_unlocker is None or deps.media is None:
        raise ModuleOff("bank needs Drive folders, the PDF unlocker and the media seam")
    items = (
        Setting("bank.statements_folder_id", FILES, "BA-012", FolderKind(deps.folders.look)),
        Setting("bank.reminder_day", SCHEDULES, "BA-013", DayKind()),
        Setting("bank.reminder_at", SCHEDULES, "BA-014", TimeKind()),
        Setting("bank.reminder_at_2", SCHEDULES, "BA-019", TimeKind()),
        *_account_settings(BankSettings.from_erp(erp)),
    )
    settings = LiveSection(erp.modules["bank"], BankSettings.model_validate, items)
    return Module(
        name=NAME,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(),
        button_prefix=ids.PREFIX,
        handle=BankHandler(
            settings,
            intake.Seams(
                deps.folders,
                deps.pdf_unlocker,
                deps.media,
                lines_on="expenses" in erp.enabled,
                admins=admins(roles.owner_profile, roles.admin_profiles),
            ),
        ),
        catalog=BANK,
        daily=reminder_tasks(settings, deps.folders),
        files=FileSteps(frozenset({ids.WAITING}), _no_record, ids.WAITING),
        settings=settings,
    )


async def closed_months(conn: store.Conn) -> set[tuple[str, int, int]]:
    """Return the months closed without a statement, as ``(account_code, year, month)`` (R-G46, R-G47)."""
    return await store.closed_months(conn)


StatementLine = store.StatementLine
StatementDifference = store.StatementDifference


async def unmatched_statements(conn: store.Conn) -> list[tuple[str, int, int]]:
    """Return the read, unmatched statements as ``(account_code, year, month)``."""
    return await store.unmatched_statements(conn)


async def statement_lines(conn: store.Conn, code: str, year: int, month: int) -> list[StatementLine]:
    """Return the stored lines of one statement, ordered by ``nn``."""
    return await store.statement_lines(conn, code, year, month)


async def linked_rows(conn: store.Conn) -> set[int]:
    """Return the book row ids that any bank line holds, linked or asked (R-G43, R-G44)."""
    return await store.linked_rows(conn)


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
    host = BankSettings.from_erp(erp)
    live = LiveSection(erp.modules["bank"], BankSettings.model_validate, _account_settings(host))
    live.load(await stored_settings(conn))
    return month_check(live.current, await store.statements_of_month(conn, year, month), book, year, month)
