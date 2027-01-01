"""The expenses section of ``erp.yaml``: Drive, the books, the mailbox, the tasks and accounts (R-G27)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    model_validator,
)

from invoicebot.kernel.config import ErpConfig, FolderId, GoogleId, TimeOfDay
from invoicebot.kernel.live_settings import DAY_OF_MONTH_MAX
from invoicebot.modules.expenses import names

#: The first row a book entry may be written to; rows above it hold the sheet's headings.
FIRST_BOOK_ROW = 7
#: Cash: a fixed account with no statement, so no bank account may take its code (R-Q17).
CASH_CODE = "CASH"
#: The longest folder label, so the number, the label and the short name stay a readable name (R-G27).
FOLDER_LABEL_MAX = 20


#: A cell above the book's first data row, such as ``D3``.
HeaderCell = Annotated[str, StringConstraints(pattern=rf"^[A-Z]{{1,2}}[1-{FIRST_BOOK_ROW - 1}]$")]


def _itf_date(text: str) -> date:
    parts = text.split("/")
    try:
        if (
            len(parts) == 3
            and len(parts[0]) == len(parts[1]) == 2
            and len(parts[2]) == 4
            and all(part.isdigit() for part in parts)
        ):
            day, month, year = (int(part) for part in parts)
            return date(year, month, day)
        return date.fromisoformat(text)
    except ValueError as err:
        raise ValueError(f"itf_start is not a date: {text!r}") from err


def _parse_itf_start(value: object) -> date | None:
    """Read ``""`` or None as off, and a date of the 1st of a month as ``DD/MM/YYYY`` or ISO."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        day = _itf_date(value)
    elif isinstance(value, date) and not isinstance(value, datetime):
        day = value
    else:
        raise ValueError(f"itf_start is not a date: {value!r}")
    if day.day != 1:
        raise ValueError("itf_start must be the 1st of a month")
    return day


def itf_start_is_past(value: object, today: date) -> bool:
    """True for a start before this month, whose ITF rows are usually typed by hand already.

    Raises:
        ValueError: ``value`` is no ITF start date.
    """
    day = _parse_itf_start(value)
    return day is not None and day < today.replace(day=1)


def _format_itf_start(day: date | None) -> str:
    return day.strftime("%d/%m/%Y") if day is not None else ""


#: The day ITF is calculated from; empty is off, and JSON holds it as ``DD/MM/YYYY`` (R-G41).
ItfStart = Annotated[
    date | None,
    BeforeValidator(_parse_itf_start),
    PlainSerializer(_format_itf_start, when_used="json"),
]


class BookSettings(BaseModel):
    """Where the book of the year lives: a spreadsheet, a tab and the first data row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: GoogleId
    tab: str
    first_row: int = Field(FIRST_BOOK_ROW, ge=FIRST_BOOK_ROW)
    #: The old book stopped being written; only generated_book is written then (R-G39, E-D800).
    old_book_archived: bool = False


class CopySettings(BaseModel):
    """Where the accountants' copy of the book is written: a spreadsheet and a tab."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: GoogleId
    tab: str


class TotalCells(BaseModel):
    """Where the book's own header keeps one bank's totals in a currency (R-G36, E-D261)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sheet_code: str = Field(min_length=1)
    currency: Literal["PEN", "USD"]
    money_in: HeaderCell
    money_out: HeaderCell


class Account(BaseModel):
    """One bank account of ``modules.bank.accounts``; the keys E4b reads are ignored here (E-D047)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    code: str
    name: str
    currency: Literal["PEN", "USD"]
    sheet_code: str
    active: bool = True


def account_for(accounts: Sequence[Account], currency: str) -> Account | None:
    """Return the only active account in ``currency``, or None when the person must pick (R-G7)."""
    found = [a for a in accounts if a.active and a.currency == currency]
    return found[0] if len(found) == 1 else None


def account_of(settings: ExpenseSettings, code: str, currency: Literal["PEN", "USD"]) -> Account:
    """Return the account a payment names: cash, or an active bank account in ``currency`` (R-Q17).

    Raises:
        ValueError: no active account has that code and currency.
    """
    if code == CASH_CODE:
        name = settings.cash_sheet_code
        return Account(code=CASH_CODE, name=name, currency=currency, sheet_code=name)
    for account in settings.accounts:
        if account.active and (account.code, account.currency) == (code, currency):
            return account
    raise ValueError(f"no active account {code!r} in {currency}")


class ExpenseSettings(BaseModel):
    """Expenses settings; ``account`` is the Google account whose Drive and Sheets the bot uses (E-D049)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    facturas_folder_id: FolderId
    book: BookSettings
    account: str
    mailbox_account: str
    accountants_copy: CopySettings
    book_totals: tuple[TotalCells, ...] = ()
    #: The file of the book the bot builds from the database; none, none is built (R-G37).
    generated_book: GoogleId | None = None
    daily_at: TimeOfDay = time(8, 0)
    month_check_day: int = Field(3, ge=1, le=DAY_OF_MONTH_MAX)
    copy_delay_minutes: int = Field(5, ge=1, le=1440)
    #: A supplier invoice is looked for from this many days before its expense was opened (R-G20).
    invoice_days_before: int = Field(15, ge=0, le=90)
    #: How the book and the screens name cash.
    cash_sheet_code: str = Field("Efectivo", min_length=1)
    accounts: tuple[Account, ...] = ()
    #: Category ids that are a container's costs; none, the starting ones (R-W5).
    container_categories: tuple[int, ...] | None = None
    #: The day ITF is calculated from; None, ITF is off (R-G41).
    itf_start: ItfStart = None
    #: Days around a "Cobro de cliente" line to offer matching book rows (E-D824).
    sale_offer_days: int = Field(7, ge=1, le=31)
    #: A payment on the receipt's date may exceed its total by this much and be total plus tip (R-G58).
    tip_limit_percent: int = Field(15, ge=0, le=100)
    #: A receipt from abroad registers by itself only when its amount is within this much of the last one a
    #: person confirmed; a larger step asks (R-G81).
    auto_receipt_limit_percent: int = Field(20, ge=0, le=100)
    #: The word a category's expense folders carry before the short name; a category with none adds
    #: nothing (R-G9).
    folder_labels: dict[int, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _copy_is_not_the_book(self) -> Self:
        # The copy replaces a whole tab, and the book's file also holds years the bot never wrote.
        if self.accountants_copy.spreadsheet_id == self.book.spreadsheet_id:
            raise ValueError("accountants_copy must not be the book's own spreadsheet")
        return self

    @model_validator(mode="after")
    def _generated_is_its_own_file(self) -> Self:
        # Its year tabs would replace rows people typed (E-D264).
        if self.generated_book in (self.book.spreadsheet_id, self.accountants_copy.spreadsheet_id):
            raise ValueError("generated_book must be neither the book's file nor the accountants' copy's")
        return self

    @model_validator(mode="after")
    def _archived_book_needs_generated(self) -> Self:
        # R-G39: once the old book stops being written, the bot-built one is its only destination.
        if self.book.old_book_archived and self.generated_book is None:
            raise ValueError("old_book_archived needs generated_book")
        return self

    @model_validator(mode="after")
    def _codes_are_unique(self) -> Self:
        codes = [account.code for account in self.accounts]
        repeated = sorted({code for code in codes if codes.count(code) > 1})
        if repeated:
            raise ValueError(f"account code used twice: {', '.join(repeated)}")
        return self

    @model_validator(mode="after")
    def _cash_is_not_a_bank(self) -> Self:
        if any(account.code == CASH_CODE for account in self.accounts):
            raise ValueError(f"the account code {CASH_CODE} is cash's own")
        # A shared book code would count cash inside that bank's line of the month check.
        cash = self.cash_sheet_code.casefold()
        if any(account.sheet_code.casefold() == cash for account in self.accounts):
            raise ValueError("cash_sheet_code is a bank account's sheet code")
        return self

    @model_validator(mode="after")
    def _labels_fit_a_folder_name(self) -> Self:
        # A label is written into the folder's name and the book concept as it is (R-G9).
        for category_id, label in self.folder_labels.items():
            fits = (
                names.clean_short_name(label) == label
                and len(label) <= FOLDER_LABEL_MAX
                and "/" not in label
                and "\\" not in label
            )
            if not fits:
                raise ValueError(f"folder_labels: category {category_id}'s label does not fit a folder name")
        return self

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.expenses`` and the accounts of ``modules.bank``.

        Raises:
            ValueError: there is no ``modules.expenses`` section, or two accounts share a code.
            pydantic.ValidationError: a key is unknown, missing or has a bad value.
        """
        return cls.model_validate(cls.section(erp))

    @staticmethod
    def section(erp: ErpConfig) -> dict[str, Any]:  # the host file's YAML
        """Return what the model checks: ``modules.expenses`` with the bank's accounts.

        Raises:
            ValueError: there is no ``modules.expenses`` section, or it holds accounts of its own.
        """
        section = erp.modules.get("expenses")
        if section is None:
            raise ValueError("modules.expenses is missing")
        if "accounts" in section:
            raise ValueError("accounts belong in modules.bank, not modules.expenses")
        accounts = erp.modules.get("bank", {}).get("accounts", [])
        return {**section, "accounts": accounts}
