"""The bank module's section of ``erp.yaml``: the bank accounts and the statements folder (R-G30)."""

from __future__ import annotations

import re
from collections import Counter
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from invoicebot.kernel.config import ErpConfig

# R-C2 forbids importing invoicebot.secrets here; a test pins this to secrets.SOL_KEY_PREFIX.
SOL_KEY_PREFIX = "sol_"
_NAME_MAX = 40
_REMINDER_DAY_MAX = 28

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
    first_month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    legacy_pattern: str | None = None
    sheet_code: str = Field(min_length=1)
    password_secret: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,40}$")
    active: bool = True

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

    @field_validator("password_secret")
    @classmethod
    def _secret_is_not_sol(cls, value: str | None) -> str | None:
        if value is not None and value.startswith(SOL_KEY_PREFIX):
            raise ValueError(f"password_secret cannot start with {SOL_KEY_PREFIX}: only SOL declares those")
        return value


class BankSettings(BaseModel):
    """The ``modules.bank`` section: the Drive folder, the reminder day and the accounts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    statements_folder_id: str = Field(min_length=1)
    reminder_day: int = Field(1, ge=1, le=_REMINDER_DAY_MAX)
    accounts: tuple[BankAccount, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _accounts_are_distinct(self) -> Self:
        for code, count in Counter(account.code for account in self.accounts).items():
            if count > 1:
                raise ValueError(f"account code {code} is repeated")
        pairs = Counter((account.last4, account.currency) for account in self.active_accounts)
        for (last4, currency), count in pairs.items():
            if count > 1:
                raise ValueError(f"two active accounts share {last4} {currency}")
        sheets = Counter((account.sheet_code, account.currency) for account in self.active_accounts)
        for (sheet_code, currency), count in sheets.items():
            if count > 1:
                raise ValueError(f"two active accounts share sheet code {sheet_code} {currency}")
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
