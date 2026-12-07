"""The expenses section of ``erp.yaml``: the invoices folder, the book and the bank accounts (R-G27)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from invoicebot.kernel.config import ErpConfig

#: The first row a book entry may be written to; rows above it hold the sheet's headings.
FIRST_BOOK_ROW = 7


class BookSettings(BaseModel):
    """Where the book of the year lives: a spreadsheet, a tab and the first data row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: str
    tab: str
    first_row: int = Field(FIRST_BOOK_ROW, ge=FIRST_BOOK_ROW)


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
    """Expenses settings; the later parts add the other R-G27 keys with the steps that read them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    facturas_folder_id: str
    book: BookSettings
    accounts: tuple[Account, ...] = ()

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
