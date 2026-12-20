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

DEFAULT_FILE_NAME = "{año}-{mes}_{banco}_{moneda}_{cuenta}"
_FILE_NAME_TOKENS = ("{año}", "{mes}", "{banco}", "{moneda}", "{cuenta}")
_FILE_NAME_REQUIRED = ("{año}", "{mes}", "{moneda}", "{cuenta}")
_FILE_NAME_LITERALS = " _-.()"
_TOKEN_RE = re.compile(r"\{[^{}]*\}")

Folder = Annotated[str, StringConstraints(min_length=1, pattern=r"^[^/]+$")]


def _valid_file_name(value: str) -> str:
    """Strip, drop a trailing ``.pdf`` and check the statement file-name pattern (R-G33)."""
    cleaned = value.strip()
    if cleaned.lower().endswith(".pdf"):
        cleaned = cleaned[: -len(".pdf")]
    tokens = _TOKEN_RE.findall(cleaned)
    leftover = _TOKEN_RE.sub("", cleaned)
    if "{" in leftover or "}" in leftover:
        raise ValueError("file_name has an unmatched brace")
    if any(token not in _FILE_NAME_TOKENS for token in tokens):
        raise ValueError("file_name has an unknown token")
    repeated = [token for token, count in Counter(tokens).items() if count > 1]
    if repeated:
        raise ValueError(f"file_name repeats {repeated[0]}")
    if any(not char.isalnum() and char not in _FILE_NAME_LITERALS for char in leftover):
        raise ValueError("file_name has a character outside letters, digits and _ - . ( )")
    if missing := [token for token in _FILE_NAME_REQUIRED if token not in tokens]:
        raise ValueError(f"file_name needs {missing[0]}")
    return cleaned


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
    format: Literal["range", "month"] | None = None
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
    file_name: str = DEFAULT_FILE_NAME
    accounts: tuple[BankAccount, ...] = Field(min_length=1)

    @field_validator("mail_sender")
    @classmethod
    def _bare_mail_sender(cls, value: str) -> str:
        address = value.strip().lower()
        if address and not is_mail_address(address):
            raise ValueError("mail_sender must be one bare mail address")
        return address

    @field_validator("file_name")
    @classmethod
    def _file_name_is_valid(cls, value: str) -> str:
        return _valid_file_name(value)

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
