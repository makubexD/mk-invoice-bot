"""The expenses section of ``erp.yaml``: Drive, the books, the mailbox, the tasks and accounts (R-G27)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import time
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from invoicebot.kernel.config import ErpConfig

#: A Drive or spreadsheet id; a pasted link or a placeholder is not one.
GoogleId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$")]
#: The first row a book entry may be written to; rows above it hold the sheet's headings.
FIRST_BOOK_ROW = 7


class BookSettings(BaseModel):
    """Where the book of the year lives: a spreadsheet, a tab and the first data row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: GoogleId
    tab: str
    first_row: int = Field(FIRST_BOOK_ROW, ge=FIRST_BOOK_ROW)


class CopySettings(BaseModel):
    """Where the accountants' copy of the book is written: a spreadsheet and a tab."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: GoogleId
    tab: str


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


class ExpenseSettings(BaseModel):
    """Expenses settings; ``account`` is the Google account whose Drive and Sheets the bot uses (E-D049)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    facturas_folder_id: GoogleId
    book: BookSettings
    account: str
    mailbox_account: str
    accountants_copy: CopySettings
    daily_at: time = time(8, 0)
    month_check_day: int = Field(3, ge=1, le=28)
    copy_delay_minutes: int = Field(5, ge=1, le=1440)
    accounts: tuple[Account, ...] = ()

    @model_validator(mode="after")
    def _copy_is_not_the_book(self) -> Self:
        # Sheets matches a tab's name whatever its case.
        copy = (self.accountants_copy.spreadsheet_id, self.accountants_copy.tab.casefold())
        if copy == (self.book.spreadsheet_id, self.book.tab.casefold()):
            raise ValueError("accountants_copy must not be the book's own spreadsheet and tab")
        return self

    @model_validator(mode="after")
    def _codes_are_unique(self) -> Self:
        codes = [account.code for account in self.accounts]
        repeated = sorted({code for code in codes if codes.count(code) > 1})
        if repeated:
            raise ValueError(f"account code used twice: {', '.join(repeated)}")
        return self

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.expenses`` and the accounts of ``modules.bank``.

        Raises:
            ValueError: there is no ``modules.expenses`` section, or two accounts share a code.
            pydantic.ValidationError: a key is unknown, missing or has a bad value.
        """
        section = erp.modules.get("expenses")
        if section is None:
            raise ValueError("modules.expenses is missing")
        if "accounts" in section:
            raise ValueError("accounts belong in modules.bank, not modules.expenses")
        accounts = erp.modules.get("bank", {}).get("accounts", [])
        return cls.model_validate({**section, "accounts": accounts})
