"""The bank module's section of ``erp.yaml``: the bank accounts and the statements folder (R-G30)."""

from __future__ import annotations

import re
from collections import Counter
from datetime import time
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from invoicebot.kernel.config import ErpConfig, FolderId, TimeOfDay
from invoicebot.kernel.live_settings import DAY_OF_MONTH_MAX
from invoicebot.kernel.mail_address import is_mail_address

_NAME_MAX = 40

Folder = Annotated[str, StringConstraints(min_length=1, pattern=r"^[^/]+$")]


class BankAccount(BaseModel):
    """One bank account whose monthly statements are filed (R-G30).

    ``code``, ``name``, ``currency``, ``sheet_code`` and ``active`` are read by the expenses module
    (E-D047): never rename them. ``legacy_pattern`` matches the old file names and holds the named
    groups ``year`` and ``month``. ``password_secret`` names the secret that opens the statement.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(pattern=r"^[A-Z0-9-]{1,12}$")
    name: str = Field(min_length=1, max_length=_NAME_MAX)
    currency: Literal["PEN", "USD"]
    last4: str = Field(pattern=r"^\d{4}$")
    bank_folder: Folder
    currency_folder: Folder
    format: Literal["range", "month"]
    first_month: str = Field(pattern=r"^20\d{2}-(0[1-9]|1[0-2])$")  # 0206 or 2206 is a typo
    legacy_pattern: str | None = None
    sheet_code: str = Field(min_length=1)
    # The prefix keeps a config slip from trying another secret, a token or a SOL key, as a password (E-D125).
    password_secret: str | None = Field(default=None, pattern=r"^bank_[a-z0-9_]{1,36}$")
    active: bool = True
    by_mail: bool = False

    @property
    def first(self) -> tuple[int, int]:
        """The first month to file, as ``(year, month)``."""
        year, month = self.first_month.split("-")
        return int(year), int(month)

    @field_validator("legacy_pattern")
    @classmethod
    def _pattern_has_year_and_month(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            groups = re.compile(value).groupindex
        except re.error as err:
            raise ValueError(f"legacy_pattern does not compile: {err}") from err
        if not {"year", "month"} <= groups.keys():
            raise ValueError("legacy_pattern needs the named groups year and month")
        return value


class BankSettings(BaseModel):
    """The ``modules.bank`` section: the Drive folder, when to remind and the accounts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    statements_folder_id: FolderId
    reminder_day: int = Field(1, ge=1, le=DAY_OF_MONTH_MAX)
    reminder_at: TimeOfDay = time(9, 0)
    reminder_at_2: TimeOfDay = time(18, 0)
    mail_sender: str = ""
    accounts: tuple[BankAccount, ...] = Field(min_length=1)

    @field_validator("mail_sender")
    @classmethod
    def _bare_mail_sender(cls, value: str) -> str:
        address = value.strip().lower()
        if address and not is_mail_address(address):
            raise ValueError("mail_sender must be one bare mail address")
        return address

    @model_validator(mode="after")
    def _accounts_are_distinct(self) -> Self:
        for code, count in Counter(account.code for account in self.accounts).items():
            if count > 1:
                raise ValueError(f"account code {code} is repeated")
        pairs = Counter((account.last4, account.currency) for account in self.active_accounts)
        for (last4, currency), count in pairs.items():
            if count > 1:
                raise ValueError(f"two active accounts share {last4} {currency}")
        sheets = Counter(
            (account.sheet_code.casefold(), account.currency) for account in self.active_accounts
        )
        for (sheet_code, currency), count in sheets.items():
            if count > 1:
                raise ValueError(f"two active accounts share sheet code {sheet_code.upper()} {currency}")
        return self

    @property
    def active_accounts(self) -> tuple[BankAccount, ...]:
        """The accounts that are filed now."""
        return tuple(account for account in self.accounts if account.active)

    def account(self, code: str) -> BankAccount | None:
        """The account with this code, active or not; ``None`` when there is none."""
        return next((account for account in self.accounts if account.code == code), None)

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.bank``.

        Raises:
            ValueError: the section is missing.
            pydantic.ValidationError: the section has an unknown key or a bad value.
        """
        section = erp.modules.get("bank")
        if section is None:
            raise ValueError("modules.bank is missing")
        return cls.model_validate(section)
